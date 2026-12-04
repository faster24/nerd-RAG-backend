from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from apps.progress.service import CosmeticLocked, progress_service
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/progress", tags=["Progress"])


class EquipRequest(BaseModel):
    # Only the slots sent are changed; null takes an optional item off
    model_config = ConfigDict(extra="forbid")
    robe: Optional[str] = None
    weapon: Optional[str] = None
    head: Optional[str] = None
    frame: Optional[str] = None
    aura: Optional[str] = None


@router.get("", summary="Cultivation progress",
            description="Realm, Qi, streak, today's sect missions, badges and cosmetics, all derived from the XP ledger.")
async def get_progress(tz: Optional[str] = Query(None, description="IANA timezone, e.g. Asia/Yangon"),
                       user_data: dict = Depends(verify_token)):
    return progress_service.snapshot(user_data["uid"], tz)


@router.patch("/equipped", summary="Equip cosmetics")
async def equip(payload: EquipRequest, tz: Optional[str] = Query(None), user_data: dict = Depends(verify_token)):
    try:
        return progress_service.equip(user_data["uid"], payload.model_dump(exclude_unset=True), tz)
    except CosmeticLocked as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
