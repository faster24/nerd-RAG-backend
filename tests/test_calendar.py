from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from apps.calendar import service
from apps.usage import service as usage
from apps.workspaces import service as workspaces
from manage import app

client = TestClient(app)
C = "/api/v1/calendar"
MON_WED = {"freq": "weekly", "weekdays": [0, 2]}


@pytest.fixture
def cal(test_db, as_user):
    service.ensure_indexes()
    workspaces.ensure_indexes()
    test_db["users"].insert_one({"uid": "user_a", "email": "a@x.com", "role": "student", "timezone": "Asia/Yangon"})
    as_user("user_a")
    ids = {c["name"]: c["id"] for c in client.get(f"{C}/calendars").json()["calendars"]}
    return {"db": test_db, "ids": ids, "as_user": as_user}


def body(cal, **changes):
    return {"calendar_id": cal["ids"]["Classes"], "title": "Biology", "start": "2026-12-21T09:00", "end": "2026-12-21T10:00",
            "timezone": "Asia/Yangon", **changes}


def add(cal, **changes):
    r = client.post(f"{C}/events", json=body(cal, **changes))
    assert r.status_code == 201, r.text
    return r.json()


def listed(low="2026-12-14", high="2027-01-31"):
    r = client.get(f"{C}/events", params={"from": low, "to": high})
    assert r.status_code == 200, r.text
    return r.json()["events"]


def on(day):
    return next(e for e in listed() if e["day"] == day)


def change(event, scope="all", **changes):
    keep = ("calendar_id", "title", "location", "notes", "page_id", "all_day", "start", "end", "timezone", "repeat", "reminders", "version", "day")
    return client.put(f"{C}/events/{event['id']}", json={**{k: event[k] for k in keep}, "scope": scope, **changes})


def remove(event, scope="all"):
    return client.delete(f"{C}/events/{event['id']}", params={"version": event["version"], "day": event["day"], "scope": scope})


def days(events=None):
    return [e["day"][5:] for e in (events if events is not None else listed())]


# --- Calendars -------------------------------------------------------------------

def test_three_calendars_to_start_with_and_only_once(cal):
    assert list(cal["ids"]) == ["Classes", "Personal", "Study"]
    assert len(client.get(f"{C}/calendars").json()["calendars"]) == 3


def test_calendar_rules(cal):
    assert client.post(f"{C}/calendars", json={"name": " ", "color": "blue"}).status_code == 400
    assert client.post(f"{C}/calendars", json={"name": "x", "color": "url(x)"}).status_code == 400
    made = [client.post(f"{C}/calendars", json={"name": f"n{i}", "color": "rose"}).status_code for i in range(8)]
    assert made == [201] * 7 + [409]
    r = client.patch(f"{C}/calendars/{cal['ids']['Study']}", json={"name": "Revision", "color": "teal"})
    assert r.json() == {"id": cal["ids"]["Study"], "name": "Revision", "color": "teal"}


def test_deleting_a_calendar_says_what_happens_to_its_events(cal):
    classes, personal, study = cal["ids"].values()
    add(cal)
    assert client.delete(f"{C}/calendars/{classes}").status_code == 409
    assert client.delete(f"{C}/calendars/{classes}", params={"move_to": classes}).status_code == 400
    assert client.delete(f"{C}/calendars/{classes}", params={"move_to": personal}).status_code == 200
    assert listed()[0]["calendar_id"] == personal
    assert client.delete(f"{C}/calendars/{personal}", params={"delete_events": True}).status_code == 200
    assert listed() == []
    assert client.delete(f"{C}/calendars/{study}").status_code == 409


# --- One event -------------------------------------------------------------------

def test_an_event_is_kept_as_typed_and_shown_as_a_moment(cal):
    e = add(cal, location=" Room 4 ", notes="<b>hi</b>", reminders=[10, 10, 0])
    assert (e["start"], e["starts_at"], e["location"], e["notes"], e["reminders"]) == (
        "2026-12-21T09:00", "2026-12-21T02:30:00+00:00", "Room 4", "<b>hi</b>", [0, 10])
    assert listed() == [e]
    r = change(e, title="Chemistry", start="2026-12-22T09:00", end="2026-12-22T09:30")
    assert r.status_code == 200 and listed()[0]["title"] == "Chemistry" and days() == ["12-22"]
    assert change(e, title="Old copy").status_code == 409
    assert remove(e).status_code == 409
    assert remove(on("2026-12-22")).status_code == 200 and listed() == []


