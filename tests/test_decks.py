"""Decks, and cards students write, edit, move and delete themselves."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from apps.chat.llm import LLMReply
from apps.flashcards import decks
from apps.flashcards.service import flashcard_service
from apps.workspaces import service as workspaces
from manage import app
from tests.test_learning import FLASHCARD_REPLY, fake_sources  # noqa: F401 (fixture)
from tests.test_review import _card, _today

client = TestClient(app)
F = "/api/v1/flashcards"


@pytest.fixture
def db(test_db, as_user):
    workspaces.ensure_indexes()
    flashcard_service.ensure_indexes()
    as_user("user_a")
    return test_db


def _write(question="Q", headers=None, **fields):
    return client.post(F, json={"question": question, "answer": "A", **fields}, headers=headers)


def _decks(headers=None):
    return {d["name"]: d for d in client.get(f"{F}/decks", headers=headers).json()["decks"]}


def _deck(name, headers=None):
    return client.post(f"{F}/decks", json={"name": name}, headers=headers).json()["id"]


def test_existing_cards_are_sorted_once_by_where_they_came_from(db):
    _card(db, "plain")
    _card(db, "plan", exam_id="plan_1", genre="Biology final", source="x")
    _card(db, "missed", source_question="quiz:q1")
    found = _decks()
    assert list(found) == ["General", "Biology final", "Missed questions"]
    assert all(d["total"] == 1 and d["due"] == 1 for d in found.values())
    before = list(db["flashcards"].find().sort("card_id")) + list(db["flashcard_decks"].find().sort("id"))
    assert _decks() == found
    assert before == list(db["flashcards"].find().sort("card_id")) + list(db["flashcard_decks"].find().sort("id"))


def test_two_first_requests_make_one_general(db):
    ws = workspaces.get_default("user_a")["id"]
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda _: decks.sort_cards("user_a", ws), range(6)))
    assert db["flashcard_decks"].count_documents({}) == 1


def test_write_a_card_and_review_it(db):
    chem = _deck("Chemistry")
    made = _write("  What is $pH$?  ", deck_id=chem, explanation="Why")
    assert made.status_code == 201
    card = made.json()
    assert card["question"] == "What is $pH$?" and card["due_day"] == _today() and card["deck_id"] == chem
    assert _write().json()["deck_id"] == _decks()["General"]["id"]
    due = client.get(f"{F}/due", params={"deck_id": chem}).json()
    assert due["due_total"] == 1 and due["cards"][0]["card_id"] == card["card_id"]
    assert client.get(f"{F}/due").json()["due_total"] == 2
    assert client.post(f"{F}/{card['card_id']}/review", json={"result": "know"}).status_code == 200
    assert _decks()["Chemistry"]["due"] == 0 and _decks()["Chemistry"]["total"] == 1


def test_blank_or_too_long_text_is_refused(db):
    for bad in ({"question": "   "}, {"answer": " "}, {"question": "x" * 2001}, {"answer": "x" * 4001}, {"explanation": "x" * 4001}):
        assert _write(**{"question": "Q", **bad}).status_code == 422
    card = _write().json()["card_id"]
    assert client.patch(f"{F}/{card}", json={"question": "  "}).status_code == 422
    assert db["flashcards"].count_documents({}) == 1


def test_editing_and_moving_keep_the_schedule(db):
    _card(db, "ai", "2099-01-01", step=3, citations=[{"chunk_id": "c", "doc_id": "d"}])
    own = _write().json()["card_id"]
    client.get(F)
    chem = _deck("Chemistry")
    moved = client.patch(f"{F}/ai", json={"deck_id": chem}).json()
    assert moved["deck_id"] == chem and moved["edited"] is False
    edited = client.patch(f"{F}/ai", json={"answer": "Better", "explanation": ""}).json()
    assert edited["answer"] == "Better" and edited["edited"] is True and edited["citations"][0]["doc_id"] == "d"
    saved = db["flashcards"].find_one({"card_id": "ai"})
    assert saved["due_day"] == "2099-01-01" and saved["step"] == 3 and saved["deck_id"] == chem
    assert client.patch(f"{F}/{own}", json={"answer": "New"}).json()["edited"] is False


def test_deleting_a_deck_takes_only_its_cards(db):
    chem = _deck("Chemistry")
    _write("gone", deck_id=chem)
    _write("stays")
    general = _decks()["General"]["id"]
    assert client.delete(f"{F}/decks/{general}").status_code == 400
    assert client.delete(f"{F}/decks/{chem}").status_code == 204
    assert [c["question"] for c in client.get(F).json()["cards"]] == ["stays"]
    assert list(_decks()) == ["General"]


def test_a_deleted_plan_deck_comes_back_for_new_cards(db):
    _card(db, "p1", exam_id="plan_1", genre="Final")
    client.delete(f"{F}/decks/{_decks()['Final']['id']}")
    _card(db, "p2", exam_id="plan_1", genre="Final", workspace_id=workspaces.get_default("user_a")["id"])
    assert _decks()["Final"]["total"] == 1


def test_delete_a_card(db):
    card = _write().json()["card_id"]
    assert client.delete(f"{F}/{card}").status_code == 204
    assert client.delete(f"{F}/{card}").status_code == 404
    assert client.get(F).json()["total"] == 0


def test_deck_names(db):
    chem = _deck("Chemistry (1)")
    assert client.post(f"{F}/decks", json={"name": " chemistry (1) "}).status_code == 409
    assert client.post(f"{F}/decks", json={"name": "general"}).status_code == 409
    assert client.post(f"{F}/decks", json={"name": "  "}).status_code == 400
    assert client.patch(f"{F}/decks/{chem}", json={"name": "CHEMISTRY (1)"}).status_code == 204
    assert client.patch(f"{F}/decks/{_decks()['General']['id']}", json={"name": "Everything"}).status_code == 204
    assert list(_decks()) == ["Everything", "CHEMISTRY (1)"]
    with patch.object(decks, "MAX_DECKS", 2):
        assert client.post(f"{F}/decks", json={"name": "Third"}).status_code == 409


def test_search_is_plain_text_and_pages_dont_overlap(db):
    for i in range(5):
        _write(f"card {i}")
    _write("the regex .* matches")
    assert client.get(F, params={"q": ".*"}).json()["total"] == 1
    assert client.get(F, params={"q": "CARD"}).json()["total"] == 5
    db["flashcards"].update_many({}, {"$set": {"created_at": db["flashcards"].find_one()["created_at"]}})
    seen = [c["card_id"] for skip in (0, 2, 4) for c in client.get(F, params={"limit": 2, "skip": skip}).json()["cards"]]
    assert len(set(seen)) == 6


def test_other_students_and_other_workspaces_are_out_of_reach(db, as_user):
    bio = {"X-Workspace-Id": client.post("/api/v1/workspaces", json={"name": "Bio"}).json()["id"]}
    bio_deck, deck, card = _deck("Cells", bio), _deck("Mine"), _write().json()["card_id"]
    assert "Mine" not in _decks(bio)
    assert _write(deck_id=bio_deck).status_code == 404
    assert client.patch(f"{F}/{card}", json={"deck_id": bio_deck}).status_code == 404
    assert client.post(f"{F}/generate", json={"genre": "X", "deck_id": bio_deck}).status_code == 404
    as_user("user_b")
    assert client.patch(f"{F}/{card}", json={"answer": "hacked"}).status_code == 404
    assert client.delete(f"{F}/{card}").status_code == 404
    assert client.patch(f"{F}/decks/{deck}", json={"name": "hacked"}).status_code == 404
    assert client.delete(f"{F}/decks/{deck}").status_code == 404
    assert _write(deck_id=deck).status_code == 404
    assert client.get(F, params={"deck_id": deck}).json()["total"] == 0
    assert db["flashcards"].find_one({"card_id": card})["answer"] == "A"


def test_generated_cards_go_to_the_chosen_deck_or_general_if_it_was_deleted(db, fake_sources):
    chem = _deck("Chemistry")
    body = {"genre": "Chemistry", "deck_id": chem}
    with patch("apps.chat.llm.llm_client.complete", AsyncMock(return_value=LLMReply(content=FLASHCARD_REPLY))):
        made = client.post(f"{F}/generate", json=body).json()["cards"]
        again = client.post(f"{F}/another", json={"card_ids": [made[0]["card_id"]]}).json()["cards"]
    assert _decks()["Chemistry"]["total"] == len(made) + len(again)

    async def deleted_meanwhile(*args, **kwargs):
        decks.delete("user_a", workspaces.get_default("user_a")["id"], chem)
        return LLMReply(content=FLASHCARD_REPLY)
    with patch("apps.chat.llm.llm_client.complete", deleted_meanwhile):
        late = client.post(f"{F}/generate", json=body).json()["cards"]
    assert late and _decks()["General"]["total"] == len(late)


def test_deleting_a_workspace_removes_its_decks(db):
    ws = client.post("/api/v1/workspaces", json={"name": "Bio"}).json()["id"]
    _write(deck_id=_deck("Cells", {"X-Workspace-Id": ws}), headers={"X-Workspace-Id": ws})
    client.patch(f"/api/v1/workspaces/{ws}", json={"archived": True})
    assert client.delete(f"/api/v1/workspaces/{ws}").status_code == 200
    assert db["flashcard_decks"].count_documents({"workspace_id": ws}) == 0
