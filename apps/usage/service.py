"""Per-user AI and upload usage, the global spend total and the AI pause switch.

Every provider call is recorded with its cost, so the spend cap sees real spend. Only calls that gave
the student a usable result are marked `counted` and use up their daily limit.
"""
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bson import ObjectId

from core.mongo import get_database

TASKS = ("chat", "flashcards", "quizzes", "upload")


def _usage():
    return get_database()["ai_usage"]


def ensure_indexes():
    _usage().create_index([("user_id", 1), ("local_day", 1), ("task", 1)])
    _usage().create_index("utc_day")


def _zone(tz: Optional[str]) -> Optional[ZoneInfo]:
    if not tz:
        return None
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def local_day(tz: Optional[str], now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(_zone(tz) or timezone.utc).strftime("%Y-%m-%d")


def utc_day(now: Optional[datetime] = None) -> str:
    return local_day(None, now)


def user_timezone(user_id: str) -> Optional[str]:
    user = get_database()["users"].find_one({"uid": user_id}, {"timezone": 1})
    return (user or {}).get("timezone")


def remember_timezone(user_id: str, tz: Optional[str]) -> None:
    # Set once and never overwritten, so changing timezone can't buy a second day's allowance
    if user_id and _zone(tz):
        get_database()["users"].update_one({"uid": user_id, "timezone": None}, {"$set": {"timezone": tz}})


def record(user_id: str, task: str, *, mode: str, provider: str = "", model: str = "",
           input_tokens: int = 0, output_tokens: int = 0, cost_usd: float = 0.0,
           counted: bool = False, now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    result = _usage().insert_one({
        "user_id": user_id, "task": task, "mode": mode, "provider": provider, "model": model,
        "input_tokens": input_tokens, "output_tokens": output_tokens, "cost_usd": float(cost_usd),
        "counted": counted, "created_at": now,
        "local_day": local_day(user_timezone(user_id), now), "utc_day": utc_day(now),
    })
    return str(result.inserted_id)


def mark_counted(usage_id: Optional[str]) -> None:
    if usage_id:
        _usage().update_one({"_id": ObjectId(usage_id)}, {"$set": {"counted": True}})


def used_today(user_id: str, task: str, now: Optional[datetime] = None) -> int:
    day = local_day(user_timezone(user_id), now)
    return _usage().count_documents({"user_id": user_id, "task": task, "local_day": day, "counted": True})


def spend_today_utc(now: Optional[datetime] = None) -> float:
    rows = list(_usage().aggregate([
        {"$match": {"utc_day": utc_day(now)}},
        {"$group": {"_id": None, "total": {"$sum": "$cost_usd"}}},
    ]))
    return rows[0]["total"] if rows else 0.0


def is_paused() -> bool:
    doc = get_database()["ai_settings"].find_one({"_id": "global"})
    return bool((doc or {}).get("paused"))


def set_paused(paused: bool) -> None:
    get_database()["ai_settings"].update_one({"_id": "global"}, {"$set": {"paused": paused}}, upsert=True)
