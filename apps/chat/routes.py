from typing import Literal, Optional

from pydantic import BaseModel

from fastapi import APIRouter, Depends, HTTPException, Query, status
from apps.chat.llm import PROVIDERS, LLMError, installed, llm_client, provider_for, resolve
from apps.chat.schemas import (
    ChatRequest,
    ChatResponse,
    ChatSessionCreateRequest,
    ChatSessionResponse,
    ChatSessionListResponse,
    ChatMessageCreateRequest,
    ChatMessageResponse,
    ChatMessageListResponse,
)
from apps.chat.service import ChatSessionNotFound, chat_service
from core.middleware import verify_token
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/chat", tags=["Chat"])


def _session_not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found")


@router.post("", response_model=ChatResponse)
async def chat(request: ChatRequest):
    try:
        answer, sources = await chat_service.get_chat_response(request.message, request.history)
        return ChatResponse(answer=answer, sources=sources)
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Error in chat endpoint: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate a response")


@router.post(
    "/sessions",
    response_model=ChatSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a chat session",
)
async def create_session(
    payload: Optional[ChatSessionCreateRequest] = None,
    user_data: dict = Depends(verify_token),
):
    payload = payload or ChatSessionCreateRequest()
    session = await chat_service.create_session(user_data["uid"], payload.title, payload.message)
    return ChatSessionResponse(**session)


@router.get(
    "/sessions",
    response_model=ChatSessionListResponse,
    summary="List chat sessions",
    description="List the current user's chat sessions, most recently active first.",
)
async def list_sessions(
    limit: int = Query(20, ge=1, le=100),
    cursor: Optional[str] = None,
    user_data: dict = Depends(verify_token),
):
    sessions, next_cursor, total = await chat_service.list_sessions(user_data["uid"], limit, cursor)
    return ChatSessionListResponse(sessions=sessions, next_cursor=next_cursor, total=total)


@router.get(
    "/sessions/{session_id}/messages",
    response_model=ChatMessageListResponse,
    summary="List session messages",
    description="Return the latest messages in a session (older than `cursor` if given), oldest first.",
)
async def list_session_messages(
    session_id: str,
    limit: int = Query(50, ge=1, le=200),
    cursor: Optional[str] = None,
    user_data: dict = Depends(verify_token),
):
    try:
        messages, next_cursor, total = await chat_service.list_messages(
            session_id, user_data["uid"], limit, cursor
        )
    except ChatSessionNotFound:
        raise _session_not_found()
    return ChatMessageListResponse(messages=messages, next_cursor=next_cursor, total=total)


@router.delete(
    "/sessions/{session_id}",
    summary="Delete a chat session",
    description="Delete a session and all of its messages.",
)
async def delete_session(session_id: str, user_data: dict = Depends(verify_token)):
    try:
        await chat_service.delete_session(session_id, user_data["uid"])
    except ChatSessionNotFound:
        raise _session_not_found()
    return {"message": "Chat session deleted"}


@router.post(
    "/sessions/{session_id}/messages",
    response_model=ChatMessageResponse,
    summary="Send a message",
    description="Send a message to the AI tutor and return its reply. Both turns are saved to the session.",
)
async def send_session_message(
    session_id: str,
    payload: ChatMessageCreateRequest,
    user_data: dict = Depends(verify_token),
):
    try:
        message = await chat_service.send_message(session_id, user_data["uid"], payload.content)
        return ChatMessageResponse(**message)
    except ChatSessionNotFound:
        raise _session_not_found()
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Error sending chat message: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate a response")


class ProviderTestRequest(BaseModel):
    provider: Literal["claude", "codex", "gemini"]


@router.get("/llm/providers", summary="List AI CLIs installed on this machine")
async def list_providers(user_data: dict = Depends(verify_token)):
    available = installed()
    try:
        active = resolve(provider_for(user_data["uid"]))
    except LLMError:
        active = None
    return {"providers": [{"id": p, "installed": p in available} for p in PROVIDERS], "active": active}


@router.post("/llm/test", summary="Send a tiny prompt to check an AI CLI is logged in")
async def test_provider(payload: ProviderTestRequest, user_data: dict = Depends(verify_token)):
    if payload.provider not in installed():
        return {"ok": False, "message": f"{payload.provider} is not installed on this machine."}
    try:
        reply = await llm_client.complete(
            [{"role": "user", "content": "Reply with exactly: OK"}], payload.provider, timeout=60
        )
    except LLMError as e:
        return {"ok": False, "message": e.message}
    return {"ok": True, "message": reply.content[:200]}
