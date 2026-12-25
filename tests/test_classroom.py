import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from apps.classroom import service
from apps.classroom.client import Classroom, due_at, files
from apps.integrations import google
from apps.integrations.google import IntegrationError
from core.settings import settings
from manage import app

client = TestClient(app)
I, C = "/api/v1/integrations", "/api/v1/classroom"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
ALL = f"openid email {google.COURSES} {google.COURSEWORK_ALIAS} {google.ANNOUNCEMENTS}"


def _due(moment):
    return {"dueDate": {"year": moment.year, "month": moment.month, "day": moment.day},
            "dueTime": {k: v for k, v in (("hours", moment.hour), ("minutes", moment.minute)) if v}}


def _work(id, due=None, **extra):
    return {"id": id, "title": f"Work {id}", "alternateLink": f"https://classroom.google.com/{id}",
            "creationTime": NOW.isoformat(), **(_due(due) if due else {}), **extra}


def _post(id, age_days=0):
    at = (NOW - timedelta(days=age_days)).isoformat()
    return {"id": id, "text": f"Post {id}", "creationTime": at, "updateTime": at}


class Google:
    """What Classroom has: lists of pages per address. An exception in a list is raised."""

    def __init__(self):
        self.pages = {"/courses": [[{"id": "1", "name": "Physics"}]]}
        self.asked = []

    def course(self, id, work=(), subs=(), posts=()):
        self.pages[f"/courses/{id}/courseWork"] = [list(work)]
        self.pages[f"/courses/{id}/courseWork/-/studentSubmissions"] = [list(subs)]
        self.pages[f"/courses/{id}/announcements"] = [list(posts)]

    async def get(self, room, path, params):
        self.asked.append((path, params))
        pages, n = self.pages[path], int(params.get("pageToken", 0))
        if isinstance(pages[n], Exception):
            raise pages[n]
        return {params["fields"].split(",")[1].split("(")[0]: pages[n], **({"nextPageToken": str(n + 1)} if n + 1 < len(pages) else {})}


@pytest.fixture
def room(test_db, as_user, monkeypatch):
    service.ensure_indexes()
    for name in ("google_client_id", "google_client_secret", "google_redirect_uri"):
        monkeypatch.setattr(settings, name, f"test-{name}")
    monkeypatch.setattr(settings, "integrations_key", Fernet.generate_key().decode())
    as_user("user_a")
    fake = Google()
    fake.db, fake.as_user = test_db, as_user
    with patch.object(google, "exchange", AsyncMock()) as fake.exchange, \
            patch.object(google, "account_email", AsyncMock(return_value="a@uni.edu")), \
            patch.object(google, "address", AsyncMock(return_value="a@uni.edu")) as fake.gmail, \
            patch.object(google, "refresh", AsyncMock(return_value="ACCESS")) as fake.refresh, \
            patch.object(google, "revoke", AsyncMock(return_value=True)) as fake.revoke, \
            patch.object(Classroom, "_get", lambda self, path, params: fake.get(self, path, params)):
        yield fake


def _connect(room, scope=ALL, service_name="classroom"):
    room.exchange.return_value = {"access_token": "ACCESS", "refresh_token": "REFRESH", "scope": scope}
    url = client.post(f"{I}/{service_name}/connect", json={}).json()["url"]
    return client.post(f"{I}/callback", json={"state": parse_qs(urlparse(url).query)["state"][0], "code": "CODE"})


def _sync(force=True):
    return client.post(f"{C}/sync", json={"force": force})


def _homework():
    return {h["title"]: h for h in client.get(f"{C}/homework").json()["homework"]}


def test_connecting_accepts_googles_other_name_for_homework_and_hides_tokens(room):
    r = _connect(room)
    assert r.status_code == 200, r.text
    assert r.json() == {"provider": "classroom", "available": True, "status": "connected", "address": "a@uni.edu",
                        "settings": {"announcements": True, "remind_minutes": 1440}, "can_announce": True}
    gmail, classroom = client.get(I).json()["integrations"]
    assert (gmail["provider"], gmail["status"], classroom["status"]) == ("gmail", "disconnected", "connected")


def test_homework_permission_is_needed_but_announcements_are_not(room):
    assert _connect(room, f"openid email {google.COURSES}").status_code == 400
    assert _connect(room, f"openid email {google.COURSES} {google.COURSEWORK}").json()["settings"]["announcements"] is False
    room.course("1", [_work("w")], posts=[_post("p")])
    assert _sync().json() == {"synced": True, "failed": 0}
    assert client.get(f"{C}/announcements").json()["announcements"] == []
    assert client.patch(f"{I}/classroom", json={"announcements": True}).status_code == 409


