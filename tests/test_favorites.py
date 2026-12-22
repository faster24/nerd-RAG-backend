from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from apps.notebook import favorites
from apps.workspaces import service as workspaces
from manage import app

client = TestClient(app)
F = "/api/v1/notebook/favorites"


@pytest.fixture
def fav(test_db, as_user):
    workspaces.ensure_indexes()
    favorites.ensure_indexes()
    as_user("user_a")
    general = workspaces.get_default("user_a")["id"]
    bio = workspaces.create("user_a", "Biology")["id"]
    now = datetime.now(timezone.utc)
    test_db.metadata.insert_one({"id": "d1", "user_id": "user_a", "workspace_id": bio, "filename": "Cells.pdf",
                                 "file_type": "pdf", "file_size": 1, "chunks_count": 2, "status": "completed",
                                 "created_at": now.isoformat()})
    test_db["documents"].insert_many([{"document_id": "d1", "user_id": "user_a", "workspace_id": bio, "chunk_index": i,
                                       "text": f"passage {i}", "page": i + 1} for i in range(2)])
    source = {"subject": "Your notes", "topic_path": ["Cells.pdf"], "content": "snip", "doc_id": "d1",
              "filename": "Cells.pdf", "page": 1, "chunk_index": 0}
    for sid in ("s1", "s2"):
        test_db["chat_sessions"].insert_one({"id": sid, "user_id": "user_a", "workspace_id": bio, "title": sid,
                                             "created_at": now, "updated_at": now})
    for sid, mid, role, text in (("s1", "q1", "user", "What is ATP?"), ("s1", "a1", "assistant", "**Energy** (a+b)"),
                                 ("s2", "qx", "user", "Other chat?"), ("s1", "q2", "user", "And later?"),
                                 ("s1", "a2", "assistant", "Later answer")):
        test_db["chat_messages"].insert_one({"id": mid, "session_id": sid, "user_id": "user_a", "role": role, "content": text,
                                             "sources": [source] if mid == "a1" else None, "created_at": now})
    return {"db": test_db, "general": general, "bio": {"X-Workspace-Id": bio}}


def _chat(mid="a1", **kw):
    return client.post(f"{F}/chat", json={"message_id": mid}, **kw)


def _passage(i=0, doc="d1", **kw):
    return client.post(f"{F}/passage", json={"doc_id": doc, "chunk_index": i}, **kw)


def _list(fav, **params):
    return client.get(F, headers=fav["bio"], params=params).json()["favorites"]


def test_chat_answer_is_copied_with_its_own_question_and_survives_clearing_the_chat(fav):
    saved = _chat().json()
    assert (saved["question"], saved["text"]) == ("What is ATP?", "**Energy** (a+b)")
    assert saved["sources"][0]["filename"] == "Cells.pdf" and saved["sources"][0]["available"] is True
    assert _chat("a2").json()["question"] == "And later?"
    assert client.delete("/api/v1/chat/sessions/s1").status_code == 200
    assert client.get(f"{F}/{saved['id']}").json()["text"] == "**Energy** (a+b)"


def test_passage_survives_its_document_and_says_it_is_gone(fav):
    saved = _passage(1).json()
    assert (saved["text"], saved["sources"][0]["page"], saved["sources"][0]["available"]) == ("passage 1", 2, True)
    assert client.delete("/api/v1/documents/d1").status_code == 200
    gone = client.get(f"{F}/{saved['id']}").json()
    assert gone["text"] == "passage 1" and gone["sources"][0]["available"] is False
    assert _list(fav)[0]["sources"][0]["available"] is False


def test_only_your_own_answers_and_real_passages_can_be_saved(fav, as_user):
    mine = _chat().json()["id"]
    assert _chat("q1").status_code == 404  # a question, not an answer
    assert _passage(99).status_code == 404
    as_user("user_b")
    calls = [_chat(), _passage(), client.get(f"{F}/{mine}"), client.delete(f"{F}/{mine}")]
    assert [r.status_code for r in calls] == [404] * 4


def test_saving_again_returns_the_same_favorite_even_at_once_or_at_the_limit(fav):
    with ThreadPoolExecutor(6) as pool:
        ids = {f["id"] for f in pool.map(lambda _: favorites.save_chat("user_a", "a1"), range(6))}
    assert len(ids) == 1 and fav["db"]["notebook_favorites"].count_documents({}) == 1
    with patch.object(favorites, "MAX_FAVORITES_PER_WORKSPACE", 1):
        assert _chat().status_code == 200
        assert _passage().status_code == 409


def test_favorites_go_to_the_workspace_of_their_source(fav):
    _chat(headers={"X-Workspace-Id": fav["general"]})
    assert client.get(F).json()["favorites"] == []
    assert [f["source_key"] for f in _list(fav)] == ["chat:a1"]


def test_list_searches_text_question_and_file_name_literally(fav):
    _chat(), _chat("a2"), _passage(1)
    assert [f["source_key"] for f in _list(fav)] == ["passage:d1:1", "chat:a2", "chat:a1"]
    assert "text" not in _list(fav)[0]
    assert [f["source_key"] for f in _list(fav, q="(A+B)")] == ["chat:a1"]
    assert [f["source_key"] for f in _list(fav, q="later?")] == ["chat:a2"]
    assert len(_list(fav, q="cells.pdf")) == 2
    assert _list(fav, q=".*") == []


def test_delete(fav):
    saved = _chat().json()["id"]
    assert client.delete(f"{F}/{saved}").status_code == 200
    assert _list(fav) == []