@pytest.mark.parametrize("bad,code", [
    ({"title": "  "}, 400), ({"end": "2026-12-21T08:00"}, 400), ({"end": "2027-03-01T10:00"}, 400), ({"timezone": "Mars/Base"}, 422),
    ({"start": "2026-02-31T09:00"}, 422), ({"start": "1999-12-21T09:00"}, 422), ({"reminders": [7]}, 422), ({"calendar_id": "cal_x"}, 404),
    ({"page_id": "page_x"}, 404), ({"all_day": True}, 422), ({"all_day": True, "start": "2026-12-21", "end": "2026-12-21"}, 400),
    ({"repeat": {"freq": "weekly"}}, 422), ({"repeat": {"freq": "daily", "until": "2026-12-01"}}, 400),
    ({"repeat": {"freq": "daily", "until": "2027-02-31"}}, 422), ({"repeat": {"freq": "daily", "until": "2027-02-01", "count": 3}}, 422),
])
def test_what_an_event_may_not_be(cal, bad, code):
    assert client.post(f"{C}/events", json=body(cal, **bad)).status_code == code


def test_windows(cal):
    add(cal, start="2026-12-13T22:00", end="2026-12-16T02:00")
    assert len(listed("2026-12-15", "2026-12-20")) == 1  # it began before the window
    assert listed("2026-12-19", "2026-12-20") == []
    for low, high in (("2026-01-01", "2026-12-31"), ("2026-12-02", "2026-12-01"), ("x", "y"), ("2026-02-31", "2026-03-01")):
        assert client.get(f"{C}/events", params={"from": low, "to": high}).status_code == 400


def test_there_is_a_limit(cal, monkeypatch):
    monkeypatch.setattr(service, "MAX_EVENTS", 1)
    add(cal)
    assert client.post(f"{C}/events", json=body(cal)).status_code == 409


# --- Repeats ---------------------------------------------------------------------

def test_a_class_stays_at_its_hour_when_the_clocks_change(cal):
    add(cal, timezone="Europe/London", start="2027-03-22T09:00", end="2027-03-22T10:00", repeat={"freq": "weekly", "weekdays": [0]})
    got = listed("2027-03-22", "2027-03-30")
    assert [(e["start"][11:], e["starts_at"][11:16]) for e in got] == [("09:00", "09:00"), ("09:00", "08:00")]
    add(cal, title="Night", timezone="Europe/London", start="2027-10-30T23:00", end="2027-10-31T03:00")
    night = next(e for e in listed("2027-10-30", "2027-10-31") if e["title"] == "Night")
    assert (night["starts_at"], night["ends_at"]) == ("2027-10-30T22:00:00+00:00", "2027-10-31T03:00:00+00:00")


def test_a_repeat_starts_on_its_first_chosen_day(cal):
    e = add(cal, start="2026-12-22T09:00", end="2026-12-22T10:00", repeat=MON_WED)
    assert e["day"] == "2026-12-23" and days()[:3] == ["12-23", "12-28", "12-30"]


def test_change_one(cal):
    add(cal, repeat={**MON_WED, "count": 4})
    r = change(on("2026-12-23"), "this", start="2026-12-24T15:00", end="2026-12-24T16:00", title="Moved")
    assert r.status_code == 200
    assert [(e["day"][5:], e["title"]) for e in listed()] == [("12-21", "Biology"), ("12-24", "Moved"), ("12-28", "Biology"), ("12-30", "Biology")]
    # a new time for the whole series brings nothing back
    assert change(on("2026-12-28"), "all", start="2026-12-28T11:00", end="2026-12-28T12:00").status_code == 200
    assert [e["start"][5:] for e in listed()] == ["12-21T11:00", "12-24T15:00", "12-28T11:00", "12-30T11:00"]
    # deleting all takes the changed one too
    assert remove(on("2026-12-21"), "all").status_code == 200 and listed() == []


def test_change_this_and_following(cal):
    add(cal, repeat={**MON_WED, "count": 6})  # 21 23 28 30 04 06
    change(on("2026-12-30"), "this", title="Trip")
    remove(on("2027-01-04"), "this")
    assert change(on("2026-12-28"), "following", start="2026-12-28T14:00", end="2026-12-28T15:00").status_code == 200
    assert [(e["start"][5:], e["title"]) for e in listed()] == [
        ("12-21T09:00", "Biology"), ("12-23T09:00", "Biology"), ("12-28T14:00", "Biology"), ("12-30T09:00", "Trip"), ("01-06T14:00", "Biology")]
    # split again, then delete the end: the changed one belongs to the newest part
    assert change(on("2026-12-23"), "following", title="B").status_code == 200
    assert [e["title"] for e in listed()] == ["Biology", "B", "Biology", "Trip", "Biology"]
    assert remove(on("2026-12-28"), "following").status_code == 200
    assert days() == ["12-21", "12-23"]


