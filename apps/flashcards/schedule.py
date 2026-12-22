"""Spaced repetition with two grades. Know moves a card up one step; Again sends it back to tomorrow."""
from datetime import date, timedelta
from typing import Optional, Tuple

# Days until the next review after a "know" at each step; the last interval repeats
INTERVALS = (1, 3, 7, 16, 35)


def next_review(step: int, result: str, today: str, cap_day: Optional[str] = None) -> Tuple[int, str]:
    """Return (new step, due day) as YYYY-MM-DD. `cap_day` (e.g. the day before an exam) is the latest due day."""
    day = date.fromisoformat(today)
    if result == "again":
        new_step, due = 0, day + timedelta(days=1)
    else:
        step = max(0, min(step, len(INTERVALS) - 1))
        new_step, due = min(step + 1, len(INTERVALS) - 1), day + timedelta(days=INTERVALS[step])
    if cap_day and due > date.fromisoformat(cap_day) >= day:
        due = date.fromisoformat(cap_day)
    return new_step, due.isoformat()
