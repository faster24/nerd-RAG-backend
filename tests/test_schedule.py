import pytest

from apps.flashcards.schedule import INTERVALS, next_review


def test_know_climbs_the_intervals_and_stays_at_the_last():
    step, days = 0, []
    for _ in range(7):
        step, due = next_review(step, "know", "2026-01-01")
        days.append(due)
    assert days[:5] == ["2026-01-02", "2026-01-04", "2026-01-08", "2026-01-17", "2026-02-05"]
    assert days[5] == days[6] == "2026-02-05"  # 35 days repeats
    assert step == len(INTERVALS) - 1


def test_again_resets_to_tomorrow():
    assert next_review(4, "again", "2026-12-31") == (0, "2027-01-01")


@pytest.mark.parametrize("cap,expected", [
    ("2026-01-05", "2026-01-05"),  # 7-day interval capped to the day before the exam
    ("2026-02-01", "2026-01-08"),  # cap later than the interval: unchanged
    ("2025-12-01", "2026-01-08"),  # cap already passed: ignored
])
def test_cap_day(cap, expected):
    assert next_review(2, "know", "2026-01-01", cap)[1] == expected


def test_bad_step_values_are_clamped():
    assert next_review(-3, "know", "2026-01-01") == (1, "2026-01-02")
    assert next_review(99, "know", "2026-01-01") == (4, "2026-02-05")