def test_following_from_the_first_one_means_all(cal):
    add(cal, repeat={**MON_WED, "count": 3})
    change(on("2026-12-21"), "following", title="New")
    assert {e["title"] for e in listed()} == {"New"} and cal["db"]["calendar_events"].count_documents({}) == 1
    assert remove(on("2026-12-21"), "following").status_code == 200 and listed() == []


def test_moving_a_series_to_another_day(cal):
    add(cal, repeat={"freq": "weekly", "weekdays": [0], "until": "2027-01-15"})
    remove(on("2026-12-28"), "this")
    assert change(on("2027-01-04"), "all", start="2027-01-05T09:00", end="2027-01-05T10:00").status_code == 200
    assert days() == ["12-22", "01-05", "01-12"]
    assert on("2027-01-05")["repeat"]["weekdays"] == [1]


def test_only_one_can_be_moved_when_it_repeats_on_several_days(cal):
    add(cal, repeat=MON_WED)
    moved = {"start": "2026-12-24T09:00", "end": "2026-12-24T10:00"}
    assert change(on("2026-12-23"), "all", **moved).status_code == 400
    assert change(on("2026-12-23"), "following", **moved).status_code == 400
    assert cal["db"]["calendar_events"].count_documents({}) == 1
    assert change(on("2026-12-23"), "this", **moved).status_code == 200
    # choosing new days in the form is fine
    assert change(on("2026-12-28"), "all", repeat={"freq": "weekly", "weekdays": [1, 3]}).status_code == 200
    assert days()[:4] == ["12-22", "12-24", "12-24", "12-29"]


def test_starting_and_stopping_a_repeat(cal):
    e = add(cal)
    assert change(e, repeat={"freq": "daily", "count": 3}).status_code == 200 and days() == ["12-21", "12-22", "12-23"]
    change(on("2026-12-23"), "this", title="Alone")
    assert change(on("2026-12-22"), "all", repeat=None).status_code == 200
    assert days() == ["12-22", "12-23"]
    assert remove(on("2026-12-22")).status_code == 200 and days() == ["12-23"]


def test_a_day_that_is_not_in_the_series(cal):
    e = add(cal, repeat=MON_WED)
    assert change({**e, "day": "2026-12-22"}, "this").status_code == 404
    assert remove({**e, "day": "2026-12-22"}, "this").status_code == 404
    assert client.delete(f"{C}/events/{e['id']}", params={"version": 1, "day": "nope", "scope": "this"}).status_code == 400


def test_a_change_that_loses_the_race_leaves_no_copy(cal, monkeypatch):
    add(cal, repeat=MON_WED)
    event = on("2026-12-23")
    check = service._check

    def overtaken(*args):
        cal["db"]["calendar_events"].update_one({"id": event["id"]}, {"$inc": {"version": 1}})
        return check(*args)
    monkeypatch.setattr(service, "_check", overtaken)
    assert change(event, "this", title="x").status_code == 409
    assert cal["db"]["calendar_events"].count_documents({}) == 1


# --- Whose it is -----------------------------------------------------------------

def test_someone_elses_calendar_does_not_exist(cal):
    e = add(cal)
    page = cal["db"]["notebook_pages"].insert_one({"id": "page_a", "user_id": "user_a", "workspace_id": "w", "title": "T", "deleted_at": None})
    assert page
    cal["as_user"]("user_b")
    mine = client.get(f"{C}/calendars").json()["calendars"][0]["id"]
    assert mine not in cal["ids"].values() and listed() == []
    assert change(e, calendar_id=mine).status_code == 404
    assert remove(e).status_code == 404
    assert client.post(f"{C}/events", json=body(cal)).status_code == 404
    assert client.post(f"{C}/events", json=body(cal, calendar_id=mine, page_id="page_a")).status_code == 404
    calendar = cal["ids"]["Classes"]
    assert client.patch(f"{C}/calendars/{calendar}", json={"name": "x", "color": "blue"}).status_code == 404
    assert client.delete(f"{C}/calendars/{calendar}", params={"delete_events": True}).status_code == 404
    assert client.delete(f"{C}/calendars/{mine}", params={"move_to": calendar}).status_code == 404


