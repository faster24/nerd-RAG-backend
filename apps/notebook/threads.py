"""Conversations with page AI, each attached to a page and usually to one block of it."""
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import status
from pymongo import ASCENDING, DESCENDING, ReturnDocument

from apps.notebook import service as notebook
from apps.notebook.service import NotebookError, _iso
from core.mongo import get_database

MAX_THREADS_PER_PAGE = 100
MAX_MESSAGES = 100
ABOUT_CHARS = 500


def _threads():
    return get_database()["notebook_threads"]


def ensure_indexes():
    _threads().create_index("id", unique=True)
    _threads().create_index([("user_id", ASCENDING), ("page_id", ASCENDING), ("updated_at", DESCENDING)])


def message(role: str, content: str, sources: Optional[List[dict]] = None, suggestion: Optional[dict] = None) -> dict:
    return {"id": f"nmsg_{uuid.uuid4().hex[:16]}", "role": role, "content": content, "sources": sources or [],
            "suggestion": suggestion, "created_at": datetime.now(timezone.utc)}


def summary(thread: dict) -> dict:
    out = {k: thread.get(k) for k in ("id", "page_id", "block_id", "action")}
    # `text` is what the conversation is about; `about` still describes it once the block is gone
    return {**out, "about": thread["text"][:ABOUT_CHARS], "updated_at": _iso(thread["updated_at"])}


def detail(thread: dict) -> dict:
    return {**summary(thread), "text": thread["text"], "messages": [{**m, "created_at": _iso(m["created_at"])} for m in thread["messages"]]}


def open_page(user_id: str, page_id: str) -> dict:
    page = notebook._owned(user_id, page_id)
    if page.get("deleted_at"):
        raise NotebookError("This page is in Trash. Restore it first.", status.HTTP_404_NOT_FOUND)
    return page


def owned(user_id: str, thread_id: str) -> dict:
    thread = _threads().find_one({"id": thread_id, "user_id": user_id})
    if not thread:
        raise NotebookError("Conversation not found.", status.HTTP_404_NOT_FOUND)
    return thread


def check_room(user_id: str, page_id: str, thread: Optional[dict] = None) -> None:
    """Before the AI is asked, so a full page or conversation doesn't cost a request."""
    if thread is None:
        if _threads().count_documents({"user_id": user_id, "page_id": page_id}) >= MAX_THREADS_PER_PAGE:
            raise NotebookError(f"This page has {MAX_THREADS_PER_PAGE} conversations. Delete some to start another.",
                                status.HTTP_409_CONFLICT)
    elif len(thread["messages"]) + 2 > MAX_MESSAGES:
        raise NotebookError("This conversation is full. Start a new one.", status.HTTP_409_CONFLICT)


def create(user_id: str, page_id: str, action: str, text: str, block_id: Optional[str], messages: List[dict]) -> dict:
    page = notebook._owned(user_id, page_id)  # again: it may have been deleted while the AI was answering
    thread = {"id": f"thread_{uuid.uuid4().hex[:16]}", "user_id": user_id, "workspace_id": page["workspace_id"],
              "page_id": page_id, "block_id": block_id, "action": action, "text": text, "messages": messages,
              "created_at": messages[0]["created_at"], "updated_at": messages[-1]["created_at"]}
    _threads().insert_one(thread)
    return detail(thread)


def append(user_id: str, thread_id: str, messages: List[dict], text: Optional[str] = None) -> dict:
    changes = {"updated_at": messages[-1]["created_at"], **({"text": text} if text else {})}
    thread = _threads().find_one_and_update(
        {"id": thread_id, "user_id": user_id},
        {"$push": {"messages": {"$each": messages}}, "$set": changes}, return_document=ReturnDocument.AFTER)
    return detail(thread or owned(user_id, thread_id))


def list_for(user_id: str, page_id: str) -> List[dict]:
    notebook._owned(user_id, page_id)
    return [summary(t) for t in _threads().find({"user_id": user_id, "page_id": page_id}, {"messages": 0}).sort("updated_at", DESCENDING)]


def set_status(user_id: str, thread_id: str, message_id: str, value: str) -> None:
    found = _threads().update_one(
        {"id": thread_id, "user_id": user_id, "messages": {"$elemMatch": {"id": message_id, "suggestion": {"$ne": None}}}},
        {"$set": {"messages.$.suggestion.status": value}})
    if not found.matched_count:
        raise NotebookError("Suggestion not found.", status.HTTP_404_NOT_FOUND)


def delete(user_id: str, thread_id: str) -> None:
    if not _threads().delete_one({"id": thread_id, "user_id": user_id}).deleted_count:
        raise NotebookError("Conversation not found.", status.HTTP_404_NOT_FOUND)
