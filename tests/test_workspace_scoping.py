"""A student's content in one workspace is invisible from another; the question bank is shared."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from apps.chat.llm import LLMReply
from apps.chat.service import chat_service
from apps.documents.service import document_service
from apps.retrieval.service import retrieval_service
from apps.workspaces import service as workspaces
from manage import app
from tests.test_learning import FLASHCARD_REPLY, _generate_quiz, fake_sources  # noqa: F401 (fixture)

client = TestClient(app)


@pytest.fixture
def two(test_db, as_user):
    workspaces.ensure_indexes()
    as_user("user_a")
    general = workspaces.get_default("user_a")["id"]
    bio = workspaces.create("user_a", "Biology")["id"]
    return {"db": test_db, "general": general, "bio": bio}


def _in(ws):
    return {"X-Workspace-Id": ws}


def _doc(db, doc_id, ws, user="user_a"):
    db.metadata.insert_one({"id": doc_id, "user_id": user, "workspace_id": ws, "filename": f"{doc_id}.pdf",
                            "file_type": "pdf", "file_size": 1, "chunks_count": 1, "status": "completed",
                            "created_at": datetime.now(timezone.utc).isoformat()})


def test_documents_are_listed_only_in_their_workspace(two):
    _doc(two["db"], "d_bio", two["bio"])
    _doc(two["db"], "d_gen", two["general"])
    assert [d["id"] for d in client.get("/api/v1/documents", headers=_in(two["bio"])).json()["documents"]] == ["d_bio"]
    assert [d["id"] for d in client.get("/api/v1/documents").json()["documents"]] == ["d_gen"]  # no header: General


def test_unknown_or_foreign_workspace_is_404(two, as_user):
    assert client.get("/api/v1/documents", headers=_in("ws_nope")).status_code == 404
    as_user("user_b")
    assert client.get("/api/v1/flashcards", headers=_in(two["bio"])).status_code == 404


def test_upload_stamps_the_workspace_on_metadata_and_chunks(two):
    saved = {}

    async def save(doc_id, user_id, chunks, embeddings, pages=None, *, workspace_id):
        saved["ws"] = workspace_id

    import io
    with patch("apps.documents.routes.check_upload_allowed"), patch("apps.documents.routes.usage.record"), \
         patch("apps.documents.routes.extract_text", lambda c, t: "notes"), \
         patch("apps.documents.routes.chunk_text", lambda text, **k: ["notes"]), \
         patch("apps.documents.routes.embed_texts", lambda chunks: [[0.0]]), \
         patch.object(document_service, "save_chunks", save):
        client.post("/api/v1/documents/upload", headers=_in(two["bio"]),
                    files={"file": ("n.txt", io.BytesIO(b"hi"), "text/plain")})
    assert saved["ws"] == two["bio"]
    assert two["db"].metadata.find_one({"filename": "n.txt"})["workspace_id"] == two["bio"]


@pytest.mark.asyncio
async def test_note_search_is_filtered_by_workspace_and_question_bank_is_not():
    seen = {}

    def search(query, k, pre_filter):
        seen["filter"] = pre_filter
        return []

    with patch.object(document_service.vector_store, "similarity_search_with_score", search), \
         patch.object(retrieval_service, "search_questions", AsyncMock(return_value=[])) as questions:
        await retrieval_service.gather_sources("user_a", "atp", workspace_id="ws_bio")
    assert seen["filter"] == {"$and": [{"user_id": {"$eq": "user_a"}}, {"workspace_id": {"$eq": "ws_bio"}}]}
    questions.assert_awaited_once()


def test_chat_lists_and_searches_within_its_workspace(two):
    sid = client.post("/api/v1/chat/sessions", headers=_in(two["bio"]), json={"title": "Cells"}).json()["id"]
    assert client.get("/api/v1/chat/sessions").json()["total"] == 0
    assert client.get("/api/v1/chat/sessions", headers=_in(two["bio"])).json()["total"] == 1
    with patch.object(chat_service, "search_user_notes", AsyncMock(return_value=[])) as notes, \
         patch.object(chat_service, "search_questions", AsyncMock(return_value=[])), \
         patch("apps.chat.service.llm_client.complete", AsyncMock(return_value=LLMReply(content="Hi"))):
        # Sent without a header: the chat still searches the workspace it was started in
        client.post(f"/api/v1/chat/sessions/{sid}/messages", json={"content": "what is ATP?"})
    assert notes.call_args.kwargs["workspace_id"] == two["bio"]


def test_flashcards_and_review_are_per_workspace(two, fake_sources):
    with patch("apps.chat.llm.llm_client.complete", AsyncMock(return_value=LLMReply(content=FLASHCARD_REPLY))):
        made = client.post("/api/v1/flashcards/generate", headers=_in(two["bio"]), json={"genre": "Bio"}).json()["cards"]
    assert made
    assert fake_sources.call_args.kwargs["workspace_id"] == two["bio"]
    assert client.get("/api/v1/flashcards", headers=_in(two["bio"])).json()["total"] == len(made)
    assert client.get("/api/v1/flashcards").json()["total"] == 0
    assert client.get("/api/v1/flashcards/due").json()["due_total"] == 0
    assert client.get("/api/v1/flashcards/due", headers=_in(two["bio"])).json()["due_total"] == len(made)


def test_quizzes_and_their_missed_cards_stay_in_their_workspace(two, fake_sources):
    quiz = _generate_quiz(headers=_in(two["bio"])).json()
    assert client.get("/api/v1/quizzes").json()["total"] == 0
    assert client.get("/api/v1/quizzes", headers=_in(two["bio"])).json()["total"] == 1
    client.post(f"/api/v1/quizzes/{quiz['id']}/attempts", json={"answers": {"q1": "B", "q2": "C"}})  # q2 missed
    assert client.get("/api/v1/flashcards/due", headers=_in(two["bio"])).json()["due_total"] == 1
    assert client.get("/api/v1/flashcards/due").json()["due_total"] == 0


def test_exam_plan_only_takes_documents_from_its_workspace(two):
    _doc(two["db"], "d_gen", two["general"])
    _doc(two["db"], "d_bio", two["bio"])
    body = {"name": "Final", "exam_date": "2099-01-01", "doc_ids": ["d_gen"]}
    assert client.post("/api/v1/plans", headers=_in(two["bio"]), json=body).status_code == 400
    ok = client.post("/api/v1/plans", headers=_in(two["bio"]), json={**body, "doc_ids": ["d_bio"]})
    assert ok.status_code == 201
    assert client.get("/api/v1/plans").json()["plans"] == []
    assert len(client.get("/api/v1/plans", headers=_in(two["bio"])).json()["plans"]) == 1


def test_records_from_before_workspaces_move_into_general_on_first_use(test_db, as_user):
    test_db["flashcards"].insert_one({"card_id": "old", "user_id": "user_old", "question": "Q", "answer": "A",
                                      "explanation": "", "concept_ids": [], "concept_tags": [], "citations": [],
                                      "created_at": datetime.now(timezone.utc)})
    test_db["flashcards"].insert_one({"card_id": "other", "user_id": "someone_else"})
    workspaces.ensure_indexes()
    as_user("user_old")
    assert client.get("/api/v1/flashcards").json()["total"] == 1
    assert "workspace_id" not in test_db["flashcards"].find_one({"card_id": "other"})
