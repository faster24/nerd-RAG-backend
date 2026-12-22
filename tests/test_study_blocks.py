"""Quizzes and cards made from notebook text, and other versions of them. The LLM is always mocked."""
import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from apps.chat import llm
from apps.retrieval.service import SourceBundle
from apps.usage import service as usage
from apps.workspaces import service as workspaces
from manage import app

client = TestClient(app)
Q, F = "/api/v1/quizzes", "/api/v1/flashcards"
META = {"provider": "claude-code", "model": "claude-code"}
QUIZ = json.dumps({"title": "Cells", "questions": [
    {"question": f"OLD-QUESTION-{i}", "options": ["w", "x", "y", "z"], "correct_option": "B", "explanation": "OLD-WHY", "sources": []} for i in range(2)]})
CARDS = json.dumps({"cards": [{"question": f"OLD-CARD-{i}", "answer": "OLD-ANSWER", "explanation": "", "sources": []} for i in range(3)]})


@pytest.fixture
def study(test_db, as_user):
    workspaces.ensure_indexes()
    test_db["users"].insert_one({"uid": "user_a", "email": "a@x.com", "role": "student"})
    as_user("user_a")
    ws = workspaces.create("user_a", "Biology")["id"]
    with patch("apps.retrieval.service.retrieval_service.gather_sources", AsyncMock(return_value=SourceBundle("SOURCES"))) as gather, \
            patch.object(llm.llm_client, "_call", AsyncMock(return_value=(QUIZ, META))) as call:
        yield {"db": test_db, "headers": {"X-Workspace-Id": ws}, "ws": ws, "gather": gather, "call": call, "as_user": as_user}


def _quiz(study, **body):
    study["call"].return_value = (QUIZ, META)
    r = client.post(f"{Q}/generate", json={"topic": "My page", "difficulty": "hard", "num_questions": 2, **body}, headers=study["headers"])
    assert r.status_code == 201
    return r.json()


def _cards(study, **body):
    study["call"].return_value = (CARDS, META)
    r = client.post(f"{F}/generate", json={"genre": "My page", **body}, headers=study["headers"])
    assert r.status_code == 200
    return [c["card_id"] for c in r.json()["cards"]]


def _sent(study):
    messages = study["call"].call_args.args[0]
    return messages[0]["content"], [m["content"] for m in messages if m["role"] == "context"]


@pytest.mark.parametrize("make", [_quiz, _cards])
def test_page_text_is_given_as_data_and_searched_for(study, make):
    make(study, text="PAGE-TEXT " + "x" * 1000)
    system, context = _sent(study)
    assert context[0].startswith("PAGE-TEXT") and context[1] == "SOURCES"
    assert "PAGE-TEXT" not in system and "1. The student's own notes" in system
    query = study["gather"].call_args.args[1]
    assert "My page" in query and "PAGE-TEXT" in query and len(query) < 700


@pytest.mark.parametrize("make", [_quiz, _cards])
def test_without_page_text_nothing_changes(study, make):
    make(study)
    system, context = _sent(study)
    assert context == ["SOURCES"] and system.endswith("The sources are in the context block below.")
    assert study["gather"].call_args.args[1] == "My page"


def test_page_text_has_a_limit(study):
    assert client.post(f"{Q}/generate", json={"topic": "x", "text": "x" * 8001}).status_code == 422
    assert client.post(f"{F}/generate", json={"genre": "x", "text": "x" * 8001}).status_code == 422


def test_another_quiz_keeps_the_settings_and_the_old_quiz(study):
    old = _quiz(study)
    client.post(f"{Q}/{old['id']}/attempts", json={"answers": {"q1": "B"}})
    before = study["db"]["quizzes"].find_one({"id": old["id"]})
    r = client.post(f"{Q}/{old['id']}/another", json={})  # no workspace named: it goes where the old one is
    assert r.status_code == 201
    new = r.json()
    assert new["id"] != old["id"] and new["attempts_count"] == 0
    assert [new[k] for k in ("topic", "subject", "difficulty", "num_questions")] == ["My page", None, "hard", 2]
    assert "correct_option_id" not in r.text and "OLD-WHY" not in r.text
    assert study["db"]["quizzes"].find_one({"id": old["id"]}) == before
    assert study["db"]["quizzes"].find_one({"id": new["id"]})["workspace_id"] == study["ws"]
    system, context = _sent(study)
    assert "OLD-QUESTION-1" in context[0] and "OLD-WHY" in context[0] and "OLD-" not in system
    assert usage.used_today("user_a", "quizzes") == 2


def test_another_card_set(study):
    old = _cards(study, topic="Energy")
    r = client.post(f"{F}/another", json={"card_ids": [*old, "card_missing"]})
    assert r.status_code == 200
    new = [c["card_id"] for c in r.json()["cards"]]
    assert len(new) == 3 and not set(new) & set(old)
    saved = study["db"]["flashcards"].find_one({"card_id": new[0]})
    assert (saved["genre"], saved["topic"], saved["workspace_id"]) == ("My page", "Energy", study["ws"])
    system, context = _sent(study)
    assert "OLD-CARD-2" in context[0] and "OLD-" not in system
    assert usage.used_today("user_a", "flashcards") == 2


def test_cards_by_id_keep_their_order_and_skip_what_is_not_yours(study):
    ids = _cards(study)
    asked = [ids[2], "card_missing", ids[0]]
    assert [c["card_id"] for c in client.get(f"{F}/set", params={"ids": ",".join(asked)}).json()["cards"]] == [ids[2], ids[0]]
    assert client.get(f"{F}/set", params={"ids": ",".join(["x"] * 13)}).status_code == 422
    study["as_user"]("user_b")
    assert client.get(f"{F}/set", params={"ids": ",".join(ids)}).json()["cards"] == []


def test_someone_elses_items_cost_nothing(study):
    quiz, ids = _quiz(study), _cards(study)
    study["call"].reset_mock()
    study["as_user"]("user_b")
    assert client.post(f"{Q}/{quiz['id']}/another", json={}).status_code == 404
    assert client.post(f"{F}/another", json={"card_ids": ids}).status_code == 404
    study["call"].assert_not_called()


def test_a_failed_answer_stores_nothing_and_costs_nothing(study):
    quiz, ids = _quiz(study), _cards(study)
    study["call"].return_value = ("no json here", META)
    assert client.post(f"{Q}/{quiz['id']}/another", json={}).status_code == 502
    assert client.post(f"{F}/another", json={"card_ids": ids}).status_code == 502
    assert study["db"]["quizzes"].count_documents({}) == 1 and study["db"]["flashcards"].count_documents({}) == 3
    assert usage.used_today("user_a", "quizzes") == usage.used_today("user_a", "flashcards") == 1
