"""Homework and announcements copied from Google Classroom. They belong to the account, not to a workspace."""
import asyncio
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

from pymongo import ASCENDING

from apps.classroom.client import Classroom
from apps.integrations import service as integrations
from apps.integrations.google import IntegrationError
from core.mongo import get_database

logger = logging.getLogger(__name__)

WAIT_MINUTES = 30
LOCK_MINUTES = 5
AT_ONCE = 3
MAX_ITEMS = 1000
# What counts as current for the task board. Older work stays on the Classroom page
BOARD_DUE_DAYS = 14
BOARD_POSTED_DAYS = 30


def _items():
    return get_database()["classroom_items"]


def ensure_indexes():
    _items().create_index([(k, ASCENDING) for k in ("user_id", "course_id", "kind", "google_id")], unique=True)
    _items().create_index([("user_id", ASCENDING), ("kind", ASCENDING), ("due_at", ASCENDING)])


def _connections():
    return get_database()["integrations"]


def _claim(user_id: str, force: bool) -> Optional[dict]:
    """The connection, locked for this sync; None if another is running or the last one was just now."""
    now = datetime.now(timezone.utc)
    free = {"$or": [{"lock_until": None}, {"lock_until": {"$lt": now}}]}
    due = {} if force else {"$or": [{"checked_at": None}, {"checked_at": {"$lt": now - timedelta(minutes=WAIT_MINUTES)}}]}
    return _connections().find_one_and_update(
        {"user_id": user_id, "provider": integrations.CLASSROOM, "status": "connected", "$and": [free, due]},
        {"$set": {"lock_until": now + timedelta(minutes=LOCK_MINUTES)}})


def _save(connection: dict, course: dict, kind: str, found: List[dict]) -> None:
    """Make what's kept for this class match what Google has now."""
    # Disconnected, or announcements switched off, while Google was answering
    now = _connections().find_one({"_id": connection["_id"]})
    if not now or (kind == "announcement" and not now["permissions"]["announcements"]):
        return
    here = {"user_id": connection["user_id"], "course_id": course["id"], "kind": kind}
    for item in found:
        _items().update_one({**here, "google_id": item["google_id"]}, {
            "$set": {**item, "course": course.get("name", "")},
            "$setOnInsert": {"id": f"class_{uuid.uuid4().hex[:16]}", "first_seen": datetime.now(timezone.utc)}}, upsert=True)
    _items().delete_many({**here, "google_id": {"$nin": [i["google_id"] for i in found]}})


async def sync(user_id: str, force: bool = False) -> dict:
    """Copy what's new. `failed` counts the classes that couldn't be read; what was kept for those stays."""
    if force and not integrations.find(user_id, integrations.CLASSROOM):
        raise IntegrationError("Connect Google Classroom in Integrations first.", 409)
    connection = _claim(user_id, force)
    if not connection:
        if force:
            await integrations.access_token(user_id, integrations.CLASSROOM)  # says so if it needs reconnecting
        return {"synced": False, "failed": 0}
    mine = {"_id": connection["_id"]}
    try:
        room = await Classroom.open(user_id)
        courses = await room.courses()
        gate = asyncio.Semaphore(AT_ONCE)

        async def one(course: dict) -> None:
            async with gate:
                homework = await room.homework(course["id"])
                posts = await room.announcements(course["id"]) if connection["permissions"]["announcements"] else None
            _save(connection, course, "homework", homework)
            if posts is not None:
                _save(connection, course, "announcement", posts)

        results = await asyncio.gather(*(one(c) for c in courses), return_exceptions=True)
        errors = [r for r in results if isinstance(r, BaseException)]
        for error in errors:
            # A bug, or permission that has ended, isn't one class's problem
            if not isinstance(error, IntegrationError) or error.status_code == 409:
                raise error
        if errors and len(errors) == len(courses):
            raise errors[0]
        # Classes that ended, or that the student left
        _items().delete_many({"user_id": user_id, "course_id": {"$nin": [c["id"] for c in courses]}})
        if errors:
            logger.warning("Classroom sync: %d of %d classes couldn't be read", len(errors), len(courses))
        return {"synced": True, "failed": len(errors)}
    finally:
        # After a failure too, or every page load would repeat it
        _connections().update_one(mine, {"$set": {"checked_at": datetime.now(timezone.utc), "lock_until": None}})


