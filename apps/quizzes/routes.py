import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status

from apps.chat.llm import LLMError
from apps.usage import service as usage
from apps.quizzes.schemas import (
    QuizAnotherRequest,
    QuizAttemptRequest,
    QuizAttemptResponse,
    QuizDetail,
    QuizGenerateRequest,
    QuizListResponse,
)
from apps.progress.service import progress_service
from apps.quizzes.service import QuizNotFound, quiz_service
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/quizzes", tags=["Quizzes"])


def _quiz_not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found")


async def _create(user_id: str, tz, making) -> QuizDetail:
    try:
        usage.remember_timezone(user_id, tz)
        quiz = await making
        progress_service.record_manual(user_id, f"quiz:{quiz['id']}", quiz["topic"], tz)
        return QuizDetail(**quiz)
    except QuizNotFound:
        raise _quiz_not_found()
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Quiz generation failed: {e}")
        raise HTTPException(status_code=500, detail="Quiz generation failed")


@router.post(
    "/generate",
    response_model=QuizDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a quiz",
    description="Generate a multiple-choice quiz grounded in the user's documents and the question bank. Answers are hidden until submitted.",
)
async def generate_quiz(payload: QuizGenerateRequest, user_data: dict = Depends(current_workspace)):
    return await _create(user_data["uid"], payload.tz, quiz_service.generate(
        user_data["uid"],
        payload.topic.strip(),
        (payload.subject or "").strip() or None,
        payload.difficulty,
        payload.num_questions,
        workspace_id=user_data["workspace_id"],
        notes=payload.text.strip(),
    ))


@router.post("/{quiz_id}/another", response_model=QuizDetail, status_code=status.HTTP_201_CREATED,
             summary="Make a new quiz with different questions on the same material")
async def another_quiz(quiz_id: str, payload: QuizAnotherRequest, user_data: dict = Depends(verify_token)):
    return await _create(user_data["uid"], payload.tz, quiz_service.another(user_data["uid"], quiz_id))


@router.get("", response_model=QuizListResponse, summary="List quizzes")
async def list_quizzes(limit: int = Query(50, ge=1, le=200), user_data: dict = Depends(current_workspace)):
    quizzes, total = await quiz_service.list_quizzes(user_data["uid"], limit, user_data["workspace_id"])
    return QuizListResponse(quizzes=quizzes, total=total)


@router.get("/{quiz_id}", response_model=QuizDetail, summary="Get a quiz to take")
async def get_quiz(quiz_id: str, user_data: dict = Depends(verify_token)):
    try:
        return QuizDetail(**await quiz_service.get_quiz(quiz_id, user_data["uid"]))
    except QuizNotFound:
        raise _quiz_not_found()


@router.post(
    "/{quiz_id}/attempts",
    response_model=QuizAttemptResponse,
    summary="Submit quiz answers",
    description="Score the submitted answers and return results with correct answers and explanations.",
)
async def submit_attempt(quiz_id: str, payload: QuizAttemptRequest, user_data: dict = Depends(verify_token)):
    try:
        return QuizAttemptResponse(
            **await quiz_service.submit_attempt(quiz_id, user_data["uid"], payload.answers, payload.tz)
        )
    except QuizNotFound:
        raise _quiz_not_found()


@router.delete("/{quiz_id}", summary="Delete a quiz")
async def delete_quiz(quiz_id: str, user_data: dict = Depends(verify_token)):
    try:
        await quiz_service.delete_quiz(quiz_id, user_data["uid"])
    except QuizNotFound:
        raise _quiz_not_found()
    return {"message": "Quiz deleted successfully"}
