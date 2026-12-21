from fastapi import APIRouter, Depends

from apps.usage import service as usage
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/usage", tags=["Usage"])


@router.get("/today", summary="What the current user has used and may still use today")
async def usage_today(user_data: dict = Depends(verify_token)):
    uid = user_data["uid"]
    return {task: {"used": usage.used_today(uid, task), "limit": usage.limit_for(task)} for task in usage.TASKS}
