"""Personal subject workspaces: each groups a student's documents, chats, cards, quizzes, plans and notebook pages."""
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import status
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from core.mongo import get_database

MAX_ACTIVE_WORKSPACES = 20
MAX_INSTRUCTIONS = 1000
DEFAULT_NAME = "General"


class WorkspaceError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _workspaces():
    return get_database()["workspaces"]


def ensure_indexes():
    _workspaces().create_index([("user_id", ASCENDING), ("archived", ASCENDING)])
    _workspaces().create_index("id", unique=True)
    # Exactly one General per user, even if two first requests race to create it
    _workspaces().create_index("user_id", name="one_default_per_user", unique=True,
                               partialFilterExpression={"is_default": True})


def _out(ws: dict) -> dict:
    return {k: ws.get(k) for k in ("id", "name", "instructions", "archived", "is_default", "created_at")}


def _content_collections():
    from apps.documents.service import document_service
    db = get_database()
    # Messages and attempts belong to a session or quiz, so they follow it
    return [document_service.db.metadata, document_service.collection,
            db["chat_sessions"], db["flashcards"], db["quizzes"], db["exam_plans"],
            db["notebook_pages"], db["notebook_favorites"], db["notebook_threads"]]


def adopt_existing(user_id: str, workspace_id: str) -> None:
    """Put the user's records from before workspaces into this workspace. Safe to repeat."""
    for coll in _content_collections():
        coll.update_many({"user_id": user_id, "workspace_id": {"$exists": False}}, {"$set": {"workspace_id": workspace_id}})


def get_default(user_id: str) -> dict:
    """The user's General workspace, created (and given their older records) the first time it's needed.
    The unique one-default-per-user index (created at startup) stops two first requests both creating one."""
    ws = _workspaces().find_one({"user_id": user_id, "is_default": True})
    if ws:
        return ws
    ws = {"id": f"ws_{uuid.uuid4().hex[:16]}", "user_id": user_id, "name": DEFAULT_NAME, "instructions": "",
          "archived": False, "is_default": True, "created_at": datetime.now(timezone.utc)}
    try:
        _workspaces().insert_one(ws)
    except DuplicateKeyError:  # lost the race: the other request created it
        return _workspaces().find_one({"user_id": user_id, "is_default": True})
    adopt_existing(user_id, ws["id"])
    return ws


def get_owned(user_id: str, workspace_id: str) -> Optional[dict]:
    return _workspaces().find_one({"id": workspace_id, "user_id": user_id})


def instructions_for(user_id: str, workspace_id: Optional[str]) -> str:
    ws = get_owned(user_id, workspace_id) if workspace_id else None
    return (ws or {}).get("instructions") or ""


def list_for(user_id: str) -> List[dict]:
    get_default(user_id)
    return [_out(w) for w in _workspaces().find({"user_id": user_id}).sort([("is_default", -1), ("created_at", ASCENDING)])]


def _clean(name: Optional[str], instructions: Optional[str]) -> dict:
    out = {}
    if name is not None:
        name = name.strip()
        if not name:
            raise WorkspaceError("Give the workspace a name.")
        out["name"] = name[:60]
    if instructions is not None:
        if len(instructions) > MAX_INSTRUCTIONS:
            raise WorkspaceError(f"Instructions can be up to {MAX_INSTRUCTIONS} characters.")
        out["instructions"] = instructions.strip()
    return out


def _check_room(user_id: str) -> None:
    if _workspaces().count_documents({"user_id": user_id, "archived": False}) >= MAX_ACTIVE_WORKSPACES:
        raise WorkspaceError(f"You can have up to {MAX_ACTIVE_WORKSPACES} active workspaces. Archive one to add another.",
                             status.HTTP_409_CONFLICT)


def create(user_id: str, name: str, instructions: str = "") -> dict:
    get_default(user_id)
    fields = _clean(name, instructions or "")
    _check_room(user_id)
    ws = {"id": f"ws_{uuid.uuid4().hex[:16]}", "user_id": user_id, "archived": False, "is_default": False,
          "created_at": datetime.now(timezone.utc), **fields}
    _workspaces().insert_one(ws)
    return _out(ws)


def update(user_id: str, workspace_id: str, name: Optional[str] = None, instructions: Optional[str] = None,
           archived: Optional[bool] = None) -> dict:
    ws = get_owned(user_id, workspace_id)
    if not ws:
        raise WorkspaceError("Workspace not found.", status.HTTP_404_NOT_FOUND)
    fields = _clean(name, instructions)
    if archived is not None and archived != ws["archived"]:
        if ws.get("is_default"):
            raise WorkspaceError("General can't be archived.")
        if not archived:
            _check_room(user_id)
        fields["archived"] = archived
    if fields:
        _workspaces().update_one({"id": workspace_id}, {"$set": fields})
    return _out({**ws, **fields})


def delete(user_id: str, workspace_id: str) -> None:
    ws = get_owned(user_id, workspace_id)
    if not ws:
        raise WorkspaceError("Workspace not found.", status.HTTP_404_NOT_FOUND)
    if ws.get("is_default"):
        raise WorkspaceError("General can't be deleted.")
    if not ws["archived"]:
        raise WorkspaceError("Archive the workspace before deleting it.", status.HTTP_409_CONFLICT)
    _delete_contents(user_id, workspace_id)
    # Last, so a failure part-way leaves an archived workspace the student can delete again
    _workspaces().delete_one({"id": workspace_id})


def _delete_contents(user_id: str, workspace_id: str) -> None:
    """Everything in the workspace. Usage records stay for spending history."""
    from apps.documents.service import document_service
    db, scope = get_database(), {"user_id": user_id, "workspace_id": workspace_id}

    from apps.obsidian import service as obsidian
    obsidian.forget_workspace(user_id, workspace_id)

    def ids(coll, field="id"):
        return [d[field] for d in coll.find(scope, {field: 1})]

    doc_ids = ids(document_service.db.metadata)
    document_service.collection.delete_many({"document_id": {"$in": doc_ids}})
    document_service.collection.delete_many(scope)
    document_service.db.metadata.delete_many(scope)
    db["chat_messages"].delete_many({"session_id": {"$in": ids(db["chat_sessions"])}})
    db["chat_sessions"].delete_many(scope)
    db["quiz_attempts"].delete_many({"quiz_id": {"$in": ids(db["quizzes"])}})
    db["quizzes"].delete_many(scope)
    db["flashcards"].delete_many(scope)
    db["flashcard_decks"].delete_many(scope)
    db["exam_plans"].delete_many(scope)
    db["notebook_pages"].delete_many(scope)
    db["notebook_favorites"].delete_many(scope)
    db["notebook_threads"].delete_many(scope)
