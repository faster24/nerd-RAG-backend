from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from apps.documents.service import document_service
from apps.notebook import favorites
from apps.notebook import service as notebook
from apps.obsidian import search, service
from apps.workspaces import service as workspaces
from manage import app

client = TestClient(app)
O = "/api/v1/obsidian"
D = f"{O}/device"


def doc(text):
    return {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}


@pytest.fixture
def o(test_db, as_user):
    for s in (workspaces, notebook, service):
        s.ensure_indexes()
    for uid in ("user_a", "user_b"):
        test_db["users"].insert_one({"uid": uid, "email": f"{uid}@x.com", "role": "student"})
    as_user("user_a")
    ws = workspaces.create("user_a", "Biology", "")["id"]
    out = {"db": test_db, "ws": ws, "as_user": as_user}
    out.update(link(ws))
    return out


def code(ws):
    return client.post(f"{O}/code", json={"workspace_id": ws})


def link(ws, value=None):
    r = client.post(f"{D}/connect", json={"code": value or code(ws).json()["code"], "vault": "My vault", "folder": "Bio"})
    assert r.status_code == 200, r.text
    return {"key": {"Authorization": f"Bearer {r.json()['key']}"}, "link": r.json()["link"]["id"], "secret": r.json()["key"]}


def note(o, path="Cells", text="text", **extra):
    body = {"path": path, "file_hash": "h1", "title": path.split("/")[-1], "content": doc(text), "properties": "---\na: 1\n---\n", **extra}
    r = client.post(f"{D}/pages", json=body, headers=o["key"])
    assert r.status_code == 200, r.text
    return r.json()


def put(o, page, **extra):
    body = {"path": page["path"], "file_hash": "h2", "title": page["title"], "parent_id": page["parent_id"], "base_version": page["version"], **extra}
    return client.put(f"{D}/pages/{page['id']}", json=body, headers=o["key"])


def state(o):
    return {p["id"]: p for p in client.get(f"{D}/state", headers=o["key"]).json()["pages"]}


# --- Linking -----------------------------------------------------------------------

