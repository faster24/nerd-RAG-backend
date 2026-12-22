"""Repeating events, worked out in whole days. Times are added by the caller, so clock changes can't shift a day.

Every rule here gives at most one occurrence a day, so its day identifies an occurrence.
"""
from datetime import date, datetime, timedelta
from typing import List, Optional

from dateutil.rrule import DAILY, MONTHLY, WEEKLY, rrule

FREQS = {"daily": DAILY, "weekly": WEEKLY, "monthly": MONTHLY}
WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")  # as date.weekday() counts


def to_rrule(rule: dict) -> str:
    """The standard text form, so calendar files can be added later."""
    parts = [f"FREQ={rule['freq'].upper()}", f"INTERVAL={rule['interval']}"]
    if rule["freq"] == "weekly":
        parts.append("BYDAY=" + ",".join(WEEKDAYS[d] for d in rule["weekdays"]))
    if rule.get("until"):
        parts.append("UNTIL=" + rule["until"].replace("-", ""))
    if rule.get("count"):
        parts.append(f"COUNT={rule['count']}")
    return ";".join(parts)


def from_rrule(text: str) -> dict:
    parts = dict(p.split("=") for p in text.split(";"))
    until = parts.get("UNTIL")
    return {
        "freq": parts["FREQ"].lower(), "interval": int(parts["INTERVAL"]),
        "weekdays": [WEEKDAYS.index(d) for d in parts["BYDAY"].split(",")] if "BYDAY" in parts else [],
        "until": f"{until[:4]}-{until[4:6]}-{until[6:]}" if until else None,
        "count": int(parts["COUNT"]) if "COUNT" in parts else None,
    }


def first_day(rule: dict, day: date) -> date:
    """The first day on or after `day` the rule allows: a Mon/Wed class added on a Tuesday starts on Wednesday."""
    while rule["freq"] == "weekly" and day.weekday() not in rule["weekdays"]:
        day += timedelta(days=1)
    return day


def _near(rule: dict, start: date, low: date) -> date:
    """A later start that gives the same days from `low` on, so old series don't count up from their first day."""
    n = rule["interval"]
    if rule["freq"] == "monthly":
        months = (low.year - start.year) * 12 + low.month - start.month
        steps = months // n - 1
        if steps < 1:
            return start
        total = start.year * 12 + start.month - 1 + steps * n
        return date(total // 12, total % 12 + 1, 1)  # the day of the month is given to the rule separately
    days = n * (7 if rule["freq"] == "weekly" else 1)
    return start + timedelta(days=max(0, (low - start).days // days - 1) * days)


def occurrences(rule: Optional[dict], start: date, low: date, high: date) -> List[date]:
    """Days from `low` to `high`, both included. A month without the start's day is skipped."""
    if rule is None:
        return [start] if low <= start <= high else []
    if rule.get("until"):
        high = min(high, date.fromisoformat(rule["until"]))
    if high < start or high < low:
        return []
    # A count has to be counted from the beginning
    begin = start if rule.get("count") else _near(rule, start, low)
    found = rrule(FREQS[rule["freq"]], dtstart=_midnight(begin), interval=rule["interval"], count=rule.get("count"),
                  byweekday=rule["weekdays"] if rule["freq"] == "weekly" else None,
                  bymonthday=start.day if rule["freq"] == "monthly" else None)
    return [d.date() for d in found.between(_midnight(max(low, start)), _midnight(high), inc=True)]


def last_day(rule: Optional[dict], start: date) -> Optional[date]:
    """No occurrence is later than this; None if it never ends."""
    if rule is None:
        return start
    if rule.get("until"):
        return date.fromisoformat(rule["until"])
    if rule.get("count"):
        return occurrences(rule, start, start, date.max)[-1]
    return None


def count_before(rule: dict, start: date, day: date) -> int:
    return len(occurrences(rule, start, start, day - timedelta(days=1)))


def _midnight(day: date):
    return datetime(day.year, day.month, day.day)
