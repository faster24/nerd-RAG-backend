"""Notebook pages: the student's own writing, as a tree of rich-text pages inside a workspace."""
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import status
from pymongo import ASCENDING, ReturnDocument

from core.mongo import get_database

MAX_PAGES_PER_WORKSPACE = 500  # Trash included, so it can't grow without limit
MAX_LEVELS = 5
MAX_TITLE = 200
MAX_TEXT_CHARS = 200_000
MAX_CONTENT_BYTES = 2 * 1024 * 1024
MAX_NODE_DEPTH = 200
PREVIEW_CHARS = 160
COVERS = ("sky", "mint", "sunset", "lavender", "rose", "slate")
EMPTY_DOC = {"type": "doc", "content": [{"type": "paragraph"}]}

_INLINE = {"text", "inlineMath"}


class NotebookError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _pages():
    return get_database()["notebook_pages"]


def ensure_indexes():
    _pages().create_index("id", unique=True)
    _pages().create_index([("user_id", ASCENDING), ("workspace_id", ASCENDING), ("deleted_at", ASCENDING)])


def _not_found() -> NotebookError:
    return NotebookError("Page not found.", status.HTTP_404_NOT_FOUND)


def _iso(value: Optional[datetime]) -> Optional[str]:
    # pymongo returns naive datetimes that are already in UTC
    if value is None:
        return None
    return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).isoformat()


def _summary(page: dict) -> dict:
    out = {k: page.get(k) for k in ("id", "workspace_id", "parent_id", "title", "preview", "icon", "cover", "pinned", "version", "read_only_reason")}
    # Kept in step with an Obsidian note
    out["obsidian"] = bool(page.get("obsidian"))
    return {**out, **{k: _iso(page.get(k)) for k in ("created_at", "updated_at", "deleted_at")}}


def _detail(page: dict) -> dict:
    return {**_summary(page), "content": json.loads(page["content"])}


def _storable(text: str) -> str:
    # Half of a split emoji can't be stored as UTF-8 and would fail every save of the page
    return text.encode("utf-8", "ignore").decode("utf-8")


def plain_text(content: dict) -> str:
    """The document's text, one line per block. A loop, since nested lists can outrun Python's recursion limit."""
    parts, stack = [], [(content, 1)]
    while stack:
        node, depth = stack.pop()
        if not isinstance(node, dict) or not isinstance(node.get("content") or [], list):
            raise NotebookError("This page's content isn't in a format the notebook can store.")
        if depth > MAX_NODE_DEPTH:
            raise NotebookError("This page has too many levels of nesting to save.")
        if node.get("type") not in _INLINE:
            parts.append("\n")
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        text = node.get("text") or attrs.get("latex") or (attrs.get("code") if node.get("type") == "diagram" else None)
        if isinstance(text, str):
            parts.append(text)
        if node.get("type") == "sourceNote" and isinstance(attrs.get("sources"), list):
            parts.append(", ".join(str(s.get("label") or "") for s in attrs["sources"] if isinstance(s, dict)))
        stack.extend((child, depth + 1) for child in reversed(node.get("content") or []))
    return re.sub(r"\s*\n\s*", "\n", "".join(parts)).strip()


