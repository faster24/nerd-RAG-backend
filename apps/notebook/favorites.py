"""Favorites: full copies of chat answers and document passages, kept even if the original is deleted."""
import re
import uuid
from datetime import datetime, timezone
from typing import List, Optional, Set

from fastapi import status
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from apps.documents.service import document_service
from apps.notebook.service import NotebookError, _iso
from apps.workspaces import service as workspaces
from core.mongo import get_database

MAX_FAVORITES_PER_WORKSPACE = 500
PREVIEW_CHARS = 300


def _favorites():
    return get_database()["notebook_favorites"]


def ensure_indexes():
    _favorites().create_index("id", unique=True)
    _favorites().create_index([("user_id", ASCENDING), ("workspace_id", ASCENDING), ("source_key", ASCENDING)], unique=True)


def _not_found(what: str) -> NotebookError:
    return NotebookError(f"{what} not found.", status.HTTP_404_NOT_FOUND)


def _existing_docs(user_id: str, favorites: List[dict]) -> Set[str]:
    ids = {s["doc_id"] for f in favorites for s in f["sources"] if s.get("doc_id")}
    if not ids:
        return set()
    query = {"id": {"$in": list(ids)}, "user_id": user_id}
    # A source can also be a synced notebook page
    return {d["id"] for coll, extra in ((document_service.db.metadata, {}), (get_database()["notebook_pages"], {"deleted_at": None}))
            for d in coll.find({**query, **extra}, {"id": 1})}


def _out(favorite: dict, existing: Set[str], full: bool) -> dict:
    out = {k: favorite.get(k) for k in ("id", "workspace_id", "kind", "source_key", "question")}
    # Worked out on each read: documents come and go after the favorite is saved
    out["sources"] = [{**s, "available": s["doc_id"] in existing} if s.get("doc_id") else s for s in favorite["sources"]]
    out["preview"] = favorite["text"][:PREVIEW_CHARS]
    out["created_at"] = _iso(favorite["created_at"])
    return {**out, "text": favorite["text"]} if full else out


def _one(user_id: str, favorite: dict) -> dict:
    return _out(favorite, _existing_docs(user_id, [favorite]), full=True)


def _save(user_id: str, workspace_id: Optional[str], source_key: str, fields: dict) -> dict:
    """Store a copy once; saving the same thing again returns the first copy."""
    # Records from before workspaces belong to General
    workspace_id = workspace_id or workspaces.get_default(user_id)["id"]
    key = {"user_id": user_id, "workspace_id": workspace_id, "source_key": source_key}
    found = _favorites().find_one(key)
    if found:
        return _one(user_id, found)
    if _favorites().count_documents({"user_id": user_id, "workspace_id": workspace_id}) >= MAX_FAVORITES_PER_WORKSPACE:
        raise NotebookError(f"This workspace has {MAX_FAVORITES_PER_WORKSPACE} favorites. Delete some to add more.",
                            status.HTTP_409_CONFLICT)
    new = {"id": f"fav_{uuid.uuid4().hex[:16]}", "created_at": datetime.now(timezone.utc), **fields}
    try:
        saved = _favorites().find_one_and_update(key, {"$setOnInsert": new}, upsert=True, return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:  # two saves at once: the other one stored it
        saved = _favorites().find_one(key)
        if not saved:
            raise
    return _one(user_id, saved)


def save_chat(user_id: str, message_id: str) -> dict:
    db = get_database()
    answer = db["chat_messages"].find_one({"id": message_id, "user_id": user_id, "role": "assistant"})
    session = answer and db["chat_sessions"].find_one({"id": answer["session_id"], "user_id": user_id})
    if not session:
        raise _not_found("Answer")
    question = db["chat_messages"].find_one(
        {"session_id": session["id"], "role": "user", "_id": {"$lt": answer["_id"]}}, sort=[("_id", DESCENDING)])
    return _save(user_id, session.get("workspace_id"), f"chat:{message_id}", {
        "kind": "chat", "question": (question or {}).get("content"), "text": answer["content"],
        "sources": answer.get("sources") or []})


def save_passage(user_id: str, doc_id: str, chunk_index: int) -> dict:
    doc = document_service.db.metadata.find_one({"id": doc_id, "user_id": user_id})
    chunk = doc and document_service.collection.find_one(
        {"document_id": doc_id, "chunk_index": chunk_index}, {"text": 1, "page": 1})
    if not chunk:
        raise _not_found("Passage")
    return _save(user_id, doc.get("workspace_id"), f"passage:{doc_id}:{chunk_index}", {
        "kind": "passage", "question": None, "text": chunk["text"],
        "sources": [{"doc_id": doc_id, "filename": doc["filename"], "page": chunk.get("page"), "chunk_index": chunk_index}]})


def list_favorites(user_id: str, workspace_id: str, q: Optional[str] = None) -> List[dict]:
    query: dict = {"user_id": user_id, "workspace_id": workspace_id}
    if q and q.strip():
        match = {"$regex": re.escape(q.strip()), "$options": "i"}
        query["$or"] = [{"question": match}, {"text": match}, {"sources.filename": match}]
    found = list(_favorites().find(query).sort([("created_at", DESCENDING), ("_id", DESCENDING)]))
    existing = _existing_docs(user_id, found)
    return [_out(f, existing, full=False) for f in found]


def get(user_id: str, favorite_id: str) -> dict:
    favorite = _favorites().find_one({"id": favorite_id, "user_id": user_id})
    if not favorite:
        raise _not_found("Favorite")
    return _one(user_id, favorite)


def delete(user_id: str, favorite_id: str) -> None:
    if not _favorites().delete_one({"id": favorite_id, "user_id": user_id}).deleted_count:
        raise _not_found("Favorite")
