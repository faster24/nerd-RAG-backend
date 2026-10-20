import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from apps.chat.llm import LLMError, LLMReply, OpenRouterClient
from apps.chat.service import chat_service
from core.middleware import verify_token
from core.settings import settings
from manage import app

client = TestClient(app)

SAMPLE_HIT = Document(
    page_content="What is the pH of a neutral solution?",
    metadata={
        "subject": "Chemistry",
        "topic_path": ["Chemistry", "Acids and Bases"],
        "exam_source": "IGCSE 2023",
        "content": {
            "question_stem": "What is the pH of a neutral solution at 25 degrees Celsius?",
            "options": [{"id": "A", "text": "0"}, {"id": "B", "text": "7"}],
            "correct_option_id": "B",
            "explanation": "A neutral solution has a pH of 7 at 25 degrees Celsius.",
        },
    },
)


# --- OpenRouter client ---------------------------------------------------------

def _mock_openrouter(handler):
    """Route the client's httpx calls to `handler` instead of the network."""
    real_client = httpx.AsyncClient
    return patch(
        "apps.chat.llm.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )


@pytest.fixture
def openrouter_key():
    with patch.object(settings, "openrouter_api_key", "test-key"):
        yield


@pytest.mark.asyncio
async def test_client_sends_expected_request_and_parses_reply(openrouter_key):
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["authorization"]
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant",
            "content": "pH 7",
            "reasoning_details": [{"type": "reasoning.text", "text": "thinking"}],
        }}]})

    with _mock_openrouter(handler):
        reply = await OpenRouterClient().complete([{"role": "user", "content": "hi"}])

    assert reply.content == "pH 7"
    assert reply.reasoning_details == [{"type": "reasoning.text", "text": "thinking"}]
    assert captured["url"] == f"{settings.openrouter_base_url}/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    assert captured["body"]["model"] == settings.openrouter_model
    assert captured["body"]["reasoning"] == {"enabled": True}


@pytest.mark.parametrize("status_code,expected", [
    (429, 429),  # usage limit is passed through
    (401, 503),  # bad key must not look like an expired login to the frontend
    (402, 503),
    (500, 503),
    (400, 502),
])
@pytest.mark.asyncio
async def test_client_maps_http_errors(openrouter_key, status_code, expected):
    with _mock_openrouter(lambda request: httpx.Response(status_code, json={"error": {"message": "x"}})):
        with pytest.raises(LLMError) as exc:
            await OpenRouterClient().complete([{"role": "user", "content": "hi"}])
    assert exc.value.status_code == expected


@pytest.mark.asyncio
async def test_client_handles_error_inside_200_body(openrouter_key):
    body = {"error": {"code": 429, "message": "Rate limit exceeded"}}
    with _mock_openrouter(lambda request: httpx.Response(200, json=body)):
        with pytest.raises(LLMError) as exc:
            await OpenRouterClient().complete([{"role": "user", "content": "hi"}])
    assert exc.value.status_code == 429


@pytest.mark.asyncio
async def test_client_handles_empty_choices(openrouter_key):
    with _mock_openrouter(lambda request: httpx.Response(200, json={"choices": []})):
        with pytest.raises(LLMError) as exc:
            await OpenRouterClient().complete([{"role": "user", "content": "hi"}])
    assert exc.value.status_code == 502


@pytest.mark.asyncio
async def test_client_timeout_becomes_503(openrouter_key):
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    with _mock_openrouter(handler):
        with pytest.raises(LLMError) as exc:
            await OpenRouterClient().complete([{"role": "user", "content": "hi"}])
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_complete_json_uses_longer_generation_timeout(openrouter_key):
    seen = {}

    def handler(request):
        seen["timeout"] = request.extensions["timeout"]["read"]
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    with _mock_openrouter(handler):
        assert await OpenRouterClient().complete_json([{"role": "user", "content": "hi"}]) == {"ok": True}
        assert seen["timeout"] == settings.llm_generation_timeout_seconds
        await OpenRouterClient().complete([{"role": "user", "content": "hi"}])
        assert seen["timeout"] == settings.llm_timeout_seconds


@pytest.mark.asyncio
async def test_client_without_key_does_not_call_network():
    def handler(request):
        raise AssertionError("network should not be called")

    with patch.object(settings, "openrouter_api_key", ""), _mock_openrouter(handler):
        with pytest.raises(LLMError) as exc:
            await OpenRouterClient().complete([{"role": "user", "content": "hi"}])
    assert exc.value.status_code == 503


# --- Message building ----------------------------------------------------------

def test_build_messages_includes_context_history_and_reasoning():
    history = [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer", "reasoning_details": [{"text": "r1"}]},
        {"role": "system", "content": "ignored"},
        {"role": "user", "content": None},
    ]
    messages = chat_service.build_messages("follow up", "Question: pH?", history)

    assert messages[0]["role"] == "system"
    assert "Question: pH?" in messages[0]["content"]
    assert messages[1:] == [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer", "reasoning_details": [{"text": "r1"}]},
        {"role": "user", "content": "follow up"},
    ]


def test_build_messages_without_context():
    messages = chat_service.build_messages("hello", "", [])
    assert "No related material found." in messages[0]["content"]


# --- Session endpoints (local MongoDB, throwaway database) ---------------------

@pytest.fixture
def chat_db():
    mongo = MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=2000)
    try:
        mongo.admin.command("ping")
    except PyMongoError:
        pytest.skip("MongoDB is not reachable")

    db = mongo["rag_dashboard_test"]
    with patch("apps.chat.service.get_database", lambda: db):
        chat_service.ensure_indexes()
        yield db
    mongo.drop_database("rag_dashboard_test")
    mongo.close()


