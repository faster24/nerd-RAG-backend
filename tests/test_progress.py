from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from apps.progress import rules
from apps.progress.service import local_day, missions_for, realm_for, streaks
from manage import app

client = TestClient(app)


# --- Pure rules -------------------------------------------------------------------

@pytest.mark.parametrize("xp,index,name,stage", [
    (0, 0, "Body Tempering", "Early"),
    (99, 0, "Body Tempering", "Early"),
    (100, 1, "Body Tempering", "Middle"),
    (299, 2, "Body Tempering", "Late"),
    (300, 3, "Qi Condensation", "Early"),
    (4000, 12, "Nascent Soul", "Early"),
    (99999, 14, "Nascent Soul", "Late"),
])
def test_realm_thresholds(xp, index, name, stage):
    realm = realm_for(xp)
    assert (realm["index"], realm["name"], realm["stage"]) == (index, name, stage)


def test_realm_progress_within_stage_and_cap():
    r = realm_for(150)
    assert (r["xp_into_stage"], r["xp_for_stage"], r["next_at"]) == (50, 100, 200)
    top = realm_for(99999)
    assert top["xp_into_stage"] == top["xp_for_stage"] and top["next_at"] is None


def test_streaks():
    assert streaks([], "2026-12-04") == {"current": 0, "longest": 0, "today_done": False}
    days = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-12-02", "2026-12-03"]
    # Today not studied yet: the run through yesterday still counts
    assert streaks(days, "2026-12-04") == {"current": 2, "longest": 3, "today_done": False}
    assert streaks(days + ["2026-12-04"], "2026-12-04")["current"] == 3
    # A missed day breaks it
    assert streaks(days, "2026-12-05")["current"] == 0


def test_missions_are_stable_for_a_day_and_distinct():
    picked = missions_for("user_a", "2026-12-04")
    assert picked == missions_for("user_a", "2026-12-04")
    assert len(set(picked)) == rules.MISSIONS_PER_DAY
    assert set(picked) <= set(rules.MISSIONS)


def test_local_day_uses_timezone_and_falls_back_to_utc():
    fixed = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)
    with patch("apps.progress.service.datetime") as dt:
        dt.now.side_effect = lambda tz=None: fixed.astimezone(tz)
        assert local_day("UTC") == "2026-12-04"
        assert local_day("Asia/Yangon") == "2026-12-05"  # UTC+6:30 is already tomorrow
        assert local_day("America/New_York") == "2026-12-04"
        assert local_day("Not/AZone") == "2026-12-04"
        assert local_day(None) == "2026-12-04"


# --- Ledger through the API (local MongoDB) -----------------------------------------

@pytest.fixture(autouse=True)
def ledger_indexes(request):
    """The unique ledger index is what makes awards idempotent, so the throwaway DB needs it too."""
    if "test_db" in request.fixturenames:
        from apps.progress.service import progress_service
        request.getfixturevalue("test_db")
        progress_service.ensure_indexes()


def _quiz(db, quiz_id="quiz_1", difficulty="medium", n=4):
    db["quizzes"].insert_one({
        "id": quiz_id, "user_id": "user_a", "title": "Acids", "topic": "Acids", "subject": "Chemistry",
        "difficulty": difficulty, "attempts_count": 0, "best_score": None, "last_score": None,
        "created_at": datetime.now(timezone.utc),
        "questions": [
            {"id": f"q{i}", "question": f"Q{i}", "options": [{"id": "A", "text": "a"}, {"id": "B", "text": "b"}],
             "correct_option_id": "A", "explanation": "", "citations": []}
            for i in range(1, n + 1)
        ],
    })


def _answers(correct, n=4):
    return {f"q{i}": "A" if i <= correct else "B" for i in range(1, n + 1)}


def _submit(quiz_id, correct, n=4):
    response = client.post(f"/api/v1/quizzes/{quiz_id}/attempts", json={"answers": _answers(correct, n), "tz": "UTC"})
    assert response.status_code == 200
    return response.json()["progress"]


@pytest.fixture
def no_missions():
    """Draw a mission nobody can finish in these tests, so mission Qi doesn't blur the numbers."""
    with patch("apps.progress.service.missions_for", lambda uid, day: ["meditate_10"]), \
         patch.dict(rules.MISSIONS, {"meditate_10": ("Meditate", 999, 40)}):
        yield


