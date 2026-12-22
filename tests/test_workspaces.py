from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from apps.workspaces import service as workspaces
from manage import app

client = TestClient(app)
W = "/api/v1/workspaces"


@pytest.fixture
def ws_db(test_db, as_user):
    workspaces.ensure_indexes()
    as_user("user_a")
    return test_db


def test_general_is_created_once_and_listed_first(ws_db):
    with ThreadPoolExecutor(6) as pool:
        ids = {w["id"] for w in pool.map(lambda _: workspaces.get_default("user_a"), range(6))}
    assert len(ids) == 1
    client.post(W, json={"name": "Biology"})
    names = [w["name"] for w in client.get(W).json()["workspaces"]]
    assert names == ["General", "Biology"]


def test_create_validates_and_caps_active_workspaces(ws_db):
    assert client.post(W, json={"name": "   "}).status_code == 400
    assert client.post(W, json={"name": "X", "instructions": "a" * 1001}).status_code == 422
    for i in range(workspaces.MAX_ACTIVE_WORKSPACES - 1):  # General is the 20th
        assert client.post(W, json={"name": f"S{i}"}).status_code == 201
    full = client.post(W, json={"name": "one too many"})
    assert full.status_code == 409 and "Archive one" in full.json()["detail"]


def test_archive_frees_a_slot_and_restore_checks_the_cap(ws_db):
    first = client.post(W, json={"name": "S0"}).json()
    for i in range(1, workspaces.MAX_ACTIVE_WORKSPACES - 1):
        client.post(W, json={"name": f"S{i}"})
    assert client.patch(f"{W}/{first['id']}", json={"archived": True}).json()["archived"] is True
    assert client.post(W, json={"name": "new"}).status_code == 201  # archived one doesn't count
    assert client.patch(f"{W}/{first['id']}", json={"archived": False}).status_code == 409  # full again


def test_general_cannot_be_archived_or_deleted(ws_db):
    general = workspaces.get_default("user_a")
    assert client.patch(f"{W}/{general['id']}", json={"archived": True}).status_code == 400
    assert client.delete(f"{W}/{general['id']}").status_code == 400


def test_delete_only_after_archive(ws_db):
    ws = client.post(W, json={"name": "Chem"}).json()
    assert client.delete(f"{W}/{ws['id']}").status_code == 409
    client.patch(f"{W}/{ws['id']}", json={"archived": True})
    assert client.delete(f"{W}/{ws['id']}").status_code == 200
    assert all(w["id"] != ws["id"] for w in client.get(W).json()["workspaces"])


def test_rename_and_instructions(ws_db):
    ws = client.post(W, json={"name": "Phys"}).json()
    r = client.patch(f"{W}/{ws['id']}", json={"name": "Physics", "instructions": "  Use SI units.  "}).json()
    assert (r["name"], r["instructions"]) == ("Physics", "Use SI units.")


def test_other_users_workspaces_are_invisible(ws_db, as_user):
    ws = client.post(W, json={"name": "Mine"}).json()
    as_user("user_b")
    assert client.patch(f"{W}/{ws['id']}", json={"name": "stolen"}).status_code == 404
    assert client.delete(f"{W}/{ws['id']}").status_code == 404
    assert [w["name"] for w in client.get(W).json()["workspaces"]] == ["General"]


@pytest.mark.asyncio
async def test_current_workspace_dependency(ws_db):
    from fastapi import HTTPException
    from apps.workspaces.deps import current_workspace
    user = {"uid": "user_a", "role": "student"}
    default = await current_workspace(None, user)
    assert default["workspace_is_default"] is True
    bio = workspaces.create("user_a", "Biology", "Be brief.")
    picked = await current_workspace(bio["id"], user)
    assert (picked["workspace_id"], picked["instructions"]) == (bio["id"], "Be brief.")
    workspaces.update("user_a", bio["id"], archived=True)
    with pytest.raises(HTTPException) as e:
        await current_workspace(bio["id"], user)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException):
        await current_workspace(bio["id"], {"uid": "user_b", "role": "student"})
