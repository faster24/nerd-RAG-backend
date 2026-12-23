"""Features mark usage counted only for a usable result, and refuse at the daily limit."""
import json
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from apps.chat import llm
from apps.usage import service as usage
from manage import app
from tests.test_learning import FLASHCARD_REPLY, QUIZ_JSON, fake_sources  # noqa: F401 (fixture)

client = TestClient(app)
META = {"provider": "claude-code", "model": "claude-code"}


def _model_says(text):
    return patch.object(llm.llm_client, "_call", AsyncMock(return_value=(text, META)))


def _student(db, uid="user_a"):
    db["users"].insert_one({"uid": uid, "email": f"{uid}@x.com", "role": "student", "token_version": 0})


QUIZ_BODY = {"topic": "Acids", "difficulty": "easy", "num_questions": 3, "tz": "Asia/Yangon"}


def test_quiz_counts_once_and_stores_timezone(test_db, as_user, fake_sources):
    _student(test_db)
    as_user("user_a")
    with _model_says(json.dumps(QUIZ_JSON)):
        assert client.post("/api/v1/quizzes/generate", json=QUIZ_BODY).status_code == 201
    assert usage.used_today("user_a", "quizzes") == 1
    assert usage.user_timezone("user_a") == "Asia/Yangon"


def test_unusable_quiz_is_recorded_but_not_counted(test_db, as_user, fake_sources):
    _student(test_db)
    as_user("user_a")
    with _model_says("sorry, no quiz today"):
        assert client.post("/api/v1/quizzes/generate", json=QUIZ_BODY).status_code == 502
    assert usage.used_today("user_a", "quizzes") == 0
    assert test_db["ai_usage"].count_documents({"task": "quizzes"}) == 1


def test_flashcards_limit_returns_429(test_db, as_user, fake_sources, monkeypatch):
    monkeypatch.setattr("core.settings.settings.limit_flashcards_per_day", 1)
    _student(test_db)
    as_user("user_a")
    with _model_says(FLASHCARD_REPLY):
        assert client.post("/api/v1/flashcards/generate", json={"genre": "Chemistry"}).status_code == 200
        second = client.post("/api/v1/flashcards/generate", json={"genre": "Chemistry"})
    assert second.status_code == 429
    assert "resets at midnight" in second.json()["detail"]


def test_chat_message_counts(test_db, as_user):
    from apps.chat.service import chat_service
    _student(test_db)
    as_user("user_a")
    session = client.post("/api/v1/chat/sessions", json={}).json()
    with patch.object(chat_service, "search_user_notes", AsyncMock(return_value=[])), \
         patch.object(chat_service, "search_questions", AsyncMock(return_value=[])), _model_says("pH 7"):
        r = client.post(f"/api/v1/chat/sessions/{session['id']}/messages", json={"content": "pH?"})
    assert r.status_code in (200, 201)
    assert usage.used_today("user_a", "chat") == 1


def test_usage_today_endpoint(test_db, as_user):
    _student(test_db)
    as_user("user_a")
    usage.record("user_a", "chat", mode="cli", counted=True)
    data = client.get("/api/v1/usage/today").json()
    assert data["chat"] == {"used": 1, "limit": 50}
    assert set(data) == {"unlimited", "chat", "flashcards", "quizzes", "notebook", "mail", "mail_check", "upload"}
    assert data["unlimited"] is False
    as_user("user_a", role="admin")
    assert client.get("/api/v1/usage/today").json()["unlimited"] is True
