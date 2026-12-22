from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from apps.chat.llm import LLMError
from apps.flashcards.schemas import Flashcard
from apps.plans import service as plans
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/plans", tags=["Exam plans"])


class PlanCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    exam_date: str = Field(min_length=10, max_length=10, description="YYYY-MM-DD")
    doc_ids: List[str] = Field(min_length=1, max_length=20)


def _fail(e: plans.PlanError):
    raise HTTPException(status_code=e.status_code, detail=e.message)


@router.get("", summary="Your exam plans with today's share")
async def list_plans(user_data: dict = Depends(current_workspace)):
    return {"plans": plans.list_for(user_data["uid"], user_data["workspace_id"])}


@router.post("", status_code=status.HTTP_201_CREATED, summary="Create an exam plan")
async def create_plan(payload: PlanCreateRequest, user_data: dict = Depends(current_workspace)):
    try:
        return plans.create(user_data["uid"], payload.name, payload.exam_date, payload.doc_ids, user_data["workspace_id"])
    except plans.PlanError as e:
        _fail(e)


@router.delete("/{plan_id}", summary="Delete an exam plan (its cards stay in review)")
async def delete_plan(plan_id: str, user_data: dict = Depends(verify_token)):
    if not plans.delete(user_data["uid"], plan_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam plan not found.")
    return {"deleted": plan_id}


@router.post("/{plan_id}/today", summary="Make today's flashcards from this plan's share (uses one daily flashcard set)")
async def make_todays_cards(plan_id: str, user_data: dict = Depends(verify_token)):
    try:
        result = await plans.make_todays_cards(user_data["uid"], plan_id)
        return {"plan": result["plan"], "cards": [Flashcard(**c) for c in result["cards"]]}
    except plans.PlanError as e:
        _fail(e)
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