def test_retakes_pay_only_improvement_and_victory_once(test_db, as_user, no_missions):
    as_user("user_a")
    _quiz(test_db)

    first = _submit("quiz_1", 2)  # 50%: 2 correct, no victory
    assert first["xp_gained"] == 20

    assert _submit("quiz_1", 2)["xp_gained"] == 0  # same score again: nothing

    third = _submit("quiz_1", 3)  # 75%: one more correct + victory
    assert third["xp_gained"] == 10 + rules.VICTORY_XP

    fourth = _submit("quiz_1", 4)  # improvement only, victory already paid
    assert fourth["xp_gained"] == 10
    assert fourth["progress"]["xp"] == 90
    assert {b["key"] for b in fourth["badges"]} == {"flawless_victory"}
    assert test_db["xp_events"].count_documents({"user_id": "user_a", "type": "victory"}) == 1


def test_first_duel_reports_badges_and_breakthrough(test_db, as_user, no_missions):
    as_user("user_a")
    test_db["xp_events"].insert_one({"user_id": "user_a", "type": "seed", "ref": "x", "xp": 280,
                                     "day": local_day("UTC"), "meta": {}})
    _quiz(test_db, difficulty="hard")

    result = _submit("quiz_1", 4)
    assert {b["key"] for b in result["badges"]} >= {"first_blood", "flawless_victory", "elder_slayer", "breakthrough"}
    assert result["breakthrough"]["name"] == "Qi Condensation"
    # 280 Qi had already unlocked the headband and bamboo frame; the breakthrough adds the jade aura
    assert {(c["slot"], c["id"]) for c in result["unlocked"]} == {("aura", "jade")}


def test_completed_mission_pays_once(test_db, as_user):
    as_user("user_a")
    _quiz(test_db)
    with patch("apps.progress.service.missions_for", lambda uid, day: ["win_duel", "keep_streak", "perfect_duel"]):
        first = _submit("quiz_1", 4)
        assert {m["key"] for m in first["missions"]} == {"win_duel", "keep_streak", "perfect_duel"}
        assert first["xp_gained"] == 40 + rules.VICTORY_XP + 50 + 30 + 80

        _quiz(test_db, quiz_id="quiz_2")
        second = _submit("quiz_2", 4)
        assert second["missions"] == []
        assert second["xp_gained"] == 40 + rules.VICTORY_XP


def test_reviews_pay_per_card_per_day_with_cap(test_db, as_user, no_missions):
    as_user("user_a")
    test_db["flashcards"].insert_many([
        {"card_id": f"card_{i}", "user_id": "user_a", "genre": "Biology", "topic": "Cells", "question": "q",
         "answer": "a", "explanation": "", "concept_tags": [], "concept_ids": [], "citations": [],
         "created_at": datetime.now(timezone.utc)}
        for i in range(3)
    ])

    def review(card, result="know"):
        r = client.post(f"/api/v1/flashcards/{card}/review", json={"result": result, "tz": "UTC"})
        assert r.status_code == 200
        return r.json()

    with patch.object(rules, "REVIEW_DAILY_CAP", 2):
        assert review("card_0")["progress"]["xp_gained"] == 2
        again = review("card_0", "again")  # same card, same day: rating saved, no Qi
        assert again["progress"]["xp_gained"] == 0 and again["review_count"] == 2
        assert review("card_1")["progress"]["xp_gained"] == 2
        assert review("card_2")["progress"]["xp_gained"] == 0  # daily cap reached

    assert test_db["flashcards"].find_one({"card_id": "card_0"})["last_result"] == "again"
    assert client.post("/api/v1/flashcards/card_0/review", json={"result": "maybe"}).status_code == 422

    as_user("user_b")
    assert client.post("/api/v1/flashcards/card_0/review", json={"result": "know"}).status_code == 404


def test_equip_only_unlocked_items(test_db, as_user):
    as_user("user_a")
    test_db["users"].insert_one({"uid": "user_a", "email": "a@example.com", "created_at": datetime.now(timezone.utc)})

    progress = client.get("/api/v1/progress", params={"tz": "UTC"}).json()
    assert progress["equipped"] == rules.DEFAULT_EQUIPPED
    assert progress["realm"]["index"] == 0

    assert client.patch("/api/v1/progress/equipped", json={"robe": "crimson"}).status_code == 400
    assert client.patch("/api/v1/progress/equipped", json={"robe": None}).status_code == 400
    assert client.patch("/api/v1/progress/equipped", json={"cape": "red"}).status_code == 422

    test_db["xp_events"].insert_one({"user_id": "user_a", "type": "seed", "ref": "x", "xp": 520,
                                     "day": local_day("UTC"), "meta": {}})
    equipped = client.patch("/api/v1/progress/equipped", json={"robe": "jade", "aura": "jade"}).json()["equipped"]
    assert equipped["robe"] == "jade" and equipped["aura"] == "jade" and equipped["weapon"] == "wooden-sword"


def test_progress_requires_auth():
    assert client.get("/api/v1/progress").status_code == 401
