from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class FlashcardCitation(BaseModel):
    chunk_id: str
    doc_id: Optional[str] = None
    quote: Optional[str] = None
    # Where it came from, for "file.pdf, p. 14" and opening the passage; None for the question bank
    filename: Optional[str] = None
    page: Optional[int] = None
    chunk_index: Optional[int] = None


class Flashcard(BaseModel):
    card_id: str
    user_id: str
    concept_ids: List[str]
    question: str
    answer: str
    explanation: str
    concept_tags: List[str]
    citations: List[FlashcardCitation]
    created_at: datetime
    # Spaced repetition: the student's local day this card is next due (None = due now)
    due_day: Optional[str] = None


class FlashcardGenerateRequest(BaseModel):
    # Sent by the frontend but ignored: the owner always comes from the access token
    user_id: Optional[str] = None
    genre: str = Field(min_length=1, max_length=100)
    topic: Optional[str] = Field(default=None, max_length=200)
    goal: Optional[str] = Field(default=None, max_length=500)
    mode: Optional[str] = Field(default=None, max_length=50)
    # Notebook text the cards must be about
    text: str = Field(default="", max_length=8000)
    # Browser IANA timezone, so daily missions and streaks follow the learner's calendar day
    tz: Optional[str] = Field(default=None, max_length=64)


class FlashcardAnotherRequest(BaseModel):
    card_ids: List[str] = Field(min_length=1, max_length=12)
    tz: Optional[str] = Field(default=None, max_length=64)


class FlashcardGenerateResponse(BaseModel):
    cards: List[Flashcard]


class FlashcardDueResponse(BaseModel):
    cards: List[Flashcard]
    due_total: int


class FlashcardListResponse(BaseModel):
    cards: List[Flashcard]
    total: int


class FlashcardReviewRequest(BaseModel):
    result: Literal["know", "again"]
    # Browser IANA timezone, so daily missions and streaks follow the learner's calendar day
    tz: Optional[str] = Field(default=None, max_length=64)


class FlashcardReviewResponse(BaseModel):
    card_id: str
    result: str
    review_count: int
    due_day: str
    progress: Optional[dict] = None
