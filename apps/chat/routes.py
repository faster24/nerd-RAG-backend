from typing import Optional


from fastapi import APIRouter, Depends, HTTPException, Query, status
from apps.chat.llm import LLMError, claude_installed, llm_client
from core.auth_dependencies import require_admin
from core.settings import settings
from apps.chat.schemas import (
    ChatSessionCreateRequest,
    ChatSessionResponse,
    ChatSessionListResponse,
    ChatMessageCreateRequest,
    ChatMessageResponse,
    ChatMessageListResponse,
)
from apps.chat.service import ChatSessionNotFound, chat_service
from apps.usage import service as usage
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/chat", tags=["Chat"])


def _session_not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found")


@router.post(
    "/sessions",
    response_model=ChatSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a chat session",
)
async def create_session(
    payload: Optional[ChatSessionCreateRequest] = None,
    user_data: dict = Depends(current_workspace),
):
    payload = payload or ChatSessionCreateRequest()
    session = await chat_service.create_session(user_data["uid"], payload.title, payload.message, user_data["workspace_id"])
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
    user_data: dict = Depends(current_workspace),
):
    sessions, next_cursor, total = await chat_service.list_sessions(user_data["uid"], limit, cursor, user_data["workspace_id"])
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
        usage.remember_timezone(user_data["uid"], payload.tz)
        message = await chat_service.send_message(session_id, user_data["uid"], payload.content)
        return ChatMessageResponse(**message)
    except ChatSessionNotFound:
        raise _session_not_found()
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Error sending chat message: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate a response")


@router.get("/llm/providers", summary="Show the AI mode and whether Claude Code is installed (admin)")
async def list_providers(user_data: dict = Depends(require_admin)):
    return {"mode": settings.llm_mode, "claude_installed": claude_installed()}


@router.post("/llm/test", summary="Send a tiny prompt to check the AI is reachable (admin)")
async def test_provider(user_data: dict = Depends(require_admin)):
    try:
        reply = await llm_client.complete(
            [{"role": "user", "content": "Reply with exactly: OK"}], user_id=user_data["uid"], task="chat", timeout=60
        )
    except LLMError as e:
        return {"ok": False, "message": e.message}
    return {"ok": True, "message": reply.content[:200]}
