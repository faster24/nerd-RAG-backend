import logging

from fastapi import APIRouter, Depends, HTTPException, Query

from apps.chat.llm import LLMError
from apps.flashcards.schemas import (
    Flashcard,
    FlashcardGenerateRequest,
    FlashcardGenerateResponse,
    FlashcardListResponse,
)
from apps.flashcards.service import flashcard_service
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
    user_data: dict = Depends(verify_token),
):
    try:
        cards = await flashcard_service.generate(
            user_data["uid"],
            payload.genre.strip(),
            (payload.topic or "").strip() or None,
            (payload.goal or "").strip() or None,
            (payload.mode or "").strip() or None,
        )
        return FlashcardGenerateResponse(cards=[Flashcard(**c) for c in cards])
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Flashcard generation failed: {e}")
        raise HTTPException(status_code=500, detail="Flashcard generation failed")


@router.get(
    "",
    response_model=FlashcardListResponse,
    summary="List saved flashcards",
    description="List the current user's generated flashcards, newest first.",
)
async def list_flashcards(
    limit: int = Query(50, ge=1, le=200),
    user_data: dict = Depends(verify_token),
):
    cards, total = await flashcard_service.list_cards(user_data["uid"], limit)
    return FlashcardListResponse(cards=[Flashcard(**c) for c in cards], total=total)
