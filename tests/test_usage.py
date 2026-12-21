from datetime import datetime, timezone

from apps.usage import service as usage

NOON_UTC = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
LATE_UTC = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)  # already Dec 5 in Yangon (UTC+6:30)


def _user(db, uid="u1", **fields):
    db["users"].insert_one({"uid": uid, "email": f"{uid}@x.com", **fields})


def test_local_day_falls_back_to_utc():
    assert usage.local_day("Asia/Yangon", LATE_UTC) == "2026-12-05"
    assert usage.local_day("Not/AZone", LATE_UTC) == "2026-12-04"
    assert usage.local_day(None, LATE_UTC) == "2026-12-04"


def test_timezone_is_set_once_and_invalid_ignored(test_db):
    _user(test_db)
    usage.remember_timezone("u1", "Not/AZone")
    assert usage.user_timezone("u1") is None
    usage.remember_timezone("u1", "Asia/Yangon")
    usage.remember_timezone("u1", "America/New_York")
    assert usage.user_timezone("u1") == "Asia/Yangon"


def test_used_today_counts_only_counted_records(test_db):
    _user(test_db)
    usage.record("u1", "chat", mode="cli", counted=True, now=NOON_UTC)
    pending = usage.record("u1", "chat", mode="cli", now=NOON_UTC)
    usage.record("u1", "quizzes", mode="cli", counted=True, now=NOON_UTC)
    assert usage.used_today("u1", "chat", NOON_UTC) == 1
    usage.mark_counted(pending)
    assert usage.used_today("u1", "chat", NOON_UTC) == 2


def test_day_boundary_follows_user_timezone(test_db):
    _user(test_db, timezone="Asia/Yangon")
    usage.record("u1", "chat", mode="cli", counted=True, now=NOON_UTC)  # Dec 4 in Yangon
    assert usage.used_today("u1", "chat", NOON_UTC) == 1
    assert usage.used_today("u1", "chat", LATE_UTC) == 0  # Dec 5 there: new day


def test_spend_includes_uncounted_calls(test_db):
    _user(test_db)
    usage.record("u1", "chat", mode="api", cost_usd=0.25, counted=True, now=NOON_UTC)
    usage.record("u1", "quizzes", mode="api", cost_usd=0.5, now=NOON_UTC)  # billed, but unusable result
    assert usage.spend_today_utc(NOON_UTC) == 0.75


def test_pause_switch(test_db):
    assert usage.is_paused() is False
    usage.set_paused(True)
    assert usage.is_paused() is True
    usage.set_paused(False)
    assert usage.is_paused() is False


# --- Limit gate -------------------------------------------------------------------

import pytest

from apps.chat.llm import LLMError


def _fill(uid, task, n):
    for _ in range(n):
        usage.record(uid, task, mode="cli", counted=True, now=NOON_UTC)


def test_student_blocked_at_limit_with_429(test_db, monkeypatch):
    monkeypatch.setattr("core.settings.settings.limit_chat_per_day", 2)
    _user(test_db, role="student")
    _fill("u1", "chat", 1)
    usage.check_allowed("u1", "chat", NOON_UTC)
    _fill("u1", "chat", 1)
    with pytest.raises(LLMError) as e:
        usage.check_allowed("u1", "chat", NOON_UTC)
    assert e.value.status_code == 429 and "resets at midnight" in e.value.message


def test_teacher_gets_student_limits_admin_skips(test_db, monkeypatch):
    monkeypatch.setattr("core.settings.settings.limit_quizzes_per_day", 1)
    _user(test_db, "t1", role="teacher")
    _user(test_db, "a1", role="admin")
    _fill("t1", "quizzes", 1)
    _fill("a1", "quizzes", 5)
    with pytest.raises(LLMError):
        usage.check_allowed("t1", "quizzes", NOON_UTC)
    usage.check_allowed("a1", "quizzes", NOON_UTC)


def test_pause_and_cap_stop_everyone_including_admin(test_db, monkeypatch):
    monkeypatch.setattr("core.settings.settings.ai_daily_spend_cap_usd", 1.0)
    _user(test_db, "a1", role="admin")
    usage.set_paused(True)
    with pytest.raises(LLMError) as e:
        usage.check_allowed("a1", "chat", NOON_UTC)
    assert e.value.status_code == 503
    usage.set_paused(False)
    usage.check_allowed("a1", "chat", NOON_UTC)
    usage.record("a1", "chat", mode="api", cost_usd=1.0, now=NOON_UTC)
    with pytest.raises(LLMError):
        usage.check_allowed("a1", "chat", NOON_UTC)


def test_disabled_user_refused(test_db):
    _user(test_db, disabled=True, role="admin")
    with pytest.raises(LLMError):
        usage.check_allowed("u1", "chat", NOON_UTC)
