"""Links between an Obsidian folder and a workspace's notebook. The plugin holds a key that works only for its own link."""
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import List

from fastapi import status
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from apps.notebook.service import NotebookError, _iso, _storable
from apps.obsidian import search
from apps.workspaces import service as workspaces
from core.mongo import get_database

CODE_MINUTES = 10
KEY_PREFIX = "obs_"
MAX_PROBLEMS = 50


def _links():
    return get_database()["obsidian_links"]


def _codes():
    return get_database()["obsidian_codes"]


def _notes():
    return get_database()["obsidian_notes"]


def _pages():
    return get_database()["notebook_pages"]


def ensure_indexes():
    _links().create_index("id", unique=True)
    _links().create_index("key_hash", unique=True)
    _links().create_index("workspace_id", unique=True)  # two folders writing to one notebook would fight
    _links().create_index("user_id")
    _codes().create_index("expires_at", expireAfterSeconds=0)
    _notes().create_index([("link_id", ASCENDING), ("page_id", ASCENDING)], unique=True)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _out(link: dict) -> dict:
    ws = workspaces.get_owned(link["user_id"], link["workspace_id"])
    return {**{k: link[k] for k in ("id", "workspace_id", "vault", "folder", "tutor", "problems")},
            "workspace_name": ws["name"] if ws else "", "last_sync": _iso(link["last_sync"]),
            "notes": _notes().count_documents({"link_id": link["id"]})}


def list_for(user_id: str) -> List[dict]:
    return [_out(link) for link in _links().find({"user_id": user_id}).sort("created_at", ASCENDING)]


def _check_free(workspace_id: str) -> None:
    if _links().find_one({"workspace_id": workspace_id}, {"_id": 1}):
        raise NotebookError("This workspace is already linked to an Obsidian folder. Disconnect that one first.", status.HTTP_409_CONFLICT)


def new_code(user_id: str, workspace_id: str) -> str:
    ws = workspaces.get_owned(user_id, workspace_id)
    if not ws or ws.get("archived"):
        raise NotebookError("Workspace not found.", status.HTTP_404_NOT_FOUND)
    _check_free(workspace_id)
    code = secrets.token_urlsafe(24)
    _codes().insert_one({"_id": _hash(code), "user_id": user_id, "workspace_id": workspace_id,
                         "expires_at": datetime.now(timezone.utc) + timedelta(minutes=CODE_MINUTES)})
    return code


def connect(code: str, vault: str, folder: str) -> dict:
    """Swap a code for a key. The key is shown to the plugin once; only its hash is kept."""
    # Taken in one step, so it works once. MongoDB removes expired codes with a delay, so the time is checked too
    found = _codes().find_one_and_delete({"_id": _hash(code), "expires_at": {"$gt": datetime.now(timezone.utc)}})
    if not found:
        raise NotebookError("This code has expired or was already used. Get a new one from Integrations in StudyBuddy.")
    _check_free(found["workspace_id"])
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    link = {"id": f"link_{uuid.uuid4().hex[:16]}", "user_id": found["user_id"], "workspace_id": found["workspace_id"],
            "vault": _storable(vault)[:200], "folder": _storable(folder)[:500], "key_hash": _hash(key), "tutor": False,
            "created_at": datetime.now(timezone.utc), "last_sync": None, "problems": []}
    try:
        _links().insert_one(link)
    except DuplicateKeyError:  # another code for this workspace was used a moment ago
        _check_free(found["workspace_id"])
        raise
    return {"key": key, "link": _out(link)}


def by_key(key: str) -> dict:
    """The link a key belongs to, or None. A blocked student's key stops working too."""
    link = _links().find_one({"key_hash": _hash(key)}) if key.startswith(KEY_PREFIX) else None
    user = link and get_database()["users"].find_one({"uid": link["user_id"]}, {"disabled": 1})
    return link if user and not user.get("disabled") else None


def _owned(user_id: str, link_id: str) -> dict:
    link = _links().find_one({"id": link_id, "user_id": user_id})
    if not link:
        raise NotebookError("This link isn't there any more.", status.HTTP_404_NOT_FOUND)
    return link


def set_tutor(user_id: str, link_id: str, on: bool) -> dict:
    """Turning it on takes effect at the next sync, which indexes the notes."""
    link = _owned(user_id, link_id)
    _links().update_one({"id": link_id}, {"$set": {"tutor": on}})
    if not on:
        search.forget_link(link_id)
    return _out({**link, "tutor": on})


def disconnect(user_id: str, link_id: str) -> None:
    """Notes and pages stay where they are."""
    link = _owned(user_id, link_id)
    # The key first, so a sync that is running can't add records behind this
    _links().delete_one({"id": link_id})
    search.forget_link(link_id)
    _pages().update_many({"user_id": user_id, "workspace_id": link["workspace_id"]}, {"$unset": {"obsidian": "", "read_only_reason": ""}})
    _notes().delete_many({"link_id": link_id})


def forget_workspace(user_id: str, workspace_id: str) -> None:
    for link in _links().find({"user_id": user_id, "workspace_id": workspace_id}):
        disconnect(user_id, link["id"])


def finish(link: dict, problems: List[dict]) -> None:
    _links().update_one({"id": link["id"]}, {"$set": {"last_sync": datetime.now(timezone.utc), "problems": problems[:MAX_PROBLEMS]}})
