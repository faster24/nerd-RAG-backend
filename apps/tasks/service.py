"""The student's own tasks for the task board. They belong to the account, not to a workspace."""
import uuid
from datetime import datetime, timedelta, timezone
from typing import List
from zoneinfo import ZoneInfo

from fastapi import status
from pymongo import ASCENDING

from core.mongo import get_database

MAX_TASKS = 500
KEEP_DONE_DAYS = 14
DAY_MINUTES = 1440
GONE = "This task isn't on the board any more. Reload to see the latest."


class TaskError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _tasks():
    return get_database()["tasks"]


def ensure_indexes():
    _tasks().create_index("id", unique=True)
    _tasks().create_index([("user_id", ASCENDING), ("due_day", ASCENDING)])
    # MongoDB deletes finished tasks by itself. Unfinished ones have no `done_at`, so they never expire
    _tasks().create_index("done_at", expireAfterSeconds=KEEP_DONE_DAYS * DAY_MINUTES * 60)


def _utc(day: str, time: str, zone: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{time}").replace(tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)


def _iso(moment):
    return moment.replace(tzinfo=timezone.utc).isoformat() if moment else None


def _out(task: dict) -> dict:
    return {**{k: task[k] for k in ("id", "title", "notes", "checklist", "due_day", "due_time", "remind_minutes", "column")},
            "due_at": _iso(task["due_at"]), "created_at": _iso(task["created_at"])}


def _planned(task: dict) -> dict:
    """The task with the parts that follow from its due date."""
    if not task["due_day"]:
        return {**task, "due_time": None, "due_at": None}
    # An hour before needs a time to count from
    remind = task["remind_minutes"] if task["due_time"] or task["remind_minutes"] != 60 else DAY_MINUTES
    return {**task, "remind_minutes": remind, "due_at": _utc(task["due_day"], task["due_time"] or "23:59", task["timezone"])}


def _owned(user_id: str, task_id: str) -> dict:
    task = _tasks().find_one({"id": task_id, "user_id": user_id})
    if not task:
        raise TaskError(GONE, status.HTTP_404_NOT_FOUND)
    return task


def list_for(user_id: str) -> List[dict]:
    return [_out(t) for t in _tasks().find({"user_id": user_id}).sort("created_at", -1)]


def create(user_id: str, fields: dict) -> dict:
    if _tasks().count_documents({"user_id": user_id}) >= MAX_TASKS:
        raise TaskError(f"You can have up to {MAX_TASKS} tasks. Delete some to add another.", status.HTTP_409_CONFLICT)
    now = datetime.now(timezone.utc)
    task = _planned({"notes": "", "checklist": [], "due_day": None, "due_time": None, "timezone": "UTC", "remind_minutes": DAY_MINUTES, **fields,
                     "id": f"task_{uuid.uuid4().hex[:16]}", "user_id": user_id, "column": "todo", "created_at": now, "scheduled_at": now})
    _tasks().insert_one(task)
    return _out(task)


def update(user_id: str, task_id: str, fields: dict) -> dict:
    old = _owned(user_id, task_id)
    new = _planned({**old, **fields})
    changes = {k: v for k, v in new.items() if k in fields or k in ("due_time", "due_at", "remind_minutes")}
    now = datetime.now(timezone.utc)
    again = old["column"] == "done" != new["column"]
    if again or any(new[k] != old[k] for k in ("due_day", "due_time", "remind_minutes")):
        changes["scheduled_at"] = now
    if new["column"] == "done" and old["column"] != "done":
        changes["done_at"] = now
    _tasks().update_one({"id": task_id, "user_id": user_id}, {"$set": changes, **({"$unset": {"done_at": ""}} if again else {})})
    return _out(_owned(user_id, task_id))


def delete(user_id: str, task_id: str) -> None:
    if not _tasks().delete_one({"id": task_id, "user_id": user_id}).deleted_count:
        raise TaskError(GONE, status.HTTP_404_NOT_FOUND)


def due_between(user_id: str, low: str, high: str) -> List[dict]:
    found = _tasks().find({"user_id": user_id, "due_day": {"$gte": low, "$lte": high}}).sort("due_at", ASCENDING)
    return [{"id": t["id"], "title": t["title"], "day": t["due_day"], "column": t["column"]} for t in found]


def reminders(user_id: str, since: datetime, until: datetime, day_hour: int) -> List[dict]:
    """In the calendar's reminder format, for unfinished tasks. Without a time they count back from `day_hour`."""
    out = []
    for t in _tasks().find({"user_id": user_id, "column": {"$ne": "done"}, "due_day": {"$ne": None}, "remind_minutes": {"$gt": 0}}):
        base = t["due_at"].replace(tzinfo=timezone.utc) if t["due_time"] else _utc(t["due_day"], f"{day_hour:02}:00", t["timezone"])
        at = base - timedelta(minutes=t["remind_minutes"])
        # A time that had already passed when the due date was set wasn't missed
        if since < at <= until and at > t["scheduled_at"].replace(tzinfo=timezone.utc):
            out.append({"key": f"{t['id']}:{t['remind_minutes']}:{at.isoformat()}", "at": at.isoformat(), "title": f"Due: {t['title']}",
                        "location": "", "all_day": not t["due_time"], "starts_at": base.isoformat(), "day": t["due_day"]})
    return out