@pytest.fixture
def as_user():
    def login(uid):
        app.dependency_overrides[verify_token] = lambda: {"uid": uid, "role": "student"}
    yield login
    app.dependency_overrides = {}


@pytest.fixture
def fake_llm():
    with patch.object(chat_service, "search_questions", AsyncMock(return_value=[(SAMPLE_HIT, 0.9)])), \
         patch.object(chat_service, "search_user_notes", AsyncMock(return_value=[])), \
         patch("apps.chat.service.llm_client.complete", new_callable=AsyncMock) as complete:
        complete.return_value = LLMReply(content="The pH is 7.", reasoning_details=[{"text": "r1"}])
        yield complete


def test_session_endpoints_require_auth(chat_db):
    assert client.post("/api/v1/chat/sessions").status_code == 401
    assert client.get("/api/v1/chat/sessions/x/messages").status_code == 401


def test_create_session_without_body(chat_db, as_user):
    as_user("user_a")
    response = client.post("/api/v1/chat/sessions")
    assert response.status_code == 201
    data = response.json()
    assert data["user_id"] == "user_a"
    assert data["title"] == "New chat"
    assert data["created_at"].endswith(("Z", "+00:00"))  # timezone-aware UTC


def test_send_message_stores_both_turns_and_hides_reasoning(chat_db, as_user, fake_llm):
    as_user("user_a")
    session_id = client.post("/api/v1/chat/sessions", json={}).json()["id"]

    response = client.post(f"/api/v1/chat/sessions/{session_id}/messages", json={"content": "What is neutral pH?"})
    assert response.status_code == 200
    reply = response.json()
    assert reply["role"] == "assistant"
    assert reply["content"] == "The pH is 7."
    assert reply["sources"][0]["subject"] == "Chemistry"
    assert "reasoning_details" not in reply

    listing = client.get(f"/api/v1/chat/sessions/{session_id}/messages").json()
    assert listing["total"] == 2
    assert [m["role"] for m in listing["messages"]] == ["user", "assistant"]
    assert all("reasoning_details" not in m for m in listing["messages"])

    # Default title is replaced by the first message
    session = client.get("/api/v1/chat/sessions").json()["sessions"][0]
    assert session["title"] == "What is neutral pH?"


def test_follow_up_replays_history_with_reasoning(chat_db, as_user, fake_llm):
    as_user("user_a")
    session_id = client.post("/api/v1/chat/sessions", json={"title": "pH"}).json()["id"]
    client.post(f"/api/v1/chat/sessions/{session_id}/messages", json={"content": "What is neutral pH?"})
    client.post(f"/api/v1/chat/sessions/{session_id}/messages", json={"content": "Are you sure?"})

    sent = fake_llm.call_args_list[1].args[0]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[2]["reasoning_details"] == [{"text": "r1"}]
    assert sent[3]["content"] == "Are you sure?"


def test_llm_failure_stores_nothing(chat_db, as_user, fake_llm):
    as_user("user_a")
    session_id = client.post("/api/v1/chat/sessions", json={}).json()["id"]
    fake_llm.side_effect = LLMError("limit reached", 429)

    response = client.post(f"/api/v1/chat/sessions/{session_id}/messages", json={"content": "hi"})
    assert response.status_code == 429
    assert response.json()["detail"] == "limit reached"
    assert client.get(f"/api/v1/chat/sessions/{session_id}/messages").json()["total"] == 0


def test_other_users_session_is_not_found(chat_db, as_user, fake_llm):
    as_user("user_a")
    session_id = client.post("/api/v1/chat/sessions", json={}).json()["id"]

    as_user("user_b")
    assert client.get(f"/api/v1/chat/sessions/{session_id}/messages").status_code == 404
    assert client.post(f"/api/v1/chat/sessions/{session_id}/messages", json={"content": "hi"}).status_code == 404
    assert client.get("/api/v1/chat/sessions").json()["total"] == 0
    fake_llm.assert_not_called()


def test_delete_session_removes_messages(chat_db, as_user, fake_llm):
    as_user("user_a")
    session_id = client.post("/api/v1/chat/sessions", json={}).json()["id"]
    client.post(f"/api/v1/chat/sessions/{session_id}/messages", json={"content": "hi"})

    as_user("user_b")
    assert client.delete(f"/api/v1/chat/sessions/{session_id}").status_code == 404

    as_user("user_a")
    assert client.delete(f"/api/v1/chat/sessions/{session_id}").status_code == 200
    assert client.get(f"/api/v1/chat/sessions/{session_id}/messages").status_code == 404
    assert chat_db["chat_messages"].count_documents({"session_id": session_id}) == 0
    assert client.delete(f"/api/v1/chat/sessions/{session_id}").status_code == 404


def test_message_pagination(chat_db, as_user, fake_llm):
    as_user("user_a")
    session_id = client.post("/api/v1/chat/sessions", json={}).json()["id"]
    for i in range(3):
        client.post(f"/api/v1/chat/sessions/{session_id}/messages", json={"content": f"q{i}"})

    page1 = client.get(f"/api/v1/chat/sessions/{session_id}/messages", params={"limit": 4}).json()
    assert page1["total"] == 6
    assert [m["content"] for m in page1["messages"] if m["role"] == "user"] == ["q1", "q2"]
    assert page1["next_cursor"]

    page2 = client.get(
        f"/api/v1/chat/sessions/{session_id}/messages",
        params={"limit": 4, "cursor": page1["next_cursor"]},
    ).json()
    assert [m["content"] for m in page2["messages"]] == ["q0", "The pH is 7."]
    assert page2["next_cursor"] is None


def test_stateless_chat_endpoint(fake_llm):
    response = client.post("/api/v1/chat", json={"message": "What is neutral pH?"})
    assert response.status_code == 200
    assert response.json()["answer"] == "The pH is 7."
