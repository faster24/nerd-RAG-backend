"""What the calendar shows besides events: exams, homework, tasks, due reviews and past study. Read from what's there; nothing is stored."""
from datetime import datetime, timedelta, timezone

from apps.calendar.service import window
from apps.classroom import service as classroom
from apps.tasks import service as tasks
from apps.usage import service as usage
from core.mongo import get_database


def between(user_id: str, workspace_id: str, low: str, high: str) -> dict:
    first, last = window(low, high)
    db, mine = get_database(), {"user_id": user_id, "workspace_id": workspace_id}
    zone = usage.user_timezone(user_id)
    today = usage.local_day(zone)

    exams = [{"day": p["exam_date"], "name": p["name"]}
             for p in db["exam_plans"].find({**mine, "exam_date": {"$gte": low, "$lte": high}}).sort("exam_date", 1)]

    # Overdue cards, and cards from before scheduling, are waiting today
    due = {}
    for row in db["flashcards"].aggregate([{"$match": mine}, {"$group": {"_id": "$due_day", "n": {"$sum": 1}}}]):
        day = max(row["_id"] or today, today)
        due[day] = due.get(day, 0) + row["n"]

    quizzes = {q["id"]: q["title"] for q in db["quizzes"].find(mine, {"id": 1, "title": 1})}
    start = datetime(first.year, first.month, first.day, tzinfo=timezone.utc)
    taken = []
    # A day either side, because the student's day isn't the UTC one
    for a in db["quiz_attempts"].find({"user_id": user_id, "quiz_id": {"$in": list(quizzes)}, "created_at": {
            "$gte": start - timedelta(days=1), "$lt": start + timedelta(days=(last - first).days + 2)}}).sort("created_at", 1):
        day = usage.local_day(zone, a["created_at"].replace(tzinfo=timezone.utc))
        if low <= day <= high:
            taken.append({"day": day, "quiz_id": a["quiz_id"], "title": quizzes[a["quiz_id"]], "percentage": a["percentage"]})

    events = list(db["xp_events"].find({"user_id": user_id, "type": "review", "day": {"$gte": low, "$lte": high}}, {"day": 1, "meta.card_id": 1}))
    here = {c["card_id"] for c in db["flashcards"].find({**mine, "card_id": {"$in": [e["meta"]["card_id"] for e in events]}}, {"card_id": 1})}
    reviewed = {}
    for e in events:
        if e["meta"]["card_id"] in here:
            reviewed[e["day"]] = reviewed.get(e["day"], 0) + 1

    return {
        "exams": exams,
        "homework": classroom.due_between(user_id, first, last),
        "tasks": tasks.due_between(user_id, low, high),
        "due": [{"day": d, "count": n} for d, n in sorted(due.items()) if low <= d <= high],
        "quizzes": taken,
        "reviewed": [{"day": d, "count": n} for d, n in sorted(reviewed.items())],
    }
