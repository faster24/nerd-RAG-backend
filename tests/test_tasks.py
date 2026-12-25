from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from apps.classroom import service as classroom
from apps.tasks import service
from manage import app

client = TestClient(app)
T = "/api/v1/tasks"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
ZONE = "Asia/Bangkok"  # UTC+7, no summer time


@pytest.fixture
def board(test_db, as_user):
    service.ensure_indexes()
    classroom.ensure_indexes()
    as_user("user_a")
    return {"db": test_db, "as_user": as_user}


def add(**fields):
    r = client.post(T, json={"title": "Essay", **fields})
    assert r.status_code == 201, r.text
    return r.json()


def change(task, status=200, **fields):
    r = client.patch(f"{T}/{task['id']}", json=fields)
    assert r.status_code == status, r.text
    return r.json()


def stored(board, task):
    return board["db"]["tasks"].find_one({"id": task["id"]})


def homework(board, id, user="user_a", **fields):
    board["db"]["classroom_items"].insert_one({
        "id": id, "google_id": id, "user_id": user, "course_id": "1", "course": "Physics", "kind": "homework", "title": id, "text": "", "link": None,
        "files": [], "due_at": NOW + timedelta(days=2), "posted_at": NOW, "done": False, "late": False, "first_seen": NOW - timedelta(days=9), **fields})


def shown():
    return {h["id"]: h for h in client.get(T).json()["homework"]}


def reminders():
    r = client.get("/api/v1/calendar/reminders", params={"from": NOW.isoformat(), "to": (NOW + timedelta(days=3)).isoformat()})
    assert r.status_code == 200, r.text
    return r.json()["reminders"]


def test_add_edit_and_delete(board):
    task = add(title="  Essay  ")
    assert {k: v for k, v in task.items() if k not in ("id", "created_at")} == {
        "title": "Essay", "notes": "", "checklist": [], "due_day": None, "due_time": None, "due_at": None, "remind_minutes": 1440, "column": "todo"}
    steps = [{"text": "Read", "done": True}, {"text": "Write", "done": False}]
    assert change(task, checklist=steps, notes="Two pages")["checklist"] == steps
    assert client.get(T).json()["tasks"][0]["title"] == "Essay"  # untouched by the change
    assert client.delete(f"{T}/{task['id']}").status_code == 200
    assert client.delete(f"{T}/{task['id']}").status_code == 404
    change(task, 404, title="x")


def test_due_dates_follow_the_students_day(board):
    task = add(due_day="2027-01-04", timezone=ZONE)
    assert task["due_at"] == "2027-01-04T16:59:00+00:00"
    assert change(task, due_time="09:00", timezone=ZONE)["due_at"] == "2027-01-04T02:00:00+00:00"
    assert change(task, title="Renamed")["due_at"] == "2027-01-04T02:00:00+00:00"
    cleared = change(task, due_day=None)
    assert (cleared["due_at"], cleared["due_time"]) == (None, None)


@pytest.mark.parametrize("fields", [
    {"title": " "}, {"title": None}, {"title": "x" * 201}, {"notes": "x" * 4001}, {"notes": None}, {"checklist": [{"text": "a"}] * 31}, {"checklist": [{"text": ""}]},
    {"due_day": "2026-02-31", "timezone": ZONE}, {"due_day": "2027-01-04"}, {"due_day": "2027-01-04", "timezone": "Mars"},
    {"due_time": "25:00", "timezone": ZONE}, {"remind_minutes": 7}, {"column": "later"},
])
def test_bad_values_are_refused(board, fields):
    change(add(), 422, **fields)


def test_only_finished_tasks_expire(board):
    index = board["db"]["tasks"].index_information()["done_at_1"]
    assert index["expireAfterSeconds"] == 14 * 24 * 3600
    task = add()
    assert "done_at" not in stored(board, task)
    change(task, column="done")
    first = stored(board, task)["done_at"]
    change(task, column="done", title="Still done")
    assert stored(board, task)["done_at"] == first  # editing doesn't start the 14 days again
    change(task, column="doing")
    assert "done_at" not in stored(board, task)


def test_there_is_a_limit(board, monkeypatch):
    monkeypatch.setattr(service, "MAX_TASKS", 1)
    add()
    assert client.post(T, json={"title": "Too many"}).status_code == 409


