from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from apps.notebook import service as notebook
from apps.workspaces import service as workspaces
from manage import app

client = TestClient(app)
P = "/api/v1/notebook/pages"


@pytest.fixture
def nb(test_db, as_user):
    workspaces.ensure_indexes()
    notebook.ensure_indexes()
    as_user("user_a")
    return test_db


def _doc(*lines):
    return {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": t}]} for t in lines]}


def _new(title="Page", parent=None, content=None):
    r = client.post(P, json={"title": title, "parent_id": parent, "content": content})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _save(page_id, version, text, **kw):
    return client.put(f"{P}/{page_id}/content", json={"title": "T", "content": _doc(text), "base_version": version}, **kw)


def _parent(page_id):
    return client.get(f"{P}/{page_id}").json()["parent_id"]


def _chain(n):
    ids = [_new("L1")]
    while len(ids) < n:
        ids.append(_new(f"L{len(ids) + 1}", ids[-1]))
    return ids


def test_save_needs_the_current_version(nb):
    page = _new()
    assert _save(page, 1, "first").json()["version"] == 2
    stale = _save(page, 1, "stale")
    assert stale.status_code == 409 and isinstance(stale.json()["detail"], str)
    assert client.get(f"{P}/{page}").json()["content"] == _doc("first")


def test_two_saves_from_one_version_have_one_winner(nb):
    page = _new()

    def save(i):
        try:
            return notebook.save_content("user_a", page, "T", _doc(str(i)), 1)["version"]
        except notebook.NotebookError as e:
            return e.status_code

    with ThreadPoolExecutor(6) as pool:
        assert sorted(pool.map(save, range(6))) == [2] + [409] * 5


def test_metadata_changes_keep_the_version_and_only_touch_what_was_sent(nb):
    parent = _new("Parent")
    page = _new("Child", parent)
    out = client.patch(f"{P}/{page}", json={"pinned": True, "icon": "📘", "cover": "mint"}).json()
    assert (out["version"], out["pinned"], out["icon"], out["parent_id"]) == (1, True, "📘", parent)
    out = client.patch(f"{P}/{page}", json={"parent_id": None}).json()
    assert (out["parent_id"], out["pinned"]) == (None, True)
    assert client.patch(f"{P}/{page}", json={"cover": "url(evil)"}).status_code == 400


def test_moves_that_break_the_tree_are_refused(nb):
    ids = _chain(notebook.MAX_LEVELS)
    assert client.post(P, json={"parent_id": ids[-1]}).status_code == 400
    assert client.patch(f"{P}/{ids[0]}", json={"parent_id": ids[0]}).status_code == 400
    assert client.patch(f"{P}/{ids[0]}", json={"parent_id": ids[2]}).status_code == 400
    top = _new("Top")
    assert client.patch(f"{P}/{ids[0]}", json={"parent_id": top}).status_code == 400  # 5 levels under 1
    assert client.patch(f"{P}/{ids[1]}", json={"parent_id": top}).status_code == 200  # 4 levels under 1
    assert client.patch(f"{P}/{top}", json={"parent_id": "page_nope"}).status_code == 400


def test_trash_moves_subpages_up_and_restore_returns_to_the_parent(nb):
    a, b, c = _chain(3)
    client.delete(f"{P}/{b}")
    assert _parent(c) == a
    assert [p["id"] for p in client.get(P, params={"trashed": True}).json()["pages"]] == [b]
    assert _save(b, 1, "x").status_code == 404
    assert client.post(f"{P}/{b}/restore").json()["parent_id"] == a
    assert _parent(c) == a  # stays where it moved
    client.delete(f"{P}/{b}")
    client.delete(f"{P}/{a}")
    assert client.post(f"{P}/{b}/restore").json()["parent_id"] is None


def test_permanent_delete_only_from_trash(nb):
    page = _new()
    assert client.delete(f"{P}/{page}/permanent").status_code == 409
    client.delete(f"{P}/{page}")
    assert client.delete(f"{P}/{page}/permanent").status_code == 200
    assert client.get(f"{P}/{page}").status_code == 404


def test_search_reads_body_text_literally_and_skips_trash(nb):
    hit = _new("Biology", content=_doc("The Krebs cycle"))
    _new("Other", content=_doc("nothing"))
    gone = _new("Gone", content=_doc("krebs too"))
    client.delete(f"{P}/{gone}")
    found = client.get(P, params={"q": "krebs"}).json()["pages"]
    assert [p["id"] for p in found] == [hit]
    assert "content" not in found[0] and "text" not in found[0]
    assert client.get(P, params={"q": ".*"}).json()["pages"] == []


def test_plain_text_puts_blocks_on_lines_and_includes_math():
    doc = {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "Energy "}, {"type": "inlineMath", "attrs": {"latex": "E=mc^2"}}]},
        {"type": "paragraph"}, {"type": "heading", "content": [{"type": "text", "text": "Next"}]},
        {"type": "sourceNote", "attrs": {"sources": [{"label": "Cells.pdf, p. 2"}, "junk", {"label": "B.pdf"}]}}]}
    assert notebook.plain_text(doc) == "Energy E=mc^2\nNext\nCells.pdf, p. 2, B.pdf"


def test_deeply_nested_lists_survive_and_absurd_nesting_is_refused(nb):
    def nested(levels):
        node = {"type": "paragraph", "content": [{"type": "text", "text": "deep"}]}
        for _ in range(levels):
            node = {"type": "bulletList", "content": [{"type": "listItem", "content": [node]}]}
        return {"type": "doc", "content": [node]}
    page = _new(content=nested(60))
    assert client.get(f"{P}/{page}").json()["content"] == nested(60)
    assert client.post(P, json={"content": nested(110)}).status_code == 400


def test_limits_and_bad_content(nb):
    page = _new()
    assert _save(page, 1, "a" * (notebook.MAX_TEXT_CHARS + 1)).status_code == 413
    for bad in ({"type": "paragraph"}, {"type": "doc", "content": ["x"]}, {"type": "doc", "content": "x"}):
        assert client.post(P, json={"content": bad}).status_code == 400
    with patch.object(notebook, "MAX_PAGES_PER_WORKSPACE", 2):
        client.delete(f"{P}/{_new()}")  # Trash counts
        assert client.post(P, json={}).status_code == 409


def test_other_users_get_404_everywhere(nb, as_user):
    page = _new()
    as_user("user_b")
    calls = [client.get(f"{P}/{page}"), _save(page, 1, "x"), client.patch(f"{P}/{page}", json={"pinned": True}),
             client.delete(f"{P}/{page}"), client.post(f"{P}/{page}/restore"), client.delete(f"{P}/{page}/permanent")]
    assert [r.status_code for r in calls] == [404] * 6
    assert client.post(P, json={"parent_id": page}).status_code == 400


def test_pages_list_per_workspace_but_saves_ignore_the_header(nb):
    bio = {"X-Workspace-Id": workspaces.create("user_a", "Biology")["id"]}
    page = _new()
    assert client.get(P, headers=bio).json()["pages"] == []
    assert client.post(P, headers=bio, json={"parent_id": page}).status_code == 400
    # The student switched workspace just before the last autosave went out
    assert _save(page, 1, "last words", headers=bio).status_code == 200
