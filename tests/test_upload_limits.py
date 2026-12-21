import io
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from apps.documents import routes
from apps.documents.service import document_service
from apps.usage import service as usage
from manage import app

client = TestClient(app)


@pytest.fixture
def uploads(test_db, as_user):
    """A student whose uploads skip text extraction and embedding, with documents stored in test_db."""
    test_db["users"].insert_one({"uid": "s1", "email": "s1@x.com", "role": "student"})
    as_user("s1")
    with patch.object(document_service, "db", test_db), \
         patch("apps.documents.routes.extract_text", lambda content, t: "some notes"), \
         patch("apps.documents.routes.chunk_text", lambda text, **k: ["some notes"]), \
         patch("apps.documents.routes.embed_texts", lambda chunks: [[0.0]]), \
         patch.object(document_service, "save_chunks", AsyncMock()), \
         patch.object(document_service, "get_document", AsyncMock(return_value=None)):
        yield test_db


def _upload(**data):
    return client.post("/api/v1/documents/upload", files={"file": ("n.txt", io.BytesIO(b"hello"), "text/plain")}, data=data)


@pytest.mark.asyncio
async def test_oversized_file_stops_reading_past_the_limit(monkeypatch):
    monkeypatch.setattr("core.settings.settings.max_file_size_mb", 1)
    reads = []

    class Big:
        async def read(self, n):
            reads.append(n)
            return b"x" * n  # endless stream

    with pytest.raises(Exception) as e:
        await routes.read_limited(Big())
    assert e.value.status_code == 413
    assert len(reads) == 2  # stopped right after passing 1 MB, not at the end of the stream


def test_document_cap_returns_409(uploads, monkeypatch):
    monkeypatch.setattr("core.settings.settings.max_documents_per_user", 1)
    uploads["metadata"].insert_one({"id": "d1", "user_id": "s1"})
    r = _upload()
    assert r.status_code == 409 and "up to 1 documents" in r.json()["detail"]


def test_daily_upload_limit_returns_429(uploads, monkeypatch):
    monkeypatch.setattr("core.settings.settings.max_uploads_per_day", 1)
    usage.record("s1", "upload", mode="upload", counted=True)
    r = _upload()
    assert r.status_code == 429 and "uploads" in r.json()["detail"]


def test_successful_upload_is_counted(uploads):
    _upload()
    assert usage.used_today("s1", "upload") == 1


def test_chunking_params_only_for_admins(uploads, as_user):
    seen = []
    with patch.object(document_service, "create_document_metadata",
                      AsyncMock(side_effect=lambda **k: seen.append(k) or (_ for _ in ()).throw(RuntimeError("stop")))):
        with pytest.raises(RuntimeError):
            _upload(chunk_size=50, chunk_overlap=0)
        as_user("s1", role="admin")
        with pytest.raises(RuntimeError):
            _upload(chunk_size=50, chunk_overlap=0)
    from core.settings import settings
    assert seen[0]["chunk_size"] == settings.chunk_size
    assert seen[1]["chunk_size"] == 50


def test_question_bank_upload_is_admin_only(as_user):
    as_user("s1", role="student")
    files = {"file": ("q.json", io.BytesIO(b"[]"), "application/json")}
    assert client.post("/api/v1/documents/questions/upload", files=files).status_code == 403
