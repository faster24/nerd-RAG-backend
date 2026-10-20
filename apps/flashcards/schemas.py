from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field


class FlashcardCitation(BaseModel):
    chunk_id: str
    doc_id: Optional[str] = None
    quote: Optional[str] = None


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


class FlashcardGenerateRequest(BaseModel):
    # Sent by the frontend but ignored: the owner always comes from the access token
    user_id: Optional[str] = None
    genre: str = Field(min_length=1, max_length=100)
    topic: Optional[str] = Field(default=None, max_length=200)
    goal: Optional[str] = Field(default=None, max_length=500)
    mode: Optional[str] = Field(default=None, max_length=50)


class FlashcardGenerateResponse(BaseModel):
    cards: List[Flashcard]


class FlashcardListResponse(BaseModel):
    cards: List[Flashcard]
    total: int