def test_only_current_homework_is_on_the_board(board):
    homework(board, "next")
    homework(board, "just missed", due_at=NOW - timedelta(days=13))
    homework(board, "long gone", due_at=NOW - timedelta(days=15))
    homework(board, "undated", due_at=None)
    homework(board, "undated and old", due_at=None, posted_at=NOW - timedelta(days=31))
    assert set(shown()) == {"next", "just missed", "undated"}


def test_moving_homework(board):
    homework(board, "paper")
    homework(board, "sent", done=True)
    moved = client.patch(f"{T}/homework/paper", json={"column": "done"}).json()
    assert (moved["column"], moved["status"]) == ("done", "todo")  # done here, not handed in on Classroom
    assert shown()["sent"]["column"] == "done"
    assert client.patch(f"{T}/homework/sent", json={"column": "todo"}).status_code == 409
    assert client.patch(f"{T}/homework/none", json={"column": "todo"}).status_code == 404


def test_a_sync_keeps_the_column(board):
    connection = {"user_id": "user_a", "provider": "classroom", "permissions": {"announcements": True}}
    board["db"]["integrations"].insert_one(connection)
    homework(board, "lab")
    client.patch(f"{T}/homework/lab", json={"column": "doing"})
    fresh = {"google_id": "lab", "kind": "homework", "title": "New title", "text": "", "link": None, "files": [], "due_at": NOW + timedelta(days=5),
             "posted_at": NOW, "done": False, "late": False}
    classroom._save(connection, {"id": "1", "name": "Physics"}, "homework", [fresh])
    assert (shown()["lab"]["title"], shown()["lab"]["column"]) == ("New title", "doing")
    classroom._save(connection, {"id": "1", "name": "Physics"}, "homework", [{**fresh, "done": True}])
    assert shown()["lab"]["column"] == "done"


def test_reminders_skip_done_and_passed_times(board):
    due = (NOW + timedelta(hours=50)).astimezone(timezone(timedelta(hours=7)))
    when = {"due_day": due.date().isoformat(), "timezone": ZONE}
    timed = add(title="Timed", due_time=due.strftime("%H:%M"), **when)
    add(title="All day", **when)
    add(title="Off", remind_minutes=0, **when)
    add(title="Undated")
    add(title="Too late", due_day=(NOW + timedelta(hours=8)).astimezone(due.tzinfo).date().isoformat(), timezone=ZONE)
    found = {r["title"]: r for r in reminders()}
    assert set(found) == {"Due: Timed", "Due: All day"}
    assert datetime.fromisoformat(found["Due: Timed"]["at"]) == due.replace(second=0) - timedelta(days=1)
    nine = due.replace(hour=9, minute=0, second=0) - timedelta(days=1)
    assert datetime.fromisoformat(found["Due: All day"]["at"]) == nine and found["Due: All day"]["all_day"] is True
    change(timed, column="done")
    assert [r["title"] for r in reminders()] == ["Due: All day"]
    # An hour before means nothing without a time
    assert change(timed, due_time=None, remind_minutes=60)["remind_minutes"] == 1440


def test_homework_moved_to_done_stops_reminding(board):
    board["db"]["integrations"].insert_one({"user_id": "user_a", "provider": "classroom", "permissions": {"remind_minutes": 1440}})
    homework(board, "paper")
    assert [r["title"] for r in reminders()] == ["Due: paper"]
    client.patch(f"{T}/homework/paper", json={"column": "done"})
    assert reminders() == []


def test_tasks_are_in_the_calendar(board):
    task = add(due_day="2027-01-04", timezone=ZONE)
    get = lambda low, high: client.get("/api/v1/calendar/layers", params={"from": low, "to": high}).json()["tasks"]
    assert get("2027-01-04", "2027-01-04") == [{"id": task["id"], "title": "Essay", "day": "2027-01-04", "column": "todo"}]
    assert get("2027-01-05", "2027-01-09") == []


def test_students_see_only_their_own(board):
    task = add(due_day="2027-01-04", timezone=ZONE)
    homework(board, "mine")
    board["as_user"]("user_b")
    assert client.get(T).json() == {"tasks": [], "homework": []}
    change(task, 404, title="Theirs")
    assert client.delete(f"{T}/{task['id']}").status_code == 404
    assert client.patch(f"{T}/homework/mine", json={"column": "done"}).status_code == 404
    board["as_user"]("user_a")
    assert client.get(T).json()["tasks"][0]["title"] == "Essay"
