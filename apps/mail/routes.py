from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from apps.chat.llm import LLMError
from apps.integrations.google import IntegrationError
from apps.mail import assistant, findings
from apps.usage import service as usage
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/mail", tags=["Mail"])


def _zone(value: str) -> str:
    try:
        ZoneInfo(value)
    except Exception:
        raise ValueError("Unknown time zone.")
    return value


class _Zoned(BaseModel):
    # Browser IANA timezone: "today" and daily limits follow the student's calendar day
    tz: str = Field(max_length=64)
    _known = field_validator("tz")(_zone)


class CheckRequest(_Zoned):
    force: bool = False


class AskRequest(_Zoned):
    text: str = Field(max_length=2000)


class FindingChange(BaseModel):
    in_calendar: Optional[bool] = None
    dismissed: Optional[bool] = None


class MailText(BaseModel):
    subject: str = Field(max_length=assistant.SUBJECT_CHARS)
    body: str = Field(max_length=assistant.BODY_CHARS)


async def _run(work):
    try:
        return await work
    except (IntegrationError, LLMError) as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


def _now(fn, *args):
    try:
        return fn(*args)
    except IntegrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.post("/check", summary="Look for important events in new mail; call again while `more` is true")
async def check(payload: CheckRequest, user: dict = Depends(verify_token)):
    usage.remember_timezone(user["uid"], payload.tz)
    return await _run(findings.check(user["uid"], payload.tz, payload.force))


@router.get("/findings", summary="Upcoming events found in your mail")
async def list_findings(tz: str = Query(max_length=64), user: dict = Depends(verify_token)):
    try:
        _zone(tz)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"findings": findings.list_open(user["uid"], tz)}


@router.patch("/findings/{finding_id}", status_code=204, summary="Mark as in the calendar, or dismiss")
async def change_finding(finding_id: str, payload: FindingChange, user: dict = Depends(verify_token)):
    _now(findings.update, user["uid"], finding_id, payload.model_dump(exclude_none=True))


@router.post("/findings/{finding_id}/knowledge-base", status_code=204, summary="Save to this workspace's knowledge base")
async def save_finding(finding_id: str, user: dict = Depends(current_workspace)):
    await _run(findings.save_to_knowledge_base(user["uid"], finding_id, user["workspace_id"], user.get("role")))


@router.post("/ask", summary="Ask AI about your mail; replies wait for your approval")
async def ask(payload: AskRequest, user: dict = Depends(verify_token)):
    usage.remember_timezone(user["uid"], payload.tz)
    return await _run(assistant.ask(user["uid"], payload.text, payload.tz))


@router.get("/actions", summary="What was done lately, and replies that are waiting")
async def list_actions(user: dict = Depends(verify_token)):
    return {"actions": assistant.list_recent(user["uid"])}


@router.post("/actions/{action_id}/undo", summary="Undo archiving, labels and read marks")
async def undo(action_id: str, user: dict = Depends(verify_token)):
    return await _run(assistant.undo(user["uid"], action_id))


@router.post("/replies/{action_id}/send", summary="Send this text; the address is the one you were shown")
async def send(action_id: str, payload: MailText, user: dict = Depends(verify_token)):
    return await _run(assistant.send(user["uid"], action_id, payload.subject, payload.body))


@router.post("/replies/{action_id}/draft", summary="Save this text to Gmail's drafts")
async def save_draft(action_id: str, payload: MailText, user: dict = Depends(verify_token)):
    return await _run(assistant.save_draft(user["uid"], action_id, payload.subject, payload.body))


@router.post("/replies/{action_id}/discard", summary="Throw a waiting reply away")
async def discard(action_id: str, user: dict = Depends(verify_token)):
    return _now(assistant.discard, user["uid"], action_id)
