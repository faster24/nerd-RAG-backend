import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status

from apps.chat.llm import LLMError
from apps.usage import service as usage
from apps.flashcards.schemas import (
    FlashcardAnotherRequest,
    FlashcardDueResponse,
    Flashcard,
    FlashcardGenerateRequest,
    FlashcardGenerateResponse,
    FlashcardListResponse,
    FlashcardReviewRequest,
    FlashcardReviewResponse,
)
from apps.flashcards.service import MAX_CARD_COUNT, FlashcardNotFound, flashcard_service
from apps.progress.service import progress_service
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/flashcards", tags=["Flashcards"])


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flashcard not found")


async def _create(user_id: str, tz, making) -> FlashcardGenerateResponse:
    try:
        usage.remember_timezone(user_id, tz)
        cards = await making
        progress_service.record_manual(user_id, f"flashcards:{cards[0]['card_id']}", cards[0]["topic"] or cards[0]["genre"], tz)
        return FlashcardGenerateResponse(cards=[Flashcard(**c) for c in cards])
    except FlashcardNotFound:
        raise _not_found()
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Flashcard generation failed: {e}")
        raise HTTPException(status_code=500, detail="Flashcard generation failed")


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
    return await _create(user_data["uid"], payload.tz, flashcard_service.generate(
        user_data["uid"],
        payload.genre.strip(),
        (payload.topic or "").strip() or None,
        (payload.goal or "").strip() or None,
        (payload.mode or "").strip() or None,
        workspace_id=user_data["workspace_id"],
        notes=payload.text.strip(),
    ))


@router.post("/another", response_model=FlashcardGenerateResponse, summary="Make a new set of cards on the same material")
async def another_set(payload: FlashcardAnotherRequest, user_data: dict = Depends(verify_token)):
    return await _create(user_data["uid"], payload.tz, flashcard_service.another(user_data["uid"], payload.card_ids))


@router.get("/set", response_model=FlashcardGenerateResponse, summary="Cards by ID, in the order asked")
async def flashcard_set(ids: str = Query(max_length=600), user_data: dict = Depends(verify_token)):
    card_ids = ids.split(",")
    if len(card_ids) > MAX_CARD_COUNT:
        raise HTTPException(status_code=422, detail=f"Ask for up to {MAX_CARD_COUNT} cards at a time.")
    return FlashcardGenerateResponse(cards=[Flashcard(**c) for c in flashcard_service.cards_by_id(user_data["uid"], card_ids)])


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
        raise _not_found()
