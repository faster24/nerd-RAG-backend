"""The student's own calendars and events. They belong to the account, not to a workspace."""
import hashlib
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo

from fastapi import status
from pymongo import ASCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from apps.calendar import recurrence
from apps.classroom import service as classroom
from apps.tasks import service as tasks
from core.mongo import get_database

COLORS = ("violet", "blue", "teal", "green", "amber", "orange", "rose", "slate")
DEFAULT_CALENDARS = (("Classes", "blue"), ("Personal", "green"), ("Study", "violet"))
MAX_CALENDARS = 10
MAX_EVENTS = 1000
MAX_WINDOW_DAYS = 62
MAX_EVENT_DAYS = 31
ALL_DAY_REMINDER_HOUR = 9
GONE = "This event isn't in the calendar any more. Reload to see the latest."


class CalendarError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _calendars():
    return get_database()["calendars"]


def _events():
    return get_database()["calendar_events"]


def ensure_indexes():
    _calendars().create_index("id", unique=True)
    _calendars().create_index("user_id")
    _events().create_index("id", unique=True)
    _events().create_index([("user_id", ASCENDING), ("first_day", ASCENDING)])
    _events().create_index([("user_id", ASCENDING), ("series_id", ASCENDING)])


def _new_id(kind: str) -> str:
    return f"{kind}_{uuid.uuid4().hex[:16]}"


# --- Calendars -------------------------------------------------------------------

def _calendar_out(calendar: dict) -> dict:
    return {k: calendar[k] for k in ("id", "name", "color")}


def list_calendars(user_id: str) -> List[dict]:
    found = list(_calendars().find({"user_id": user_id}).sort("created_at", ASCENDING))
    if not found:
        for i, (name, color) in enumerate(DEFAULT_CALENDARS):
            # The same ids every time, so two first requests at once can't add them twice
            key = hashlib.sha256(f"{user_id}:{name}".encode()).hexdigest()[:16]
            try:
                _calendars().insert_one({"id": f"cal_{key}", "user_id": user_id, "name": name, "color": color,
                                         "created_at": datetime.now(timezone.utc) + timedelta(milliseconds=i)})
            except DuplicateKeyError:
                pass
        found = list(_calendars().find({"user_id": user_id}).sort("created_at", ASCENDING))
    return [_calendar_out(c) for c in found]


def _owned_calendar(user_id: str, calendar_id: str) -> dict:
    calendar = _calendars().find_one({"id": calendar_id, "user_id": user_id})
    if not calendar:
        raise CalendarError("Calendar not found.", status.HTTP_404_NOT_FOUND)
    return calendar


def _calendar_fields(name: str, color: str) -> dict:
    if not name.strip():
        raise CalendarError("Give the calendar a name.")
    if color not in COLORS:
        raise CalendarError("That colour isn't available.")
    return {"name": name.strip(), "color": color}


def create_calendar(user_id: str, name: str, color: str) -> dict:
    fields = _calendar_fields(name, color)
    if len(list_calendars(user_id)) >= MAX_CALENDARS:
        raise CalendarError(f"You can have up to {MAX_CALENDARS} calendars. Delete one to add another.", status.HTTP_409_CONFLICT)
    calendar = {"id": _new_id("cal"), "user_id": user_id, **fields, "created_at": datetime.now(timezone.utc)}
    _calendars().insert_one(calendar)
    return _calendar_out(calendar)


def update_calendar(user_id: str, calendar_id: str, name: str, color: str) -> dict:
    fields = _calendar_fields(name, color)
    calendar = _owned_calendar(user_id, calendar_id)
    _calendars().update_one({"id": calendar_id}, {"$set": fields})
    return _calendar_out({**calendar, **fields})


def delete_calendar(user_id: str, calendar_id: str, move_to: Optional[str] = None, delete_events: bool = False) -> None:
    """Its events have to be moved or deleted, and the caller says which."""
    _owned_calendar(user_id, calendar_id)
    if _calendars().count_documents({"user_id": user_id}) == 1:
        raise CalendarError("You need at least one calendar.", status.HTTP_409_CONFLICT)
    mine = {"user_id": user_id, "calendar_id": calendar_id}
    if move_to:
        if move_to == calendar_id:
            raise CalendarError("Choose a different calendar for its events.")
        _owned_calendar(user_id, move_to)
        _events().update_many(mine, {"$set": {"calendar_id": move_to}, "$inc": {"version": 1}})
    elif delete_events:
        _events().delete_many(mine)
    elif _events().count_documents(mine, limit=1):
        raise CalendarError("Choose what happens to this calendar's events.", status.HTTP_409_CONFLICT)
    _calendars().delete_one({"id": calendar_id, "user_id": user_id})


