from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from apps.invites import service as invites
from manage import app

client = TestClient(app)
NEW = {"email": "new@x.com", "password": "password123"}


def test_register_with_valid_code_increments_and_stores_code(test_db):
    invites.create(2, "admin", code="beta-uni1")
    r = client.post("/api/v1/auth/register", json={**NEW, "invite_code": " Beta-Uni1 "})
    assert r.status_code == 201
    assert test_db["invite_codes"].find_one({"code": "BETA-UNI1"})["used"] == 1
    assert test_db["users"].find_one({"email": "new@x.com"})["invite_code"] == "BETA-UNI1"


def test_register_without_code_is_rejected(test_db):
    assert client.post("/api/v1/auth/register", json=NEW).status_code == 422


@pytest.mark.parametrize("setup,expected", [
    (lambda: None, "doesn't exist"),
    (lambda: (invites.create(5, "a", code="C"), invites.disable("C")), "no longer active"),
    (lambda: invites.create(5, "a", code="C", expires_at=datetime.now(timezone.utc) - timedelta(days=1)), "expired"),
    (lambda: invites.create(0, "a", code="C"), "no sign-ups left"),
])
def test_each_failure_reason(test_db, setup, expected):
    setup()
    r = client.post("/api/v1/auth/register", json={**NEW, "invite_code": "C"})
    assert r.status_code == 400
    assert expected in r.json()["detail"]
    assert test_db["users"].count_documents({}) == 0


def test_last_slot_taken_exactly_once(test_db):
    invites.create(1, "admin", code="LAST")

    def attempt(_):
        try:
            invites.redeem("LAST")
            return True
        except invites.InviteError:
            return False

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert results.count(True) == 1
    assert test_db["invite_codes"].find_one({"code": "LAST"})["used"] == 1


def test_failed_registration_gives_the_slot_back(test_db):
    invites.create(5, "admin", code="DUP")
    assert client.post("/api/v1/auth/register", json={**NEW, "invite_code": "DUP"}).status_code == 201
    # Same email again: registration fails after redeeming, so the slot is released
    assert client.post("/api/v1/auth/register", json={**NEW, "invite_code": "DUP"}).status_code == 400
    assert test_db["invite_codes"].find_one({"code": "DUP"})["used"] == 1


def test_existing_users_log_in_without_a_code(test_db):
    invites.create(1, "admin", code="X")
    client.post("/api/v1/auth/register", json={**NEW, "invite_code": "X"})
    assert client.post("/api/v1/auth/login", json=NEW).status_code == 200