def _utc(moment: Optional[datetime]) -> Optional[datetime]:
    return moment.replace(tzinfo=timezone.utc) if moment else None


def _status(item: dict) -> str:
    if item["done"]:
        return "done"
    return "missing" if item["due_at"] and _utc(item["due_at"]) < datetime.now(timezone.utc) else "todo"


def _column(item: dict) -> str:
    """The task board's column. Set by the student and kept by syncing; handed in always means done."""
    return "done" if item["done"] else item.get("column", "todo")


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return _utc(moment).isoformat() if moment else None


def _homework_out(item: dict) -> dict:
    return {**{k: item[k] for k in ("id", "title", "text", "course", "link", "files", "late")},
            "due_at": _iso(item["due_at"]), "posted_at": _iso(item["posted_at"]), "status": _status(item), "column": _column(item)}


def homework(user_id: str) -> List[dict]:
    """Soonest due first. Work without a due date comes last."""
    found = _items().find({"user_id": user_id, "kind": "homework"}).sort("due_at", -1).limit(MAX_ITEMS)
    return sorted((_homework_out(i) for i in found), key=lambda i: (i["due_at"] is None, i["due_at"] or "", i["title"]))


def on_board(user_id: str) -> List[dict]:
    """Homework that is current enough for the task board."""
    now = datetime.now(timezone.utc)
    found = _items().find({"user_id": user_id, "kind": "homework", "$or": [
        {"due_at": {"$gte": now - timedelta(days=BOARD_DUE_DAYS)}},
        {"due_at": None, "posted_at": {"$gte": now - timedelta(days=BOARD_POSTED_DAYS)}}]})
    return [_homework_out(i) for i in found]


def move(user_id: str, item_id: str, column: str) -> dict:
    """Put homework in another column of the task board. Nothing changes in Classroom."""
    item = _items().find_one({"id": item_id, "user_id": user_id, "kind": "homework"})
    if not item:
        raise IntegrationError("This homework isn't in Classroom any more. Reload to see the latest.", 404)
    if item["done"] and column != "done":
        raise IntegrationError("This is handed in on Classroom, so it stays in Done.", 409)
    _items().update_one({"_id": item["_id"]}, {"$set": {"column": column}})
    return _homework_out({**item, "column": column})


def announcements(user_id: str) -> List[dict]:
    found = _items().find({"user_id": user_id, "kind": "announcement"}).sort("posted_at", -1).limit(MAX_ITEMS)
    return [{**{k: i[k] for k in ("id", "text", "course", "link", "files")}, "posted_at": _iso(i["posted_at"])} for i in found]


def due_between(user_id: str, first: date, last: date) -> List[dict]:
    """Homework for the calendar, with a day either side: the browser knows the student's own time zone."""
    low = datetime(first.year, first.month, first.day, tzinfo=timezone.utc) - timedelta(days=1)
    high = datetime(last.year, last.month, last.day, tzinfo=timezone.utc) + timedelta(days=2)
    found = _items().find({"user_id": user_id, "kind": "homework", "due_at": {"$gte": low, "$lt": high}}).sort("due_at", ASCENDING)
    return [{"id": i["id"], "title": i["title"], "course": i["course"], "link": i["link"], "due_at": _iso(i["due_at"]), "status": _status(i), "column": _column(i)}
            for i in found]


def reminders(user_id: str, since: datetime, until: datetime) -> List[dict]:
    """In the calendar's reminder format, for homework that isn't handed in or moved to Done."""
    connection = integrations.find(user_id, integrations.CLASSROOM)
    minutes = connection["permissions"]["remind_minutes"] if connection else 0
    if not minutes:
        return []
    before = timedelta(minutes=minutes)
    out = []
    for i in _items().find({"user_id": user_id, "kind": "homework", "done": False, "column": {"$ne": "done"}, "due_at": {"$gt": since + before, "$lte": until + before}}):
        due = _utc(i["due_at"])
        at = due - before
        # A time that had already passed when the homework was first seen wasn't missed
        if at > _utc(i["first_seen"]):
            out.append({"key": f"{i['id']}:{minutes}:{at.isoformat()}", "at": at.isoformat(), "title": f"Due: {i['title']}", "location": i["course"],
                        "all_day": False, "starts_at": due.isoformat(), "day": due.date().isoformat()})
    return out