def test_a_linked_page_and_what_deleting_things_does(cal):
    ws = workspaces.create("user_a", "Science")["id"]
    page = client.post("/api/v1/notebook/pages", json={"title": "Enzymes"}, headers={"X-Workspace-Id": ws}).json()["id"]
    e = add(cal, page_id=page)
    assert on("2026-12-21")["page"] == {"id": page, "title": "Enzymes", "workspace_id": ws, "workspace_name": "Science"}
    client.delete(f"/api/v1/notebook/pages/{page}")
    gone = on("2026-12-21")
    assert (gone["page"], gone["page_id"]) == (None, page)
    assert change(e, title="Still saves").status_code == 200
    workspaces.update("user_a", ws, archived=True)
    workspaces.delete("user_a", ws)
    assert len(listed()) == 1


# --- Layers ----------------------------------------------------------------------

def test_layers_show_this_workspace_only(cal):
    db, today = cal["db"], usage.local_day("Asia/Yangon")
    ws, other = workspaces.create("user_a", "One")["id"], workspaces.create("user_a", "Two")["id"]
    day = lambda n: (datetime.fromisoformat(today) + timedelta(days=n)).date().isoformat()  # noqa: E731
    for w, tag in ((ws, "a"), (other, "b")):
        own = {"user_id": "user_a", "workspace_id": w}
        db["exam_plans"].insert_one({"id": f"p{tag}", **own, "name": f"Exam {tag}", "exam_date": day(5)})
        db["flashcards"].insert_many([{"card_id": f"{tag}{i}", **own, "due_day": d} for i, d in enumerate([day(-9), None, today, day(3)])])
        db["quizzes"].insert_one({"id": f"q{tag}", **own, "title": f"Quiz {tag}"})
        # 18:00 UTC is already the next day in Yangon
        db["quiz_attempts"].insert_one({"user_id": "user_a", "quiz_id": f"q{tag}", "percentage": 80.0,
                                        "created_at": datetime.fromisoformat(day(-2)).replace(hour=18, tzinfo=timezone.utc)})
        db["xp_events"].insert_one({"user_id": "user_a", "type": "review", "ref": tag, "day": day(-1), "meta": {"card_id": f"{tag}0"}})
    r = client.get(f"{C}/layers", params={"from": day(-10), "to": day(10)}, headers={"X-Workspace-Id": ws})
    assert r.json() == {
        "homework": [], "tasks": [], "exams": [{"day": day(5), "name": "Exam a"}], "due": [{"day": today, "count": 3}, {"day": day(3), "count": 1}],
        "quizzes": [{"day": day(-1), "quiz_id": "qa", "title": "Quiz a", "percentage": 80.0}], "reviewed": [{"day": day(-1), "count": 1}]}
    r = client.get(f"{C}/layers", params={"from": day(1), "to": day(2)}, headers={"X-Workspace-Id": ws})
    assert r.json() == {"homework": [], "tasks": [], "exams": [], "due": [], "quizzes": [], "reviewed": []}


# --- Reminders -------------------------------------------------------------------

def test_reminders(cal):
    add(cal, reminders=[0, 1440], repeat={"freq": "daily", "count": 3})  # 02:30 UTC
    add(cal, title="Trip", all_day=True, start="2026-12-23", end="2026-12-25", reminders=[1440, 5])
    add(cal, title="Silent")
    cal["db"]["calendar_events"].update_many({}, {"$set": {"updated_at": datetime(2026, 12, 1)}})

    def due(low, high):
        r = client.get(f"{C}/reminders", params={"from": low, "to": high})
        assert r.status_code == 200, r.text
        return [(x["at"][8:16], x["title"], x["day"][8:]) for x in r.json()["reminders"]]
    # 9:00 in Yangon is 02:30 UTC
    assert due("2026-12-20T02:29:00Z", "2026-12-20T02:30:00Z") == [("20T02:30", "Biology", "21")]
    assert due("2026-12-20T02:30:00Z", "2026-12-21T02:29:00Z") == []
    assert sorted(due("2026-12-22T02:00:00Z", "2026-12-22T03:00:00Z")) == [("22T02:30", "Biology", "22"), ("22T02:30", "Biology", "23"), ("22T02:30", "Trip", "23")]
    cal["db"]["calendar_events"].update_many({}, {"$set": {"updated_at": datetime(2026, 12, 22, 2, 31)}})
    assert due("2026-12-22T02:00:00Z", "2026-12-22T03:00:00Z") == []  # saved after the reminder's time
    assert client.get(f"{C}/reminders", params={"from": "2026-12-01T00:00:00Z", "to": "2026-12-20T00:00:00Z"}).status_code == 400
