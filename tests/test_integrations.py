from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from apps.integrations import google, service
from core.settings import settings
from manage import app

client = TestClient(app)
I = "/api/v1/integrations"


@pytest.fixture
def g(test_db, as_user, monkeypatch):
    service.ensure_indexes()
    for name in ("google_client_id", "google_client_secret", "google_redirect_uri"):
        monkeypatch.setattr(settings, name, f"test-{name}")
    monkeypatch.setattr(settings, "integrations_key", Fernet.generate_key().decode())
    as_user("user_a")
    with patch.object(google, "exchange", AsyncMock(return_value=_token())) as exchange, \
            patch.object(google, "address", AsyncMock(return_value="a@gmail.com")) as address, \
            patch.object(google, "refresh", AsyncMock(return_value="ACCESS")) as refresh, \
            patch.object(google, "revoke", AsyncMock(return_value=True)) as revoke:
        yield {"db": test_db, "exchange": exchange, "address": address, "refresh": refresh, "revoke": revoke, "as_user": as_user}


def _token(scope=google.READ, **extra):
    return {"access_token": "ACCESS", "refresh_token": "REFRESH-SECRET", "scope": scope, **extra}


def _state(organise=False):
    url = client.post(f"{I}/gmail/connect", json={"organise": organise}).json()["url"]
    return parse_qs(urlparse(url).query)["state"][0]


def _finish(state):
    return client.post(f"{I}/callback", json={"state": state, "code": "CODE"})


def _connect(g, organise=False):
    g["exchange"].return_value = _token(google.MODIFY if organise else google.READ)
    r = _finish(_state(organise))
    assert r.status_code == 200, r.text
    return r.json()


def test_connecting_asks_only_for_reading(g):
    url = client.post(f"{I}/gmail/connect", json={}).json()["url"]
    query = parse_qs(urlparse(url).query)
    assert query["scope"] == [google.READ] and query["code_challenge_method"] == ["S256"]
    found = _connect(g)
    assert found["status"] == "connected" and found["address"] == "a@gmail.com"
    assert found["permissions"] == {"find_events": True, "organise": False, "send": False}


def test_a_state_works_once(g):
    state = _state()
    assert _finish(state).status_code == 200
    assert _finish(state).status_code == 400


def test_a_state_from_another_account_or_past_its_time_is_refused(g):
    state = _state()
    g["as_user"]("user_b")
    assert _finish(state).status_code == 400
    g["as_user"]("user_a")
    g["db"]["integration_states"].update_many({}, {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert _finish(state).status_code == 400
    g["exchange"].assert_not_called()


def test_tokens_are_encrypted_and_never_returned(g):
    _connect(g)
    assert "REFRESH-SECRET" not in str(list(g["db"]["integrations"].find()))
    body = client.get(I).text
    assert "REFRESH-SECRET" not in body and "token" not in body


def test_organising_needs_googles_permission_and_sending_needs_organising(g):
    _connect(g)
    assert client.patch(f"{I}/gmail", json={"organise": True}).status_code == 409
    assert _connect(g, organise=True)["permissions"]["organise"] is True
    assert client.patch(f"{I}/gmail", json={"send": True}).json()["permissions"]["send"] is True
    off = client.patch(f"{I}/gmail", json={"organise": False}).json()["permissions"]
    assert off["organise"] is False and off["send"] is False
    assert client.patch(f"{I}/gmail", json={"send": True}).json()["permissions"]["send"] is False
    assert service.allowed("user_a", "find_events") and not service.allowed("user_a", "send")


def test_an_unticked_permission_stays_off(g):
    g["exchange"].return_value = _token(google.READ)
    assert _finish(_state(organise=True)).json()["permissions"]["organise"] is False
    g["exchange"].return_value = _token("openid")
    assert _finish(_state()).status_code == 400


def test_an_ended_grant_asks_to_reconnect_and_is_never_401(g):
    import asyncio
    _connect(g)
    g["refresh"].side_effect = google.GrantRevoked()
    with pytest.raises(google.IntegrationError) as e:
        asyncio.run(service.access_token("user_a"))
    assert e.value.status_code == 409
    assert client.get(I).json()["integrations"][0]["status"] == "reconnect"
    assert _connect(g)["status"] == "connected"


def test_a_changed_key_asks_to_reconnect(g, monkeypatch):
    import asyncio
    _connect(g)
    monkeypatch.setattr(settings, "integrations_key", Fernet.generate_key().decode())
    with pytest.raises(google.IntegrationError):
        asyncio.run(service.access_token("user_a"))
    assert client.delete(f"{I}/gmail").json() == {"revoked": False, "shared": False}


def test_disconnecting_deletes_only_this_students_mail_data(g):
    _connect(g)
    for name in ("mail_findings", "mail_actions"):
        g["db"][name].insert_many([{"id": u, "user_id": u} for u in ("user_a", "user_b")])
    g["revoke"].return_value = False
    assert client.delete(f"{I}/gmail").json() == {"revoked": False, "shared": False}
    assert g["db"]["integrations"].count_documents({}) == 0
    for name in ("mail_findings", "mail_actions"):
        assert [d["user_id"] for d in g["db"][name].find()] == ["user_b"]
    assert client.delete(f"{I}/gmail").status_code == 409


def test_another_mailbox_starts_clean_but_the_same_one_keeps_its_choices(g):
    _connect(g, organise=True)
    client.patch(f"{I}/gmail", json={"find_events": False})
    g["db"]["mail_findings"].insert_one({"user_id": "user_a"})
    assert _connect(g, organise=True)["permissions"]["find_events"] is False
    assert g["db"]["mail_findings"].count_documents({}) == 1
    g["address"].return_value = "other@gmail.com"
    assert _connect(g)["permissions"] == service.DEFAULTS
    assert g["db"]["mail_findings"].count_documents({}) == 0


def test_without_google_settings_gmail_is_not_available(g, monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "")
    assert client.get(I).json()["integrations"][0]["available"] is False
    assert client.post(f"{I}/gmail/connect", json={}).status_code == 503
