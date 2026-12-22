from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from apps.chat import llm
from apps.notebook import ai, threads
from apps.retrieval.service import SourceBundle
from apps.usage import service as usage
from apps.workspaces import service as workspaces
from manage import app

client = TestClient(app)
N = "/api/v1/notebook"
META = {"provider": "claude-code", "model": "claude-code"}
BUNDLE = SourceBundle(prompt_text="[S1] notes one\n\n[S2] notes two", citations={
    "S1": {"doc_id": "d1", "filename": "Cells.pdf", "page": 1, "chunk_index": 0, "quote": "one"},
    "S2": {"doc_id": "d1", "filename": "Cells.pdf", "page": 2, "chunk_index": 1, "quote": "two"}})


@pytest.fixture
def nb(test_db, as_user):
    workspaces.ensure_indexes()
    threads.ensure_indexes()
    test_db["users"].insert_one({"uid": "user_a", "email": "a@x.com", "role": "student"})
    as_user("user_a")
    ws = workspaces.create("user_a", "Biology", "PREFERS-SHORT")["id"]
    page = client.post(f"{N}/pages", json={"title": "Cells"}, headers={"X-Workspace-Id": ws}).json()["id"]
    test_db["notebook_favorites"].insert_one({
        "id": "fav1", "user_id": "user_a", "workspace_id": ws, "source_key": "chat:m", "kind": "chat",
        "question": "What is ATP?", "text": "FAVORITE-TEXT", "sources": [], "created_at": __import__("datetime").datetime.now()})
    with patch("apps.retrieval.service.retrieval_service.gather_sources", AsyncMock(return_value=BUNDLE)) as gather, \
            patch.object(llm.llm_client, "_call", AsyncMock(return_value=("New text", META))) as call:
        yield {"db": test_db, "ws": ws, "page": page, "gather": gather, "call": call}


def _start(nb, action="explain", **body):
    body = {"selected": "SELECTED-TEXT", "block_ids": ["b1"], **body}
    return client.post(f"{N}/pages/{nb['page']}/threads", json={"action": action, **body})


def _sent(nb):
    return nb["call"].call_args.args[0]


def _used():
    return usage.used_today("user_a", "notebook")


def test_untrusted_text_never_reaches_the_system_prompt(nb):
    r = _start(nb, "translate", language="LANG-X", nearby="NEARBY-TEXT", focus="FOCUS-TEXT")
    assert r.status_code == 200
    r = _start(nb, "write", selected="", block_ids=[], message="MESSAGE-TEXT", favorite_ids=["fav1"])
    assert r.status_code == 200
    for call in nb["call"].call_args_list:
        system = " ".join(m["content"] for m in call.args[0] if m["role"] == "system")
        for secret in ("SELECTED", "NEARBY", "FOCUS", "LANG-X", "MESSAGE", "FAVORITE", "PREFERS", "notes one"):
            assert secret not in system
        assert "Elder" not in system
    first = nb["call"].call_args_list[0].args[0]
    assert [m["content"] for m in first if m["role"] == "context"] == ["SELECTED-TEXT", "FOCUS-TEXT", "NEARBY-TEXT"]
    assert {"role": "preferences", "content": "PREFERS-SHORT"} in first
    assert first[-1] == {"role": "user", "content": "Translate this into LANG-X."}
    assert "[S3] Saved by the student:\nFAVORITE-TEXT" in _sent(nb)[-2]["content"]


def test_suggestions_skip_search_and_remember_the_original(nb):
    for action in ("rewrite", "shorten"):
        reply = _start(nb, action).json()["messages"][-1]
        assert reply["content"] == "New text"
        assert reply["suggestion"] == {"block_ids": ["b1"], "original": "SELECTED-TEXT", "status": "open"}
    nb["gather"].assert_not_called()
    nb["call"].return_value = ("```markdown\n- a\n- b\n```", META)
    assert _start(nb, "rewrite").json()["messages"][-1]["content"] == "- a\n- b"
    assert _start(nb, "rewrite", selected="```\nx\n```").json()["messages"][-1]["content"].startswith("```")