# --- Events ----------------------------------------------------------------------

def _start_day(event: dict) -> date:
    return date.fromisoformat(event["start"][:10])


def _rule(event: dict) -> Optional[dict]:
    return recurrence.from_rrule(event["rrule"]) if event.get("rrule") else None


def _shift(text: str, days: int) -> str:
    """A saved day or local time, moved by whole days."""
    return (date.fromisoformat(text[:10]) + timedelta(days=days)).isoformat() + text[10:]


def _utc(local: str, zone: str) -> datetime:
    return datetime.fromisoformat(local).replace(tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)


def _spanned(event: dict) -> dict:
    """The event with the days it can appear on, which range lookups use."""
    start = _start_day(event)
    last = recurrence.last_day(_rule(event), start)
    length = (date.fromisoformat(event["end"][:10]) - start).days
    return {**event, "first_day": start.isoformat(), "last_day": (last + timedelta(days=length)).isoformat() if last else None}


def _check(user_id: str, fields: dict, old: Optional[dict] = None) -> dict:
    """The fields to store, from a validated request. `fields["repeat"]` becomes `rrule`."""
    fields = {**fields, "title": fields["title"].strip(), "location": fields["location"].strip(), "notes": fields["notes"].strip()}
    if not fields["title"]:
        raise CalendarError("Give the event a title.")
    _owned_calendar(user_id, fields["calendar_id"])
    # An event keeps its link when the page has since been deleted; only a new link has to work
    if fields["page_id"] and fields["page_id"] != (old or {}).get("page_id") and not get_database()["notebook_pages"].find_one(
            {"id": fields["page_id"], "user_id": user_id, "deleted_at": None}, {"id": 1}):
        raise CalendarError("Page not found.", status.HTTP_404_NOT_FOUND)
    if fields["end"] < fields["start"] or (fields["all_day"] and fields["end"] == fields["start"]):
        raise CalendarError("The event has to end after it starts.")
    start = _start_day(fields)
    if (date.fromisoformat(fields["end"][:10]) - start).days > MAX_EVENT_DAYS:
        raise CalendarError(f"An event can last up to {MAX_EVENT_DAYS} days.")
    rule = fields.pop("repeat")
    if rule:
        move = (recurrence.first_day(rule, start) - start).days
        fields = {**fields, "start": _shift(fields["start"], move), "end": _shift(fields["end"], move)}
        if rule.get("until") and rule["until"] < fields["start"][:10]:
            raise CalendarError("The repeat has to end after the event's first day.")
    return {**fields, "rrule": recurrence.to_rrule(rule) if rule else None}


def _insert(user_id: str, fields: dict, **extra) -> dict:
    if _events().count_documents({"user_id": user_id}) >= MAX_EVENTS:
        raise CalendarError(f"You can have up to {MAX_EVENTS} events. Delete some to add more.", status.HTTP_409_CONFLICT)
    now = datetime.now(timezone.utc)
    event = _spanned({"id": _new_id("event"), "user_id": user_id, **fields, "skipped_days": [], "series_id": None,
                      "series_day": None, "version": 1, "created_at": now, "updated_at": now, **extra})
    _events().insert_one(event)
    return event


def _owned_event(user_id: str, event_id: str) -> dict:
    event = _events().find_one({"id": event_id, "user_id": user_id}, {"_id": 0})
    if not event:
        raise CalendarError(GONE, status.HTTP_404_NOT_FOUND)
    return event


def _save(old: dict, changes: dict) -> dict:
    """Store changes if nobody else changed the event since it was read."""
    event = _spanned({**old, **changes, "version": old["version"] + 1, "updated_at": datetime.now(timezone.utc)})
    saved = _events().find_one_and_replace({"id": old["id"], "user_id": old["user_id"], "version": old["version"]}, dict(event),
                                           return_document=ReturnDocument.AFTER)
    if not saved:
        raise CalendarError("This event was changed somewhere else. Reload to see the latest.", status.HTTP_409_CONFLICT)
    return event


def _happens_on(event: dict, day: date) -> bool:
    return day.isoformat() not in event["skipped_days"] and bool(recurrence.occurrences(_rule(event), _start_day(event), day, day))


def _open(user_id: str, event_id: str, version: int, scope: str, day: str) -> tuple:
    """The event, the day the change is about, and the scope that really applies."""
    event = _owned_event(user_id, event_id)
    if event["version"] != version:
        raise CalendarError("This event was changed somewhere else. Reload to see the latest.", status.HTTP_409_CONFLICT)
    if not event["rrule"]:
        return event, _start_day(event), "all"
    on = date.fromisoformat(day)
    if not _happens_on(event, on):
        raise CalendarError(GONE, status.HTTP_404_NOT_FOUND)
    return event, on, "all" if scope == "following" and on == _start_day(event) else scope