def _content_fields(title: str, content: dict) -> dict:
    if content.get("type") != "doc":
        raise NotebookError("This page's content isn't in a format the notebook can store.")
    text = _storable(plain_text(content))
    # Stored as a string: MongoDB allows only 100 levels of nesting, which deeply nested lists can pass
    raw = _storable(json.dumps(content, ensure_ascii=False))
    if len(text) > MAX_TEXT_CHARS or len(raw.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise NotebookError("This page is too long to save. Move part of it to a new page.", 413)
    return {"title": _storable(title).strip()[:MAX_TITLE], "content": raw, "text": text, "preview": text[:PREVIEW_CHARS]}


def _parents(user_id: str, workspace_id: str) -> Dict[str, Optional[str]]:
    query = {"user_id": user_id, "workspace_id": workspace_id, "deleted_at": None}
    return {p["id"]: p.get("parent_id") for p in _pages().find(query, {"id": 1, "parent_id": 1})}


def _path(parents: Dict[str, Optional[str]], page_id: Optional[str]) -> List[str]:
    """The page and its ancestors, nearest first."""
    path = []
    while page_id in parents and page_id not in path:
        path.append(page_id)
        page_id = parents[page_id]
    return path


def _check_parent(parents: Dict[str, Optional[str]], parent_id: str, page_id: Optional[str] = None) -> None:
    if parent_id not in parents:
        raise NotebookError("That parent page isn't available.")
    above = _path(parents, parent_id)
    if page_id in above:
        raise NotebookError("A page can't be moved inside itself.")
    # Levels the moved page brings with it: itself plus its deepest chain of subpages
    paths = [_path(parents, p) for p in parents] if page_id else []
    height = max((path.index(page_id) + 1 for path in paths if page_id in path), default=1)
    if len(above) + height > MAX_LEVELS:
        raise NotebookError(f"Pages can be nested up to {MAX_LEVELS} levels.")


def create(user_id: str, workspace_id: str, title: str = "", content: Optional[dict] = None,
           parent_id: Optional[str] = None) -> dict:
    fields = _content_fields(title, content or EMPTY_DOC)
    if parent_id:
        _check_parent(_parents(user_id, workspace_id), parent_id)
    if _pages().count_documents({"user_id": user_id, "workspace_id": workspace_id}) >= MAX_PAGES_PER_WORKSPACE:
        raise NotebookError(f"This workspace has {MAX_PAGES_PER_WORKSPACE} pages, counting Trash. "
                            "Delete some permanently to add more.", status.HTTP_409_CONFLICT)
    now = datetime.now(timezone.utc)
    page = {"id": f"page_{uuid.uuid4().hex[:16]}", "user_id": user_id, "workspace_id": workspace_id,
            "parent_id": parent_id or None, **fields, "icon": None, "cover": None, "pinned": False, "version": 1,
            "created_at": now, "updated_at": now, "deleted_at": None}
    _pages().insert_one(page)
    return _detail(page)


def _owned(user_id: str, page_id: str) -> dict:
    page = _pages().find_one({"id": page_id, "user_id": user_id})
    if not page:
        raise _not_found()
    return page


def get(user_id: str, page_id: str) -> dict:
    """Trashed pages too, so an old link can offer to restore the page."""
    return _detail(_owned(user_id, page_id))


def list_pages(user_id: str, workspace_id: str, q: Optional[str] = None, trashed: bool = False) -> List[dict]:
    query: dict = {"user_id": user_id, "workspace_id": workspace_id, "deleted_at": {"$ne": None} if trashed else None}
    if q and q.strip():
        match = {"$regex": re.escape(q.strip()), "$options": "i"}
        query["$or"] = [{"title": match}, {"text": match}]
    return [_summary(p) for p in _pages().find(query, {"content": 0, "text": 0}).sort("updated_at", -1)]


def save_content(user_id: str, page_id: str, title: str, content: dict, base_version: int) -> dict:
    fields = _content_fields(title, content)
    # The version is checked and raised in one step, so two saves from the same version can't both win
    page = _pages().find_one_and_update(
        # A synced note the notebook can't hold exactly: saving it here would damage the file in Obsidian
        {"id": page_id, "user_id": user_id, "version": base_version, "deleted_at": None, "read_only_reason": None},
        {"$set": {**fields, "updated_at": datetime.now(timezone.utc)}, "$inc": {"version": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if page:
        return _summary(page)
    current = _owned(user_id, page_id)
    if current.get("read_only_reason"):
        raise NotebookError(f"This page can only be edited in Obsidian. {current['read_only_reason']}", status.HTTP_403_FORBIDDEN)
    if current.get("deleted_at"):
        raise NotebookError("This page is in Trash. Restore it to keep editing.", status.HTTP_404_NOT_FOUND)
    raise NotebookError("This page was changed somewhere else.", status.HTTP_409_CONFLICT)


def update_meta(user_id: str, page_id: str, changes: dict) -> dict:
    """Icon, cover, pinned and parent. The version stays, so these never conflict with typing in another tab."""
    page = _owned(user_id, page_id)
    if page.get("deleted_at"):
        raise NotebookError("This page is in Trash. Restore it first.", status.HTTP_404_NOT_FOUND)
    if changes.get("cover") and changes["cover"] not in COVERS:
        raise NotebookError("That cover isn't available.")
    if changes.get("icon"):
        changes = {**changes, "icon": _storable(changes["icon"])}
    if changes.get("parent_id"):
        _check_parent(_parents(user_id, page["workspace_id"]), changes["parent_id"], page_id)
    if changes:
        _pages().update_one({"id": page_id}, {"$set": changes})
    return _summary({**page, **changes})


def trash(user_id: str, page_id: str) -> None:
    page = _owned(user_id, page_id)
    if page.get("deleted_at"):
        return
    # Subpages move up first, so a failure in between leaves none stranded under a trashed page
    _pages().update_many({"user_id": user_id, "parent_id": page_id, "deleted_at": None},
                         {"$set": {"parent_id": page.get("parent_id")}})
    _pages().update_one({"id": page_id}, {"$set": {"deleted_at": datetime.now(timezone.utc)}})
    if page.get("obsidian"):
        from apps.obsidian import search
        search.forget_page(page_id)  # the tutor stops using it now, not at the next sync


def restore(user_id: str, page_id: str) -> dict:
    page = _owned(user_id, page_id)
    if not page.get("deleted_at"):
        return _summary(page)
    parent_id = page.get("parent_id")
    if parent_id:
        try:
            _check_parent(_parents(user_id, page["workspace_id"]), parent_id)
        except NotebookError:  # the old parent is gone or now too deep: back to the top level
            parent_id = None
    changes = {"parent_id": parent_id, "deleted_at": None}
    _pages().update_one({"id": page_id}, {"$set": changes})
    return _summary({**page, **changes})


def delete_forever(user_id: str, page_id: str) -> None:
    if not _owned(user_id, page_id).get("deleted_at"):
        raise NotebookError("Move the page to Trash before deleting it permanently.", status.HTTP_409_CONFLICT)
    _pages().delete_one({"id": page_id, "user_id": user_id, "deleted_at": {"$ne": None}})
    get_database()["notebook_threads"].delete_many({"user_id": user_id, "page_id": page_id})