def test_replies_search_the_pages_workspace_and_number_their_sources(nb):
    nb["call"].return_value = ("Two [S2]. Both [s1, S2] and fake [S9].", META)
    thread = _start(nb).json()
    reply = thread["messages"][-1]
    assert reply["content"] == "Two [1]. Both [2, 1] and fake."
    assert [s["page"] for s in reply["sources"]] == [2, 1] and reply["suggestion"] is None
    kwargs = nb["gather"].call_args
    assert kwargs.kwargs == {"question_k": 0, "workspace_id": nb["ws"]} and "SELECTED-TEXT" in kwargs.args[1]
    # The old numbers don't go back to the AI, where they'd clash with new labels
    client.post(f"{N}/threads/{thread['id']}/messages", json={"message": "Why?"})
    assert [m["content"] for m in _sent(nb) if m["role"] in ("user", "assistant")] == ["Explain this.", "Two. Both and fake.", "Why?"]
    assert "SELECTED-TEXT" in _sent(nb)[2]["content"]


def test_only_usable_answers_are_stored_and_counted(nb):
    for effect in ({"side_effect": llm.LLMError("down")}, {"return_value": ("[S9]", META)}):
        with patch.object(llm.llm_client, "_call", AsyncMock(**effect)):
            assert _start(nb).status_code in (502, 503)
    assert (_used(), nb["db"]["notebook_threads"].count_documents({})) == (0, 0)
    assert _start(nb).status_code == 200
    assert _used() == 1


def test_daily_limit_is_separate_from_chat(nb, monkeypatch):
    assert usage.limit_for("notebook") == 30
    monkeypatch.setattr("core.settings.settings.limit_notebook_per_day", 1)
    assert _start(nb).status_code == 200
    refused = _start(nb)
    assert refused.status_code == 429 and "notebook AI requests" in refused.json()["detail"]
    usage.check_allowed("user_a", "chat")


def test_bad_requests_cost_nothing(nb, monkeypatch):
    assert _start(nb, "rewrite", selected=" ").status_code == 400
    assert _start(nb, "ask").status_code == 400
    assert _start(nb, "translate").status_code == 400
    assert _start(nb, "dance").status_code == 422
    assert _start(nb, selected="x" * 8001).status_code == 422
    assert _start(nb, favorite_ids=["nope"]).status_code == 404
    monkeypatch.setattr(threads, "MAX_THREADS_PER_PAGE", 0)
    assert _start(nb).status_code == 409
    nb["call"].assert_not_called()


def test_suggest_again_uses_the_text_as_it_is_now(nb):
    thread = _start(nb, "translate", language="Burmese").json()
    url = f"{N}/threads/{thread['id']}/messages"
    again = client.post(url, json={"suggest": True, "selected": "EDITED", "block_ids": ["b1", "b2"]}).json()
    assert again["messages"][-1]["suggestion"]["original"] == "EDITED" and again["about"] == "EDITED"
    assert _sent(nb)[-1]["content"] == "Translate this into Burmese."
    assert client.post(url, json={"suggest": True}).status_code == 400
    mid = again["messages"][-1]["id"]
    assert client.patch(f"{url}/{mid}", json={"status": "accepted"}).status_code == 200
    assert client.patch(f"{url}/{again['messages'][0]['id']}", json={"status": "accepted"}).status_code == 404
    states = [m["suggestion"] and m["suggestion"]["status"] for m in client.get(f"{N}/threads/{thread['id']}").json()["messages"]]
    assert states == [None, "open", None, "accepted"]


def test_history_and_conversation_length_are_limited(nb, monkeypatch):
    thread = _start(nb).json()
    url = f"{N}/threads/{thread['id']}/messages"
    monkeypatch.setattr("core.settings.settings.chat_history_limit", 2)
    for text in ("one", "two"):
        client.post(url, json={"message": text})
    assert [m["content"] for m in _sent(nb) if m["role"] == "user"] == ["one", "two"]
    monkeypatch.setattr(threads, "MAX_MESSAGES", 6)
    assert client.post(url, json={"message": "three"}).status_code == 409


