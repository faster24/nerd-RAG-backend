"""Synced notes in the tutor's search. They share the documents' chunks, under the page's id, and aren't listed as documents."""
from core.mongo import get_database
from core.settings import settings

AT_ONCE = 20  # embedding is slow, so the plugin asks again while there are more


def _notes():
    return get_database()["obsidian_notes"]


def _chunks():
    from apps.documents.service import document_service
    return document_service.collection


def forget_page(page_id: str) -> None:
    _chunks().delete_many({"document_id": page_id})
    _notes().update_many({"page_id": page_id}, {"$set": {"indexed": None}})


def forget_link(link_id: str) -> None:
    ids = [n["page_id"] for n in _notes().find({"link_id": link_id}, {"page_id": 1})]
    _chunks().delete_many({"document_id": {"$in": ids}})
    _notes().update_many({"link_id": link_id}, {"$set": {"indexed": None}})


async def update(link: dict) -> bool:
    """Index pages that changed since last time. True if some are still waiting."""
    # Read again: the student may have switched it off since this request started
    current = get_database()["obsidian_links"].find_one({"id": link["id"]})
    if not current or not current["tutor"]:
        return False
    from apps.documents.routes import index_pages
    indexed = {n["page_id"]: n.get("indexed") for n in _notes().find({"link_id": link["id"]})}
    pages = get_database()["notebook_pages"].find({"id": {"$in": list(indexed)}, "user_id": link["user_id"], "deleted_at": None},
                                                  {"id": 1, "version": 1})
    waiting = [p["id"] for p in pages if indexed[p["id"]] != p["version"]]
    for page_id in waiting[:AT_ONCE]:
        page = get_database()["notebook_pages"].find_one({"id": page_id, "deleted_at": None})
        if not page:
            continue
        _chunks().delete_many({"document_id": page_id})
        if page["text"].strip():
            await index_pages(page_id, link["user_id"], [(None, f"{page['title']}\n\n{page['text']}")],
                              settings.chunk_size, settings.chunk_overlap, workspace_id=page["workspace_id"])
        _notes().update_one({"link_id": link["id"], "page_id": page_id}, {"$set": {"indexed": page["version"]}})
    return len(waiting) > AT_ONCE
