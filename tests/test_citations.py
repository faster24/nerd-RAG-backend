"""Pages on chunks, and file + page + position on every citation."""
import io
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from langchain_core.documents import Document

from apps.documents.service import document_service
from apps.retrieval.service import retrieval_service
from manage import app
from tests.test_upload_limits import uploads  # noqa: F401 (fixture)

client = TestClient(app)


def test_pdf_is_chunked_per_page_and_pages_are_saved(uploads):
    saved = {}

    async def save(doc_id, user_id, chunks, embeddings, pages=None, *, workspace_id):
        saved.update(chunks=chunks, pages=pages)

    with patch("apps.documents.routes.extract_pdf_pages", lambda content: ["page one text", "", "page three text"]), \
         patch("apps.documents.routes.chunk_text", lambda text, **k: [text] if text else []), \
         patch.object(document_service, "save_chunks", save):
        # The fixture's get_document returns None, so the response is a 500 after saving; the save is what matters
        client.post("/api/v1/documents/upload", files={"file": ("n.pdf", io.BytesIO(b"%PDF"), "application/pdf")})
    assert saved == {"chunks": ["page one text", "page three text"], "pages": [1, 3]}


def test_text_files_have_no_pages(uploads):
    saved = {}

    async def save(doc_id, user_id, chunks, embeddings, pages=None, *, workspace_id):
        saved["pages"] = pages

    with patch.object(document_service, "save_chunks", save):
        client.post("/api/v1/documents/upload", files={"file": ("n.txt", io.BytesIO(b"hello"), "text/plain")})
    assert saved["pages"] == [None]


@pytest.mark.asyncio
async def test_note_citations_carry_file_page_and_position():
    hit = Document(page_content="Mitochondria make ATP.", id="c1",
                   metadata={"document_id": "d1", "chunk_index": 4, "page": 14})
    with patch.object(retrieval_service, "search_user_chunks", AsyncMock(return_value=[(hit, 0.9)])), \
         patch.object(retrieval_service, "search_questions", AsyncMock(return_value=[])), \
         patch.object(document_service, "get_filenames", lambda ids: {"d1": "Biology.pdf"}):
        bundle = await retrieval_service.gather_sources("u1", "atp", workspace_id="ws1")
    assert bundle.citations["S1"] == {"chunk_id": "c1", "doc_id": "d1", "quote": "Mitochondria make ATP.",
                                      "filename": "Biology.pdf", "page": 14, "chunk_index": 4}


def test_chunks_endpoint_returns_pages_without_embeddings(uploads):
    uploads["metadata"].insert_one({"id": "d1", "user_id": "s1", "filename": "B.pdf", "file_type": "pdf", "file_size": 1,
                                    "chunks_count": 1, "status": "completed"})
    uploads["chunks"].insert_one({"document_id": "d1", "chunk_index": 0, "text": "hi", "page": 2, "embedding": [0.1] * 384})
    from apps.documents.schemas import DocumentMetadata
    meta = DocumentMetadata(id="d1", user_id="s1", filename="B.pdf", file_type="pdf", file_size=1, chunks_count=1,
                            status="completed", created_at="2026-01-01T00:00:00")
    with patch.object(document_service, "collection", uploads["chunks"]), \
         patch.object(document_service, "get_document", AsyncMock(return_value=meta)):
        chunk = client.get("/api/v1/documents/d1/chunks").json()["chunks"][0]
    assert chunk["page"] == 2 and chunk["embedding"] is None