def test_a_code_works_once_and_expires(o):
    ws = workspaces.create("user_a", "Physics", "")["id"]
    value, late = code(ws).json()["code"], code(ws).json()["code"]
    link(ws, value)
    assert client.post(f"{D}/connect", json={"code": value, "vault": "v"}).status_code == 400
    o["db"]["obsidian_codes"].update_many({}, {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert client.post(f"{D}/connect", json={"code": late, "vault": "v"}).status_code == 400


def test_one_folder_per_workspace_and_only_your_own(o):
    assert code(o["ws"]).status_code == 409
    o["as_user"]("user_b")
    assert code(o["ws"]).status_code == 404
    assert client.get(f"{O}/links").json()["links"] == []
    assert client.delete(f"{O}/links/{o['link']}").status_code == 404
    assert client.patch(f"{O}/links/{o['link']}", json={"tutor": True}).status_code == 404


def test_the_key_is_stored_hashed_and_opens_only_its_own_link(o):
    assert o["secret"] not in str([list(o["db"][n].find()) for n in ("obsidian_links", "obsidian_codes")])
    app.dependency_overrides = {}
    assert client.get("/api/v1/notebook/pages", headers=o["key"]).status_code == 401
    assert client.get(f"{O}/links", headers=o["key"]).status_code == 401
    assert client.get(f"{D}/state", headers={"Authorization": "Bearer obs_wrong"}).status_code == 401
    assert client.get(f"{D}/state").status_code == 401
    theirs = notebook.create("user_b", workspaces.get_default("user_b")["id"], "Private", doc("secret"))
    other = notebook.create("user_a", workspaces.get_default("user_a")["id"], "Elsewhere", doc("x"))
    for page_id in (theirs["id"], other["id"]):
        page = {"id": page_id, "path": "x", "title": "x", "parent_id": None, "version": 1}
        assert client.get(f"{D}/pages/{page_id}", headers=o["key"]).status_code == 404
        assert put(o, page, content=doc("hacked")).status_code == 404
        assert client.post(f"{D}/pages/{page_id}/trash", json={"base_version": 1}, headers=o["key"]).status_code == 404
        assert page_id not in state(o)
    o["db"]["users"].update_one({"uid": "user_a"}, {"$set": {"disabled": True}})
    assert client.get(f"{D}/state", headers=o["key"]).status_code == 401


def test_disconnecting_keeps_pages_and_ends_the_key(o):
    page = note(o, read_only_reason="It has images.")
    assert client.delete(f"{O}/links/{o['link']}").status_code == 204
    assert client.get(f"{D}/state", headers=o["key"]).status_code == 401
    kept = notebook.get("user_a", page["id"])
    assert kept["obsidian"] is False and kept["read_only_reason"] is None
    assert o["db"]["obsidian_notes"].count_documents({}) == 0
    assert code(o["ws"]).status_code == 200


# --- Syncing -----------------------------------------------------------------------

def test_state_has_records_but_no_text(o):
    page = note(o, text="PRIVATE")
    mine = notebook.create("user_a", o["ws"], "Mine", doc("PRIVATE"))
    raw = client.get(f"{D}/state", headers=o["key"])
    assert "PRIVATE" not in raw.text
    found = state(o)
    assert found[page["id"]]["record"] == {"path": "Cells", "hash": "h1", "version": 1, "title": "Cells", "parent_id": None}
    assert found[mine["id"]]["record"] is None and found[mine["id"]]["page"]["empty"] is False
    assert client.get(f"{D}/pages/{page['id']}", headers=o["key"]).json()["properties"] == "---\na: 1\n---\n"


def test_a_push_needs_the_version_it_was_decided_on(o):
    page = note(o)
    notebook.save_content("user_a", page["id"], "Cells", doc("typed in StudyBuddy"), 1)
    assert put(o, page, content=doc("from Obsidian")).status_code == 409
    assert "typed in" in str(notebook.get("user_a", page["id"])["content"])
    saved = put(o, {**page, "version": 2}, content=doc("from Obsidian"))
    assert saved.json()["version"] == 3 and state(o)[page["id"]]["record"]["hash"] == "h2"


def test_moving_keeps_the_version_and_renaming_raises_it(o):
    parent, page = note(o, "Bio", file_hash=None, content=None), note(o)
    moved = put(o, page, path="Bio/Cells", parent_id=parent["id"], file_hash="h1").json()
    assert moved["version"] == 1 and notebook.get("user_a", page["id"])["parent_id"] == parent["id"]
    assert put(o, moved, title="Cell", path="Bio/Cell").json()["version"] == 2
    assert put(o, parent, parent_id=page["id"]).status_code == 400


def test_read_only_pages_change_only_from_obsidian(o):
    page = note(o, read_only_reason="It has images.")
    r = client.put(f"/api/v1/notebook/pages/{page['id']}/content", json={"title": "x", "content": doc("x"), "base_version": 1})
    assert r.status_code == 403 and "It has images." in r.json()["detail"]
    freed = put(o, page, content=doc("no images now")).json()
    assert notebook.get("user_a", page["id"])["read_only_reason"] is None
    assert notebook.save_content("user_a", page["id"], "x", doc("y"), freed["version"])["version"] == 3


def test_deleting_a_note_trashes_its_page_unless_it_changed(o):
    page = note(o)
    notebook.save_content("user_a", page["id"], "Cells", doc("newer"), 1)
    bad = client.post(f"{D}/pages/{page['id']}/trash", json={"base_version": 1}, headers=o["key"])
    assert bad.status_code == 409 and notebook.get("user_a", page["id"])["deleted_at"] is None
    assert client.post(f"{D}/pages/{page['id']}/trash", json={"base_version": 2}, headers=o["key"]).status_code == 204
    assert notebook.get("user_a", page["id"])["deleted_at"] and state(o)[page["id"]]["record"] is None
    assert client.post(f"{D}/pages/{page['id']}/restore", headers=o["key"]).status_code == 200


def test_emptying_a_page_keeps_its_text_in_trash_and_its_subpages(o):
    page = note(o, "Bio", text="about biology")
    child = note(o, "Bio/Cells", parent_id=page["id"])
    url = f"{D}/pages/{page['id']}/empty"
    assert client.post(url, json={"base_version": 5}, headers=o["key"]).status_code == 409
    assert notebook.list_pages("user_a", o["ws"], trashed=True) == []
    r = client.post(url, json={"base_version": 1}, headers=o["key"]).json()
    assert (r["hash"], r["version"]) == (None, 2)
    assert o["db"]["notebook_pages"].find_one({"id": page["id"]})["text"] == ""
    assert notebook.get("user_a", child["id"])["parent_id"] == page["id"]
    trashed = notebook.list_pages("user_a", o["ws"], trashed=True)
    assert [(t["title"], t["preview"], t["obsidian"]) for t in trashed] == [("Bio", "about biology", False)]


def test_the_plugin_can_disconnect_itself(o):
    note(o)
    assert client.delete(f"{D}/link", headers=o["key"]).status_code == 204
    assert client.get(f"{D}/state", headers=o["key"]).status_code == 401
    assert o["db"]["notebook_pages"].count_documents({}) == 1


def test_a_page_deleted_for_good_is_reported(o):
    page = note(o)
    notebook.trash("user_a", page["id"])
    notebook.delete_forever("user_a", page["id"])
    assert state(o)[page["id"]]["page"] is None
    assert client.delete(f"{D}/pages/{page['id']}", headers=o["key"]).status_code == 204
    assert state(o) == {}


def test_deleting_a_workspace_removes_its_link(o):
    note(o)
    workspaces._delete_contents("user_a", o["ws"])
    assert [o["db"][n].count_documents({}) for n in ("obsidian_links", "obsidian_notes", "notebook_pages")] == [0, 0, 0]


# --- The tutor ---------------------------------------------------------------------

@pytest.fixture
def tutor(o):
    async def save(doc_id, user_id, chunks, embeddings, pages=None, *, workspace_id):
        o["db"]["documents"].insert_many([{"document_id": doc_id, "user_id": user_id, "workspace_id": workspace_id, "text": c} for c in chunks])
    with patch("apps.documents.routes.embed_texts", lambda chunks: [[0.0]] * len(chunks)), \
            patch.object(document_service, "save_chunks", AsyncMock(side_effect=save)) as saved:
        yield {**o, "saved": saved}


def finish(o):
    r = client.post(f"{D}/finish", json={"problems": [{"path": "Deep", "reason": "Too deep"}]}, headers=o["key"])
    assert r.status_code == 200, r.text
    return r.json()["more"]


def indexed(o):
    return {c["document_id"] for c in o["db"]["documents"].find()}


def test_notes_are_searchable_only_while_the_switch_is_on(tutor):
    o, page = tutor, note(tutor, text="mitochondria")
    finish(o)
    assert indexed(o) == set()
    client.patch(f"{O}/links/{o['link']}", json={"tutor": True})
    finish(o)
    chunk = o["db"]["documents"].find_one()
    assert chunk["document_id"] == page["id"] and chunk["workspace_id"] == o["ws"] and "mitochondria" in chunk["text"]
    finish(o)
    assert o["saved"].call_count == 1  # unchanged pages aren't embedded again
    put(o, page, content=doc("ribosome"))
    finish(o)
    assert [("ribosome" in c["text"], "mitochondria" in c["text"]) for c in o["db"]["documents"].find()] == [(True, False)]
    client.patch(f"{O}/links/{o['link']}", json={"tutor": False})
    assert indexed(o) == set()
    assert client.get(f"{O}/links").json()["links"][0]["problems"] == [{"path": "Deep", "reason": "Too deep"}]


def test_trashed_and_disconnected_notes_leave_the_search_at_once(tutor):
    o = tutor
    client.patch(f"{O}/links/{o['link']}", json={"tutor": True})
    first, second = note(o, "One"), note(o, "Two")
    finish(o)
    notebook.trash("user_a", first["id"])
    assert indexed(o) == {second["id"]}
    notebook.restore("user_a", first["id"])
    finish(o)
    assert indexed(o) == {first["id"], second["id"]}
    client.delete(f"{O}/links/{o['link']}")
    assert indexed(o) == set()


def test_many_notes_are_indexed_in_parts(tutor, monkeypatch):
    monkeypatch.setattr(search, "AT_ONCE", 2)
    client.patch(f"{O}/links/{tutor['link']}", json={"tutor": True})
    for n in range(3):
        note(tutor, f"N{n}")
    assert finish(tutor) is True and finish(tutor) is False and len(indexed(tutor)) == 3


def test_a_synced_page_has_a_name_as_a_source_and_isnt_a_document(tutor):
    page = note(tutor, "Krebs cycle")
    assert document_service.get_filenames([page["id"]]) == {page["id"]: "Krebs cycle"}
    assert document_service.count_user_documents("user_a") == 0
    assert favorites._existing_docs("user_a", [{"sources": [{"doc_id": page["id"]}]}]) == {page["id"]}
