from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from apps.integrations import service
from apps.integrations.google import IntegrationError
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/integrations", tags=["Integrations"])


class ConnectRequest(BaseModel):
    organise: bool = False


class CallbackRequest(BaseModel):
    state: str = Field(max_length=200)
    code: str = Field(max_length=2000)


class PermissionsRequest(BaseModel):
    find_events: Optional[bool] = None
    organise: Optional[bool] = None
    send: Optional[bool] = None


def _http(e: IntegrationError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=e.message)


@router.get("", summary="Services you can connect, and what they may do")
async def list_integrations(user: dict = Depends(verify_token)):
    return {"integrations": service.list_for(user["uid"])}


@router.post("/gmail/connect", summary="The Google address that asks for your permission")
async def connect(payload: ConnectRequest, user: dict = Depends(verify_token)):
    try:
        return {"url": service.start_connect(user["uid"], payload.organise)}
    except IntegrationError as e:
        raise _http(e)


@router.post("/gmail/callback", summary="Finish connecting, with what Google sent back")
async def callback(payload: CallbackRequest, user: dict = Depends(verify_token)):
    try:
        return await service.finish_connect(user["uid"], payload.state, payload.code)
    except IntegrationError as e:
        raise _http(e)


@router.patch("/gmail", summary="Change what StudyBuddy may do with your mail")
async def change_permissions(payload: PermissionsRequest, user: dict = Depends(verify_token)):
    try:
        return service.set_permissions(user["uid"], payload.model_dump(exclude_none=True))
    except IntegrationError as e:
        raise _http(e)


@router.delete("/gmail", summary="Disconnect Gmail and delete what was kept about it")
async def disconnect(user: dict = Depends(verify_token)):
    try:
        return {"revoked": await service.disconnect(user["uid"])}
    except IntegrationError as e:
        raise _http(e)
