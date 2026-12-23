"""What the plugin reads and writes. It decides what to do; every write here names the page version it was decided on.

A record in `obsidian_notes` holds how a note and its page looked when they last matched.
"""
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import status
from pymongo import ReturnDocument

from apps.notebook import service as notebook
from apps.notebook.service import NotebookError
from core.mongo import get_database

_RECORD = ("path", "hash", "version", "title", "parent_id")


def _notes():
    return get_database()["obsidian_notes"]


def _pages():
    return get_database()["notebook_pages"]


def _scope(link: dict) -> dict:
    return {"user_id": link["user_id"], "workspace_id": link["workspace_id"]}


def _page(link: dict, page_id: str) -> dict:
    page = _pages().find_one({"id": page_id, **_scope(link)})
    if not page:
        raise NotebookError("Page not found.", status.HTTP_404_NOT_FOUND)
    return page


def state(link: dict) -> dict:
    """Every page and record, without text. A record whose page was deleted for good comes with `page: null`."""
    records = {n["page_id"]: {k: n[k] for k in _RECORD} for n in _notes().find({"link_id": link["id"]})}
    pages = []
    for p in _pages().find(_scope(link), {"content": 0}):
        pages.append({"id": p["id"], "page": {"title": p["title"], "parent_id": p.get("parent_id"), "version": p["version"],
                                              "trashed": p["deleted_at"] is not None, "empty": not p["text"].strip()},
                      "record": records.pop(p["id"], None)})
    return {"pages": pages + [{"id": i, "page": None, "record": r} for i, r in records.items()]}


def read(link: dict, page_id: str) -> dict:
    page = _page(link, page_id)
    record = _notes().find_one({"link_id": link["id"], "page_id": page_id}) or {}
    return {**notebook._detail(page), "properties": record.get("properties", "")}


def _remember(link: dict, page: dict, path: str, file_hash: Optional[str], properties: Optional[str] = None) -> dict:
    record = {"path": path, "hash": file_hash, "version": page["version"], "title": page["title"], "parent_id": page.get("parent_id")}
    extra = {} if properties is None else {"properties": notebook._storable(properties)}
    # Not after a disconnect: the record would belong to nothing
    if not get_database()["obsidian_links"].find_one({"id": link["id"]}, {"_id": 1}):
        raise NotebookError("This folder is no longer linked.", status.HTTP_401_UNAUTHORIZED)
    _notes().update_one({"link_id": link["id"], "page_id": page["id"]},
                        {"$set": {**record, **extra}, "$setOnInsert": {"indexed": None}}, upsert=True)
    _pages().update_one({"id": page["id"]}, {"$set": {"obsidian": True}})
    return {"id": page["id"], **record}


def create(link: dict, *, path: str, file_hash: Optional[str], title: str, parent_id: Optional[str], content: Optional[dict],
           properties: str, read_only_reason: Optional[str]) -> dict:
    page = notebook.create(link["user_id"], link["workspace_id"], title, content, parent_id)
    if read_only_reason:
        _pages().update_one({"id": page["id"]}, {"$set": {"read_only_reason": read_only_reason}})
    return _remember(link, page, path, file_hash, properties)


def write(link: dict, page_id: str, base_version: int, *, path: str, file_hash: Optional[str], title: str, parent_id: Optional[str],
          content: Optional[dict], properties: Optional[str], read_only_reason: Optional[str]) -> dict:
    """Bring a page in line with its note. Without `content`, only its title and place change."""
    page = _page(link, page_id)
    if page["deleted_at"]:
        raise NotebookError("This page is in Trash.", status.HTTP_409_CONFLICT)
    if parent_id and parent_id != page.get("parent_id"):
        notebook._check_parent(notebook._parents(link["user_id"], link["workspace_id"]), parent_id, page_id)
    title = notebook._storable(title).strip()[:notebook.MAX_TITLE]
    changes: dict = {"parent_id": parent_id}
    if content is not None:
        changes.update(notebook._content_fields(title, content), read_only_reason=read_only_reason)
    else:
        changes["title"] = title
    # A move alone keeps the version, as in the notebook, so it can't disturb someone typing
    text_changed = content is not None or title != page["title"]
    update: dict = {"$set": {**changes, **({"updated_at": datetime.now(timezone.utc)} if text_changed else {})}}
    if text_changed:
        update["$inc"] = {"version": 1}
    saved = _pages().find_one_and_update({"id": page_id, "version": base_version, "deleted_at": None}, update, return_document=ReturnDocument.AFTER)
    if not saved:
        raise NotebookError("This page was changed somewhere else.", status.HTTP_409_CONFLICT)
    return _remember(link, saved, path, file_hash, properties)


def confirm(link: dict, page_id: str, version: int, *, path: str, file_hash: Optional[str], title: str, parent_id: Optional[str],
            properties: Optional[str]) -> dict:
    """The file now matches this version of the page. If the page has moved on since, the next sync sees that by itself."""
    page = _page(link, page_id)
    return _remember(link, {**page, "version": version, "title": title, "parent_id": parent_id}, path, file_hash, properties)


def trash(link: dict, page_id: str, base_version: int) -> None:
    """The note was deleted. Refused if the page has changed since, because then the page wins."""
    page = _page(link, page_id)
    if page["version"] != base_version:
        raise NotebookError("This page was changed somewhere else.", status.HTTP_409_CONFLICT)
    notebook.trash(link["user_id"], page_id)
    forget(link, page_id)


def empty(link: dict, page_id: str, base_version: int) -> dict:
    """The note was deleted but its folder stays, so the page stays for its subpages. Its text goes to Trash as a page of its own."""
    page = _page(link, page_id)
    if page["deleted_at"] or page["version"] != base_version:
        raise NotebookError("This page was changed somewhere else.", status.HTTP_409_CONFLICT)
    record = _notes().find_one({"link_id": link["id"], "page_id": page_id})
    if not record:
        raise NotebookError("Page not found.", status.HTTP_404_NOT_FOUND)
    # The copy first: if this stops half-way there is one too many, not one too few
    copy = {k: v for k, v in page.items() if k not in ("_id", "obsidian", "read_only_reason")}
    copy_id = f"page_{uuid.uuid4().hex[:16]}"
    _pages().insert_one({**copy, "id": copy_id, "deleted_at": datetime.now(timezone.utc)})
    try:
        return write(link, page_id, base_version, path=record["path"], file_hash=None, title=page["title"], parent_id=page.get("parent_id"),
                     content=notebook.EMPTY_DOC, properties="", read_only_reason=None)
    except NotebookError:
        _pages().delete_one({"id": copy_id})
        raise


def restore(link: dict, page_id: str) -> dict:
    _page(link, page_id)
    return notebook.restore(link["user_id"], page_id)


def forget(link: dict, page_id: str) -> None:
    from apps.obsidian import search
    search.forget_page(page_id)
    _notes().delete_one({"link_id": link["id"], "page_id": page_id})
    _pages().update_one({"id": page_id, **_scope(link)}, {"$unset": {"obsidian": "", "read_only_reason": ""}})