def create(user_id: str, fields: dict) -> dict:
    return _out(_insert(user_id, _check(user_id, fields)))


def _moved_rule(old: Optional[dict], new: Optional[dict], days: int, start: date) -> Optional[dict]:
    """The rule to save when an occurrence moved by `days`: a weekly event dragged to Friday repeats on Fridays."""
    if not days or not old or new != old or old["freq"] != "weekly":
        return new
    if len(old["weekdays"]) > 1 and days % 7:
        raise CalendarError("This event repeats on several days, so only this one can be moved to another day. "
                            "To move the rest, change the days it repeats on.")
    return {**new, "weekdays": [start.weekday()]} if len(old["weekdays"]) == 1 else new


def update(user_id: str, event_id: str, version: int, scope: str, day: str, fields: dict) -> dict:
    """Save the event as `fields` describe it, for this occurrence, this and later ones, or all of them."""
    event, on, scope = _open(user_id, event_id, version, scope, day)
    old_rule = _rule(event)
    if scope == "this":
        single = _insert(user_id, _check(user_id, {**fields, "repeat": None}, event), series_id=event_id, series_day=on.isoformat())
        try:
            _save(event, {"skipped_days": sorted([*event["skipped_days"], on.isoformat()])})
        except CalendarError:
            _events().delete_one({"id": single["id"]})
            raise
        return _out(single)

    moved = (_start_day(fields) - on).days
    rule = _moved_rule(old_rule, fields["repeat"], moved, _start_day(fields))
    if scope == "all":
        if old_rule and rule:
            # The form shows one occurrence; the series starts as far before it as it did
            back = (on - _start_day(event)).days
            fields = {**fields, "start": _shift(fields["start"], -back), "end": _shift(fields["end"], -back)}
        saved = _save(event, {**_check(user_id, {**fields, "repeat": rule}, event),
                              "skipped_days": [_shift(d, moved) for d in event["skipped_days"]] if rule else [],
                              # Given a repeat of its own, a changed occurrence becomes a separate series
                              **({"series_id": None, "series_day": None} if rule else {})})
        _relink(event, saved if rule else None, moved)
        return _out(saved)

    # This and following: a new series from here, and the old one ends the day before
    if rule and rule.get("count") and rule == old_rule:
        rule = {**rule, "count": rule["count"] - recurrence.count_before(old_rule, _start_day(event), on)}
    later = [d for d in event["skipped_days"] if d > on.isoformat()]
    new = _insert(user_id, _check(user_id, {**fields, "repeat": rule}, event), skipped_days=[_shift(d, moved) for d in later] if rule else [])
    try:
        _end_before(event, on)
    except CalendarError:
        _events().delete_one({"id": new["id"]})
        raise
    _relink(event, new if rule else None, moved, on)
    return _out(new)


def _end_before(event: dict, day: date) -> None:
    rule = {**_rule(event), "until": (day - timedelta(days=1)).isoformat(), "count": None}
    _save(event, {"rrule": recurrence.to_rrule(rule), "skipped_days": [d for d in event["skipped_days"] if d < day.isoformat()]})


def _relink(old: dict, series: Optional[dict], moved: int, since: Optional[date] = None) -> None:
    """Point occurrences changed on their own at the series they now belong to, or at none."""
    for single in _events().find({"user_id": old["user_id"], "series_id": old["id"],
                                  **({"series_day": {"$gte": since.isoformat()}} if since else {})}, {"id": 1, "series_day": 1}):
        _events().update_one({"id": single["id"]}, {"$set": {
            "series_id": series["id"] if series else None, "series_day": _shift(single["series_day"], moved) if series else None}})


def delete(user_id: str, event_id: str, version: int, scope: str, day: str) -> None:
    event, on, scope = _open(user_id, event_id, version, scope, day)
    if scope == "this":
        _save(event, {"skipped_days": sorted([*event["skipped_days"], on.isoformat()])})
        return
    if scope == "following":
        _end_before(event, on)
        _events().delete_many({"user_id": user_id, "series_id": event_id, "series_day": {"$gte": on.isoformat()}})
        return
    if not _events().delete_one({"id": event_id, "user_id": user_id, "version": version}).deleted_count:
        raise CalendarError("This event was changed somewhere else. Reload to see the latest.", status.HTTP_409_CONFLICT)
    _events().delete_many({"user_id": user_id, "series_id": event_id})


