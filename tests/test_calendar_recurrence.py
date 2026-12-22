from datetime import date, timedelta

import pytest

from apps.calendar.recurrence import count_before, first_day, from_rrule, last_day, occurrences, to_rrule

D = date.fromisoformat


def rule(freq, interval=1, weekdays=(), until=None, count=None):
    return {"freq": freq, "interval": interval, "weekdays": list(weekdays), "until": until, "count": count}


def days(r, start, low, high):
    return [d.isoformat() for d in occurrences(r, D(start), D(low), D(high))]


@pytest.mark.parametrize("r,start,low,high,expected", [
    (None, "2026-12-23", "2026-12-01", "2026-12-31", ["2026-12-23"]),
    (None, "2026-12-23", "2026-12-24", "2026-12-31", []),
    (rule("daily", 3), "2026-12-01", "2026-12-05", "2026-12-11", ["2026-12-07", "2026-12-10"]),
    (rule("weekly", 1, [0, 2]), "2026-12-21", "2026-12-01", "2026-12-31", ["2026-12-21", "2026-12-23", "2026-12-28", "2026-12-30"]),
    # every second week keeps whole weeks together, Monday first
    (rule("weekly", 2, [0, 2]), "2026-12-02", "2026-12-01", "2026-12-31", ["2026-12-02", "2026-12-14", "2026-12-16", "2026-12-28", "2026-12-30"]),
    (rule("monthly"), "2027-01-31", "2027-01-01", "2027-06-30", ["2027-01-31", "2027-03-31", "2027-05-31"]),
    (rule("monthly"), "2028-02-29", "2028-02-01", "2029-03-31", [f"2028-{m:02}-29" for m in range(2, 13)] + ["2029-01-29", "2029-03-29"]),
    (rule("daily", until="2026-12-03"), "2026-12-01", "2026-11-01", "2026-12-31", ["2026-12-01", "2026-12-02", "2026-12-03"]),
    (rule("weekly", 1, [0, 2], count=3), "2026-12-21", "2026-12-24", "2027-02-01", ["2026-12-28"]),
])
def test_occurrences(r, start, low, high, expected):
    assert days(r, start, low, high) == expected


@pytest.mark.parametrize("r", [rule("daily", 4), rule("weekly", 1, [1, 4]), rule("weekly", 3, [0, 2, 6]), rule("monthly", 1), rule("monthly", 5)])
@pytest.mark.parametrize("start", ["2016-01-31", "2016-02-29", "2016-08-10"])
def test_jumping_ahead_in_an_old_series_changes_nothing(r, start):
    start = first_day(r, D(start))
    everything = set(occurrences(r, start, start, D("2027-06-30")))
    low = D("2026-01-01")
    while low < D("2027-03-01"):
        high = low + timedelta(days=62)
        assert set(occurrences(r, start, low, high)) == {d for d in everything if low <= d <= high}
        low += timedelta(days=13)


def test_first_last_and_count():
    assert first_day(rule("weekly", 1, [0, 2]), D("2026-12-22")) == D("2026-12-23")
    assert first_day(rule("daily"), D("2026-12-22")) == D("2026-12-22")
    assert last_day(rule("daily"), D("2026-12-22")) is None
    assert last_day(rule("weekly", 1, [0, 2], count=3), D("2026-12-21")) == D("2026-12-28")
    assert last_day(None, D("2026-12-21")) == D("2026-12-21")
    assert count_before(rule("weekly", 1, [0, 2], count=9), D("2026-12-21"), D("2026-12-30")) == 3
    assert count_before(rule("daily"), D("2026-12-21"), D("2026-12-21")) == 0


@pytest.mark.parametrize("r", [rule("daily", 2), rule("weekly", 1, [0, 6], until="2027-06-01"), rule("monthly", 3, count=5)])
def test_the_stored_text_is_standard_and_comes_back_the_same(r):
    assert from_rrule(to_rrule(r)) == r


def test_the_stored_text():
    assert to_rrule(rule("weekly", 2, [0, 2], until="2027-06-01")) == "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE;UNTIL=20270601"
