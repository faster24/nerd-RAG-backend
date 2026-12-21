"""Beta admin: today's AI spend and pause switch, invite codes, and per-user usage with blocking."""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from apps.invites import service as invites
from apps.usage import service as usage
from core.auth_dependencies import require_admin
from core.mongo import get_database
from core.settings import settings

router = APIRouter(prefix="/api/v1/admin", tags=["Admin"], dependencies=[Depends(require_admin)])


class PauseRequest(BaseModel):
    paused: bool


class InviteCreateRequest(BaseModel):
    code: Optional[str] = Field(default=None, max_length=40)
    max_uses: int = Field(ge=1, le=10000)
    expires_at: Optional[datetime] = None


@router.get("/overview", summary="Today's AI spend, active users and pause state")
async def overview():
    active = get_database()["ai_usage"].distinct("user_id", {"utc_day": usage.utc_day()})
    return {"spend_today": round(usage.spend_today_utc(), 4), "cap": settings.ai_daily_spend_cap_usd,
            "active_users_today": len(active), "paused": usage.is_paused()}


@router.post("/pause", summary="Pause or resume AI for everyone")
async def pause(payload: PauseRequest):
    usage.set_paused(payload.paused)
    return {"paused": payload.paused}


@router.get("/invites", summary="List invite codes")
async def list_invites():
    return {"invites": invites.list_all()}


@router.post("/invites", status_code=status.HTTP_201_CREATED, summary="Create an invite code")
async def create_invite(payload: InviteCreateRequest, admin: dict = Depends(require_admin)):
    try:
        return invites.create(payload.max_uses, admin["uid"], payload.code, payload.expires_at)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@router.post("/invites/{code}/disable", summary="Stop new sign-ups with a code")
async def disable_invite(code: str):
    if not invites.disable(code):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invite code not found")
    return {"code": invites.normalize(code), "disabled": True}


@router.get("/users", summary="Every user's usage and spend over the last 7 days, heaviest spend first")
async def users():
    db = get_database()
    since = datetime.now(timezone.utc) - timedelta(days=7)
    totals = {row["_id"]: row for row in db["ai_usage"].aggregate([
        {"$match": {"created_at": {"$gte": since}}},
        {"$group": {
            "_id": "$user_id",
            "spend": {"$sum": "$cost_usd"},
            "messages": {"$sum": {"$cond": [{"$and": ["$counted", {"$eq": ["$task", "chat"]}]}, 1, 0]}},
            "sets": {"$sum": {"$cond": [{"$and": ["$counted", {"$in": ["$task", ["flashcards", "quizzes"]]}]}, 1, 0]}},
            "uploads": {"$sum": {"$cond": [{"$and": ["$counted", {"$eq": ["$task", "upload"]}]}, 1, 0]}},
        }},
    ])}
    rows = []
    for u in db["users"].find({}, {"uid": 1, "email": 1, "display_name": 1, "role": 1, "invite_code": 1, "disabled": 1}):
        t = totals.get(u["uid"], {})
        rows.append({
            "uid": u["uid"], "email": u["email"], "display_name": u.get("display_name"), "role": u.get("role"),
            "invite_code": u.get("invite_code"), "blocked": bool(u.get("disabled")),
            "messages": t.get("messages", 0), "sets": t.get("sets", 0), "uploads": t.get("uploads", 0),
            "spend": round(t.get("spend", 0.0), 4),
        })
    rows.sort(key=lambda r: r["spend"], reverse=True)
    return {"users": rows}


def _set_blocked(uid: str, blocked: bool, admin: dict) -> dict:
    if uid == admin["uid"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You can't block your own account.")
    update = {"$set": {"disabled": blocked}}
    if blocked:
        update["$inc"] = {"token_version": 1}  # end every live session now
    if get_database()["users"].update_one({"uid": uid}, update).matched_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return {"uid": uid, "blocked": blocked}


@router.post("/users/{uid}/block", summary="Block a user from signing in and using the app")
async def block(uid: str, admin: dict = Depends(require_admin)):
    return _set_blocked(uid, True, admin)


@router.post("/users/{uid}/unblock", summary="Unblock a user")
async def unblock(uid: str, admin: dict = Depends(require_admin)):
    return _set_blocked(uid, False, admin)
