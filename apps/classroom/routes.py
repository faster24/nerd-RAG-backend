from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from apps.classroom import service
from apps.integrations.google import IntegrationError
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/classroom", tags=["Google Classroom"])


class SyncRequest(BaseModel):
    force: bool = False


@router.post("/sync", summary="Copy new homework and announcements from Google Classroom")
async def sync(payload: SyncRequest, user: dict = Depends(verify_token)):
    try:
        return await service.sync(user["uid"], payload.force)
    except IntegrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.get("/homework", summary="Homework from your classes, soonest due first")
async def list_homework(user: dict = Depends(verify_token)):
    return {"homework": service.homework(user["uid"])}


@router.get("/announcements", summary="Your teachers' posts from the last 30 days")
async def list_announcements(user: dict = Depends(verify_token)):
    return {"announcements": service.announcements(user["uid"])}
