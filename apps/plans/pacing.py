"""Exam plan pacing: spread the remaining material evenly over the days left before the revision buffer."""
import math
from datetime import date, timedelta

REVISION_DAYS = 2  # the last two days before the exam are for review only
MAX_CHUNKS_PER_SESSION = 12  # shortcut: one flashcard set per day caps the share; split into several sets if plans fall behind often


def last_study_day(exam_date: str) -> str:
    return (date.fromisoformat(exam_date) - timedelta(days=REVISION_DAYS)).isoformat()


def cap_day(exam_date: str) -> str:
    """Cards from this plan must come up at least once before the exam: no later than the day before."""
    return (date.fromisoformat(exam_date) - timedelta(days=1)).isoformat()


def days_left(exam_date: str, today: str) -> int:
    """Study days from today through the last study day, inclusive; 0 once the revision buffer starts."""
    return max(0, (date.fromisoformat(last_study_day(exam_date)) - date.fromisoformat(today)).days + 1)


def todays_share(total: int, covered: int, exam_date: str, today: str) -> int:
    """Chunks to cover today. Missed days need no special case: the remainder is spread over the days left."""
    remaining = max(0, total - covered)
    if remaining == 0:
        return 0
    left = days_left(exam_date, today)
    if left == 0:
        return min(remaining, MAX_CHUNKS_PER_SESSION)  # in the buffer and still behind: catch up as fast as allowed
    return min(math.ceil(remaining / left), MAX_CHUNKS_PER_SESSION)


def needed_per_day(total: int, covered: int, exam_date: str, today: str) -> int:
    """The share without the session cap; above the cap means the plan is behind."""
    remaining = max(0, total - covered)
    left = days_left(exam_date, today)
    return remaining if left == 0 else math.ceil(remaining / left)