@pytest.mark.parametrize("work,expected", [
    ({"dueDate": {"year": 2026, "month": 12, "day": 31}, "dueTime": {"hours": 4}}, "2026-12-31T04:00:00+00:00"),
    ({"dueDate": {"year": 2026, "month": 12, "day": 31}, "dueTime": {"minutes": 30}}, "2026-12-31T00:30:00+00:00"),
    ({"dueDate": {"year": 2026, "month": 12, "day": 31}, "dueTime": {}}, "2026-12-31T00:00:00+00:00"),
    ({"dueDate": {"year": 2026, "month": 12, "day": 31}}, "2026-12-31T23:59:00+00:00"),
    ({}, None),
])
def test_due_times(work, expected):
    found = due_at(work)
    assert (found.isoformat() if found else None) == expected


def test_only_safe_links_are_kept():
    assert files({"materials": [
        {"driveFile": {"driveFile": {"title": "Notes.pdf", "alternateLink": "https://drive.google.com/x"}}},
        {"link": {"url": "javascript:alert(1)", "title": "Bad"}}, {"form": {"formUrl": "https://forms.gle/x"}}]}) == [
        {"title": "Notes.pdf", "link": "https://drive.google.com/x"}, {"title": "Bad", "link": None},
        {"title": "https://forms.gle/x", "link": "https://forms.gle/x"}]


def test_status_pages_and_no_grades(room):
    _connect(room)
    past, soon = NOW - timedelta(days=2), NOW + timedelta(days=2)
    room.course("1", subs=[{"courseWorkId": "b", "state": "TURNED_IN", "late": True}, {"courseWorkId": "c", "state": "CREATED"}],
                posts=[_post("new"), _post("old", 40)])
    room.pages["/courses/1/courseWork"] = [[_work("a", past), _work("b", past)], [_work("c", soon), _work("d")]]
    assert _sync().json() == {"synced": True, "failed": 0}
    found = client.get(f"{C}/homework").json()["homework"]
    assert [(h["title"], h["status"], h["late"]) for h in found] == [
        ("Work a", "missing", False), ("Work b", "done", True), ("Work c", "todo", False), ("Work d", "todo", False)]
    assert found[0]["course"] == "Physics" and found[3]["due_at"] is None
    assert [a["text"] for a in client.get(f"{C}/announcements").json()["announcements"]] == ["Post new"]
    assert not any("rade" in str(params) for _, params in room.asked)


def test_removed_homework_and_left_classes_disappear(room):
    _connect(room)
    room.pages["/courses"] = [[{"id": "1", "name": "Physics"}, {"id": "2", "name": "Art"}]]
    room.course("1", [_work("a"), _work("b")])
    room.course("2", [_work("c")])
    _sync()
    assert set(_homework()) == {"Work a", "Work b", "Work c"}
    room.pages["/courses"] = [[{"id": "1", "name": "Physics"}]]
    room.course("1", [_work("b", title="Renamed")])
    _sync()
    assert set(_homework()) == {"Renamed"}


def test_one_failing_class_keeps_its_homework_and_the_rest_update(room):
    _connect(room)
    room.pages["/courses"] = [[{"id": "1", "name": "Physics"}, {"id": "2", "name": "Art"}]]
    room.course("1", [_work("a")])
    room.course("2", [_work("b")])
    _sync()
    # The second page fails, so the first one must not replace anything
    room.pages["/courses/1/courseWork"] = [[_work("x")], IntegrationError("no", 502)]
    room.course("2", [_work("c")])
    assert _sync().json() == {"synced": True, "failed": 1}
    assert set(_homework()) == {"Work a", "Work c"}
    room.pages["/courses/2/courseWork"] = [IntegrationError("no", 502)]
    assert _sync().status_code == 502
    assert set(_homework()) == {"Work a", "Work c"}


def test_syncs_wait_unless_asked(room):
    assert _sync(False).json() == {"synced": False, "failed": 0}  # not connected, and quiet about it
    assert _sync().status_code == 409
    _connect(room)
    room.course("1", [_work("a")])
    assert _sync(False).json()["synced"] is True
    assert _sync(False).json()["synced"] is False
    assert _sync(True).json()["synced"] is True
    room.db["integrations"].update_one({"provider": "classroom"}, {"$set": {"lock_until": NOW + timedelta(minutes=5)}})
    assert _sync(True).json()["synced"] is False


