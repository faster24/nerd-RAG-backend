"""Spaced repetition through the API: due list, scheduling on review, missed quiz questions."""
from datetime import date, timedelta, timezone, datetime

from fastapi.testclient import TestClient

from apps.usage import service as usage
from manage import app
from tests.test_learning import _generate_quiz, fake_sources  # noqa: F401 (fixture)

client = TestClient(app)


def _today():
    return usage.local_day(None)


def _card(db, card_id, due_day=None, step=0, **extra):
    doc = {"card_id": card_id, "user_id": "user_a", "concept_ids": [], "question": f"Q {card_id}", "answer": "A",
           "explanation": "", "concept_tags": [], "citations": [], "created_at": datetime.now(timezone.utc),
           "step": step, **extra}
    if due_day is not None:
        doc["due_day"] = due_day
    db["flashcards"].insert_one(doc)


def test_due_lists_today_overdue_and_legacy_cards_only(test_db, as_user):
    today = date.fromisoformat(_today())
    _card(test_db, "overdue", (today - timedelta(days=3)).isoformat())
    _card(test_db, "today", today.isoformat())
    _card(test_db, "legacy")  # made before scheduling: no due day
    _card(test_db, "later", (today + timedelta(days=2)).isoformat())
    _card(test_db, "theirs", today.isoformat(), user_id="user_b")
    as_user("user_a")
    data = client.get("/api/v1/flashcards/due").json()
    assert data["due_total"] == 3
    assert {c["card_id"] for c in data["cards"]} == {"overdue", "today", "legacy"}


def test_review_schedules_know_and_again(test_db, as_user):
    today = date.fromisoformat(_today())
    _card(test_db, "c1", today.isoformat(), step=2)
    as_user("user_a")
    r = client.post("/api/v1/flashcards/c1/review", json={"result": "know"}).json()
    assert r["due_day"] == (today + timedelta(days=7)).isoformat()
    assert client.get("/api/v1/flashcards/due").json()["due_total"] == 0
    r = client.post("/api/v1/flashcards/c1/review", json={"result": "again"}).json()
    assert r["due_day"] == (today + timedelta(days=1)).isoformat()
    assert test_db["flashcards"].find_one({"card_id": "c1"})["step"] == 0


def test_review_respects_cap_day(test_db, as_user):
    today = date.fromisoformat(_today())
    cap = (today + timedelta(days=2)).isoformat()
    _card(test_db, "c1", today.isoformat(), step=3, cap_day=cap)
    as_user("user_a")
    assert client.post("/api/v1/flashcards/c1/review", json={"result": "know"}).json()["due_day"] == cap


def test_review_of_someone_elses_card_is_404(test_db, as_user):
    _card(test_db, "c1", _today(), user_id="user_b")
    as_user("user_a")
    assert client.post("/api/v1/flashcards/c1/review", json={"result": "know"}).status_code == 404


def test_missed_quiz_questions_become_due_cards_once(test_db, as_user, fake_sources):
    as_user("user_a")
    quiz_id = _generate_quiz().json()["id"]
    client.post(f"/api/v1/quizzes/{quiz_id}/attempts", json={"answers": {"q1": "B", "q2": "C"}})  # q2 missed
    cards = list(test_db["flashcards"].find({"source_question": {"$exists": True}}))
    assert len(cards) == 1
    card = cards[0]
    assert card["source_question"] == f"{quiz_id}:q2"
    assert card["answer"] == "A. pH 3" and "B. pH 7" in card["question"]
    assert card["explanation"] == "Below 7 is acidic." and card["due_day"] == _today()

    # Learned it, then missed it again on a retake: same card, back to due today
    client.post(f"/api/v1/flashcards/{card['card_id']}/review", json={"result": "know"})
    client.post(f"/api/v1/quizzes/{quiz_id}/attempts", json={"answers": {"q1": "B"}})
    again = list(test_db["flashcards"].find({"source_question": {"$exists": True}}))
    assert len(again) == 1 and again[0]["due_day"] == _today() and again[0]["step"] == 0
    assert client.get("/api/v1/flashcards/due").json()["due_total"] == 1


def test_generated_cards_are_due_today(test_db, as_user, fake_sources):
    from unittest.mock import AsyncMock, patch
    from apps.chat.llm import LLMReply
    from tests.test_learning import FLASHCARD_REPLY
    as_user("user_a")
    with patch("apps.chat.llm.llm_client.complete", AsyncMock(return_value=LLMReply(content=FLASHCARD_REPLY))):
        cards = client.post("/api/v1/flashcards/generate", json={"genre": "Chemistry"}).json()["cards"]
    assert cards and all(c["due_day"] == _today() for c in cards)