def test_other_people_and_deleted_pages(nb, as_user):
    thread = _start(nb).json()
    t, p = f"{N}/threads/{thread['id']}", f"{N}/pages/{nb['page']}"
    as_user("user_b")
    for r in (client.get(t), client.delete(t), client.post(f"{t}/messages", json={"message": "x"}), client.get(f"{p}/threads"), _start(nb),
              client.patch(f"{t}/messages/{thread['messages'][1]['id']}", json={"status": "accepted"})):
        assert r.status_code == 404
    as_user("user_a")
    client.delete(p)  # to Trash: kept, but can't be continued
    assert len(client.get(f"{p}/threads").json()["threads"]) == 1
    assert (_start(nb).status_code, client.post(f"{t}/messages", json={"message": "x"}).status_code) == (404, 404)
    from apps.notebook import service as notebook
    notebook.delete_forever("user_a", nb["page"])
    assert nb["db"]["notebook_threads"].count_documents({}) == 0


def test_delete_and_list(nb):
    first, second = _start(nb).json(), _start(nb, "quiz").json()
    listed = client.get(f"{N}/pages/{nb['page']}/threads").json()["threads"]
    assert [t["id"] for t in listed] == [second["id"], first["id"]] and "messages" not in listed[0]
    assert listed[0]["about"] == "SELECTED-TEXT" and listed[0]["block_id"] == "b1"
    assert client.delete(f"{N}/threads/{first['id']}").status_code == 200
    assert client.get(f"{N}/threads/{first['id']}").status_code == 404


def test_number_citations_leaves_ordinary_brackets():
    assert ai.number_citations("array[0] and [x] [S1][S2]", BUNDLE)[0] == "array[0] and [x] [1] [2]"


def test_diagrams_are_drawn_from_the_text_alone_and_keep_their_labels(nb):
    drawn = '```mermaid\nflowchart TD\n  A[S1] --> B[1]\n```'
    nb["call"].return_value = (drawn, META)
    r = _start(nb, "diagram")
    assert r.status_code == 200
    thread = r.json()
    assert thread["messages"][-1]["content"] == drawn and thread["messages"][-1]["sources"] == []
    r = client.post(f"{N}/threads/{thread['id']}/messages", json={"message": "Make it simpler"})
    assert r.json()["messages"][-1]["content"] == drawn
    sent = _sent(nb)
    assert ai.DIAGRAM_RULE in sent[0]["content"]
    assert {"role": "assistant", "content": drawn} in sent
    nb["gather"].assert_not_called()


def test_a_broken_diagram_can_be_fixed(nb):
    nb["call"].return_value = ("```mermaid\nflowchart TD\n A --> B\n```", META)
    reply = _start(nb, "fix", selected="```mermaid\nflowchart TD\n A --> --> B\n```", nearby="Error at line 2").json()["messages"][-1]
    assert reply["content"].startswith("```mermaid") and reply["suggestion"]["status"] == "open"
    nb["gather"].assert_not_called()


def test_a_page_with_study_blocks_saves_and_its_diagram_is_found(nb):
    content = {"type": "doc", "content": [
        {"type": "quizBlock", "attrs": {"quizId": "quiz_1"}}, {"type": "flashcardsBlock", "attrs": {"cardIds": ["card_1"]}},
        {"type": "diagram", "attrs": {"code": "flowchart TD\n A[Mitochondria] --> B"}}, {"type": "paragraph"}]}
    r = client.put(f"{N}/pages/{nb['page']}/content", json={"title": "Cells", "content": content, "base_version": 1})
    assert r.status_code == 200, r.text
    assert client.get(f"{N}/pages/{nb['page']}").json()["content"] == content
    found = client.get(f"{N}/pages", params={"q": "mitochondria"}, headers={"X-Workspace-Id": nb["ws"]}).json()
    assert [p["id"] for p in found["pages"]] == [nb["page"]]