def test_ended_access_asks_to_reconnect_and_is_never_401(room):
    _connect(room)
    room.course("1", [_work("a")])
    _sync()
    room.refresh.side_effect = google.GrantRevoked()
    assert _sync().status_code == 409
    assert client.get(I).json()["integrations"][1]["status"] == "reconnect"
    assert _sync().status_code == 409 and set(_homework()) == {"Work a"}
    room.refresh.side_effect = None
    assert _connect(room).json()["status"] == "connected"
    assert _sync(False).json()["synced"] is True


def test_disconnecting_while_a_sync_runs_saves_nothing(room):
    _connect(room)
    room.course("1", [_work("a")])
    real = room.get

    async def get(*args):
        client.delete(f"{I}/classroom")
        return await real(*args)

    room.get = get
    _sync()
    assert room.db["classroom_items"].count_documents({}) == 0


def test_students_see_only_their_own(room):
    _connect(room)
    room.course("1", [_work("a", NOW + timedelta(hours=30))], posts=[_post("p")])
    _sync()
    room.as_user("user_b")
    assert client.get(f"{C}/homework").json()["homework"] == []
    assert client.get(f"{C}/announcements").json()["announcements"] == []
    assert service.reminders("user_b", NOW, NOW + timedelta(days=2)) == []
    assert client.delete(f"{I}/classroom").status_code == 409
    room.as_user("user_a")
    assert set(_homework()) == {"Work a"}


def test_reminders_and_calendar(room):
    _connect(room)
    due = (NOW + timedelta(hours=30)).replace(second=0)
    room.course("1", [_work("open", due), _work("sent", due), _work("late-news", NOW + timedelta(hours=5)), _work("free")],
                subs=[{"courseWorkId": "sent", "state": "TURNED_IN"}])
    _sync()

    def asked(low=NOW, high=NOW + timedelta(hours=12)):
        r = client.get("/api/v1/calendar/reminders", params={"from": low.isoformat(), "to": high.isoformat()})
        assert r.status_code == 200, r.text
        return r.json()["reminders"]

    # A day before "late-news" had already passed when it appeared
    assert [(r["title"], r["location"], datetime.fromisoformat(r["at"])) for r in asked()] == [("Due: Work open", "Physics", due - timedelta(days=1))]
    assert client.patch(f"{I}/classroom", json={"remind_minutes": 60}).json()["settings"]["remind_minutes"] == 60
    assert [r["title"] for r in asked()] == ["Due: Work late-news"]
    client.patch(f"{I}/classroom", json={"remind_minutes": 0})
    assert asked() == []
    assert client.patch(f"{I}/classroom", json={"remind_minutes": 7}).status_code == 422
    day = due.date().isoformat()
    shown = client.get("/api/v1/calendar/layers", params={"from": day, "to": day}).json()["homework"]
    assert {"Work open", "Work sent"} <= {h["title"] for h in shown} and "Work free" not in {h["title"] for h in shown}


def test_switching_announcements_off_deletes_them_and_on_fetches_again(room):
    _connect(room)
    room.course("1", [_work("a")], posts=[_post("p")])
    _sync()
    client.patch(f"{I}/classroom", json={"announcements": False})
    assert client.get(f"{C}/announcements").json()["announcements"] == []
    _sync()
    assert client.get(f"{C}/announcements").json()["announcements"] == []
    client.patch(f"{I}/classroom", json={"announcements": True})
    assert _sync(False).json()["synced"] is True
    assert len(client.get(f"{C}/announcements").json()["announcements"]) == 1


def test_disconnecting_tells_google_only_when_gmail_uses_another_account(room):
    _connect(room)
    _connect(room, google.READ, "gmail")
    room.course("1", [_work("a")])
    _sync()
    room.db["mail_findings"].insert_one({"id": "f", "user_id": "user_a"})
    assert client.delete(f"{I}/classroom").json() == {"revoked": False, "shared": True}
    room.revoke.assert_not_awaited()
    assert room.db["classroom_items"].count_documents({}) == 0 and room.db["mail_findings"].count_documents({}) == 1
    assert client.get(I).json()["integrations"][0]["status"] == "connected"
    assert client.delete(f"{I}/gmail").json() == {"revoked": True, "shared": False}
    room.gmail.return_value = "other@gmail.com"
    _connect(room)
    _connect(room, google.READ, "gmail")
    assert client.delete(f"{I}/classroom").json() == {"revoked": True, "shared": False}
