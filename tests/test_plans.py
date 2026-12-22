from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from apps.chat import llm
from apps.documents.service import document_service
from apps.usage import service as usage
from manage import app
from tests.test_learning import FLASHCARD_REPLY

client = TestClient(app)
META = {"provider": "claude-code", "model": "claude-code"}


def _day(offset):
    return (date.fromisoformat(usage.local_day(None)) + timedelta(days=offset)).isoformat()


@pytest.fixture
def docs(test_db, as_user):
    """user_a owns two processed documents with 15 and 5 chunks; user_b owns one."""
    test_db["users"].insert_one({"uid": "user_a", "email": "a@x.com", "role": "student"})
    for doc_id, owner, n, state in [("d1", "user_a", 15, "completed"), ("d2", "user_a", 5, "completed"),
                                    ("dx", "user_b", 3, "completed"), ("dp", "user_a", 2, "processing")]:
        test_db["metadata"].insert_one({"id": doc_id, "user_id": owner, "status": state, "filename": f"{doc_id}.pdf"})
        test_db["chunks"].insert_many([{"document_id": doc_id, "chunk_index": i, "text": f"{doc_id} part {i}"} for i in range(n)])
    as_user("user_a")
    with patch.object(document_service, "db", test_db), patch.object(document_service, "collection", test_db["chunks"]):
        yield test_db


def _create(**over):
    body = {"name": "Biology final", "exam_date": _day(11), "doc_ids": ["d1", "d2"], **over}
    return client.post("/api/v1/plans", json=body)


def test_create_paces_twenty_sections_over_ten_days(docs):
    r = _create()
    assert r.status_code == 201
    plan = r.json()
    assert (plan["total_sections"], plan["days_left"], plan["todays_share"]) == (20, 10, 2)
    assert plan["done_today"] is False and plan["finished"] is False


@pytest.mark.parametrize("over,detail", [
    ({"exam_date": _day(0)}, "future"),
    ({"exam_date": "not-a-date"}, "date like"),
    ({"doc_ids": ["d1", "dx"]}, "your processed documents"),   # someone else's document
    ({"doc_ids": ["dp"]}, "your processed documents"),         # still processing
])
def test_create_validation(docs, over, detail):
    r = _create(**over)
    assert r.status_code in (400, 422) and (r.status_code == 422 or detail in r.json()["detail"])


def test_make_todays_cards_once_per_day_with_cap_and_citations(docs):
    plan_id = _create().json()["id"]
    with patch.object(llm.llm_client, "_call", AsyncMock(return_value=(FLASHCARD_REPLY, META))) as call:
        r = client.post(f"/api/v1/plans/{plan_id}/today")
        assert r.status_code == 200
        again = client.post(f"/api/v1/plans/{plan_id}/today")
    assert again.status_code == 409 and call.await_count == 1  # second click spends nothing
    data = r.json()
    assert data["plan"]["covered_sections"] == 2 and data["plan"]["done_today"] is True
    prompt = "\n".join(m["content"] for m in call.call_args.args[0])
    assert "d1 part 0" in prompt and "d1 part 1" in prompt and "d1 part 2" not in prompt
    card = docs["flashcards"].find_one({"exam_id": plan_id, "citations.0": {"$exists": True}})
    assert card["cap_day"] == _day(10) and card["citations"][0]["doc_id"] == "d1"
    assert usage.used_today("user_a", "flashcards") == 1
    assert data["plan"]["due_today"] == 2


def test_failed_generation_releases_the_day(docs):
    plan_id = _create().json()["id"]
    with patch.object(llm.llm_client, "_call", AsyncMock(return_value=("not json", META))):
        assert client.post(f"/api/v1/plans/{plan_id}/today").status_code == 502
    plan = client.get("/api/v1/plans").json()["plans"][0]
    assert plan["done_today"] is False and plan["covered_sections"] == 0


def test_cursor_walks_into_the_next_document(docs):
    from apps.plans.service import _next_chunks
    chunks = _next_chunks(["d1", "d2"], 14, 3)
    assert [c["text"] for c in chunks] == ["d1 part 14", "d2 part 0", "d2 part 1"]


def test_plans_are_private_and_deletable(docs, as_user):
    plan_id = _create().json()["id"]
    as_user("user_b")
    assert client.get("/api/v1/plans").json()["plans"] == []
    assert client.post(f"/api/v1/plans/{plan_id}/today").status_code == 404
    assert client.delete(f"/api/v1/plans/{plan_id}").status_code == 404
    as_user("user_a")
    assert client.delete(f"/api/v1/plans/{plan_id}").status_code == 200
    assert client.get("/api/v1/plans").json()["plans"] == []
