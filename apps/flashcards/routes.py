import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status

from apps.chat.llm import LLMError
from apps.usage import service as usage
from apps.flashcards.schemas import (
    FlashcardDueResponse,
    Flashcard,
    FlashcardGenerateRequest,
    FlashcardGenerateResponse,
    FlashcardListResponse,
    FlashcardReviewRequest,
    FlashcardReviewResponse,
)
from apps.flashcards.service import FlashcardNotFound, flashcard_service
from apps.progress.service import progress_service
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/flashcards", tags=["Flashcards"])


@router.post(
    "/generate",
    response_model=FlashcardGenerateResponse,
    summary="Generate flashcards",
    description="Generate study flashcards grounded in the user's uploaded documents and the question bank.",
)
async def generate_flashcards(
    payload: FlashcardGenerateRequest,
    user_data: dict = Depends(current_workspace),
):
    try:
        usage.remember_timezone(user_data["uid"], payload.tz)
        cards = await flashcard_service.generate(
            user_data["uid"],
            payload.genre.strip(),
            (payload.topic or "").strip() or None,
            (payload.goal or "").strip() or None,
            (payload.mode or "").strip() or None,
            workspace_id=user_data["workspace_id"],
        )
        topic = (payload.topic or "").strip() or payload.genre.strip()
        progress_service.record_manual(user_data["uid"], f"flashcards:{cards[0]['card_id']}", topic, payload.tz)
        return FlashcardGenerateResponse(cards=[Flashcard(**c) for c in cards])
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Flashcard generation failed: {e}")
        raise HTTPException(status_code=500, detail="Flashcard generation failed")


@router.get(
    "/due",
    response_model=FlashcardDueResponse,
    summary="Cards due for review today",
    description="The current user's cards due today or earlier, oldest first, with the total due count.",
)
async def due_flashcards(
    limit: int = Query(50, ge=1, le=200),
    user_data: dict = Depends(current_workspace),
):
    cards, total = await flashcard_service.due_cards(user_data["uid"], limit, user_data["workspace_id"])
    return FlashcardDueResponse(cards=[Flashcard(**c) for c in cards], due_total=total)


@router.get(
    "",
    response_model=FlashcardListResponse,
    summary="List saved flashcards",
    description="List the current user's generated flashcards, newest first.",
)
async def list_flashcards(
    limit: int = Query(50, ge=1, le=200),
    user_data: dict = Depends(current_workspace),
):
    cards, total = await flashcard_service.list_cards(user_data["uid"], limit, user_data["workspace_id"])
    return FlashcardListResponse(cards=[Flashcard(**c) for c in cards], total=total)


@router.post(
    "/{card_id}/review",
    response_model=FlashcardReviewResponse,
    summary="Rate a flashcard",
    description="Record a Know/Again self-rating after revealing the answer. Pays meditation Qi (capped per day).",
)
async def review_flashcard(card_id: str, payload: FlashcardReviewRequest, user_data: dict = Depends(verify_token)):
    try:
        return FlashcardReviewResponse(**await flashcard_service.review(user_data["uid"], card_id, payload.result, payload.tz))
    except FlashcardNotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flashcard not found")