# --- Reading ---------------------------------------------------------------------

def _out(event: dict, day: Optional[date] = None, page: Optional[dict] = None) -> dict:
    """One occurrence. `starts_at`/`ends_at` are moments (or plain days); `start`/`end` are as typed, in the event's own time zone."""
    move = (day - _start_day(event)).days if day else 0
    start, end = _shift(event["start"], move), _shift(event["end"], move)
    moments = (start, end) if event["all_day"] else tuple(_utc(t, event["timezone"]).isoformat() for t in (start, end))
    return {
        **{k: event[k] for k in ("id", "calendar_id", "title", "location", "notes", "page_id", "all_day", "timezone", "reminders", "version", "series_id")},
        "day": start[:10], "start": start, "end": end, "starts_at": moments[0], "ends_at": moments[1],
        "repeat": _rule(event), "page": page,
    }


def window(low: str, high: str) -> tuple:
    first, last = date.fromisoformat(low), date.fromisoformat(high)
    if not 0 <= (last - first).days <= MAX_WINDOW_DAYS:
        raise CalendarError(f"Ask for up to {MAX_WINDOW_DAYS} days at a time.")
    return first, last


def _pages(user_id: str, events: List[dict]) -> dict:
    ids = list({e["page_id"] for e in events if e["page_id"]})
    found = {p["id"]: p for p in get_database()["notebook_pages"].find(
        {"id": {"$in": ids}, "user_id": user_id, "deleted_at": None}, {"id": 1, "title": 1, "workspace_id": 1})} if ids else {}
    names = {w["id"]: w["name"] for w in get_database()["workspaces"].find(
        {"user_id": user_id, "id": {"$in": [p["workspace_id"] for p in found.values()]}}, {"id": 1, "name": 1})} if found else {}
    return {i: {"id": i, "title": p["title"], "workspace_id": p["workspace_id"], "workspace_name": names.get(p["workspace_id"], "")}
            for i, p in found.items()}


def _between(user_id: str, first: date, last: date, query: Optional[dict] = None) -> List[tuple]:
    """(event, day) for every occurrence on these days, in the event's own time zone."""
    out = []
    for event in _events().find({"user_id": user_id, "first_day": {"$lte": last.isoformat()},
                                 "$or": [{"last_day": None}, {"last_day": {"$gte": first.isoformat()}}], **(query or {})}, {"_id": 0}):
        start = _start_day(event)
        # An event that began earlier can still be going on
        length = (date.fromisoformat(event["end"][:10]) - start).days
        out.extend((event, d) for d in recurrence.occurrences(_rule(event), start, first - timedelta(days=length), last)
                   if d.isoformat() not in event["skipped_days"])
    return out


def list_events(user_id: str, low: str, high: str) -> List[dict]:
    first, last = window(low, high)
    # A day either side, because the same moment can be another day in the student's time zone
    found = _between(user_id, first - timedelta(days=1), last + timedelta(days=1))
    pages = _pages(user_id, [e for e, _ in found])
    return sorted((_out(e, d, pages.get(e["page_id"])) for e, d in found), key=lambda o: o["starts_at"])


def reminders(user_id: str, since: datetime, until: datetime) -> List[dict]:
    """Reminders that fall after `since` and no later than `until`."""
    if not timedelta(0) <= until - since <= timedelta(days=3):
        raise CalendarError("Ask for up to 3 days of reminders at a time.")
    out = []
    # A day more at the end for "1 day before", and one either side for time zones
    for event, day in _between(user_id, since.date() - timedelta(days=1), until.date() + timedelta(days=2), {"reminders": {"$ne": []}}):
        shown = _out(event, day)
        base = _utc(f"{shown['day']}T{ALL_DAY_REMINDER_HOUR:02}:00", event["timezone"]) if event["all_day"] else datetime.fromisoformat(shown["starts_at"])
        saved = event["updated_at"].replace(tzinfo=timezone.utc)
        for minutes in event["reminders"]:
            at = base - timedelta(minutes=minutes)
            # A time that had already passed when the event was saved wasn't missed
            if since < at <= until and at > saved:
                out.append({"key": f"{event['id']}:{shown['day']}:{minutes}:{at.isoformat()}", "at": at.isoformat(), "title": event["title"],
                            "location": event["location"], "all_day": event["all_day"], "starts_at": shown["starts_at"], "day": shown["day"]})
    out += classroom.reminders(user_id, since, until) + tasks.reminders(user_id, since, until, ALL_DAY_REMINDER_HOUR)
    return sorted(out, key=lambda r: r["at"])
