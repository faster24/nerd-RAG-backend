from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing_extensions import Annotated

from apps.chat.llm import LLMError
from apps.notebook import ai, threads
from apps.notebook.routes import _run
from apps.notebook.service import NotebookError
from apps.usage import service as usage
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/notebook", tags=["Notebook"])

Id = Annotated[str, Field(max_length=100)]


class _AiRequest(BaseModel):
    # The page's text comes from the browser because its latest typing may not be saved yet
    selected: str = Field(default="", max_length=8000)
    block_ids: List[Id] = Field(default=[], max_length=200)
    message: str = Field(default="", max_length=4000)
    favorite_ids: List[Id] = Field(default=[], max_length=ai.MAX_FAVORITES)
    # Browser IANA timezone, as in chat: daily limits follow the student's calendar day
    tz: Optional[str] = Field(default=None, max_length=64)


class ThreadStartRequest(_AiRequest):
    action: Literal[ai.ACTIONS]
    focus: str = Field(default="", max_length=8000)
    nearby: str = Field(default="", max_length=4000)
    language: str = Field(default="", max_length=40)


class ThreadMessageRequest(_AiRequest):
    suggest: bool = False


class SuggestionStatusRequest(BaseModel):
    status: Literal["accepted", "dismissed"]


async def _ask(user: dict, payload: _AiRequest, fn, *args) -> dict:
    try:
        usage.remember_timezone(user["uid"], payload.tz)
        return await fn(user["uid"], *args, **payload.model_dump(exclude={"tz", "action"}))
    except (NotebookError, LLMError) as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.get("/pages/{page_id}/threads", summary="A page's AI conversations, latest first, without their messages")
async def list_threads(page_id: str, user: dict = Depends(verify_token)):
    return {"threads": _run(threads.list_for, user["uid"], page_id)}


@router.post("/pages/{page_id}/threads", summary="Ask AI about a page; suggestions are returned, never applied")
async def start_thread(page_id: str, payload: ThreadStartRequest, user: dict = Depends(verify_token)):
    return await _ask(user, payload, ai.start, page_id, payload.action)


@router.get("/threads/{thread_id}", summary="One conversation with its messages")
async def get_thread(thread_id: str, user: dict = Depends(verify_token)):
    return threads.detail(_run(threads.owned, user["uid"], thread_id))


@router.post("/threads/{thread_id}/messages", summary="Continue a conversation, or ask for another suggestion")
async def send_message(thread_id: str, payload: ThreadMessageRequest, user: dict = Depends(verify_token)):
    return await _ask(user, payload, ai.follow_up, thread_id)


@router.patch("/threads/{thread_id}/messages/{message_id}", summary="Record that a suggestion was accepted or dismissed")
async def set_suggestion_status(thread_id: str, message_id: str, payload: SuggestionStatusRequest, user: dict = Depends(verify_token)):
    _run(threads.set_status, user["uid"], thread_id, message_id, payload.status)
    return {"status": payload.status}


@router.delete("/threads/{thread_id}", summary="Delete a conversation")
async def delete_thread(thread_id: str, user: dict = Depends(verify_token)):
    _run(threads.delete, user["uid"], thread_id)
    return {"deleted": thread_id}
