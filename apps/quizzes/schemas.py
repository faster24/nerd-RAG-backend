from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

Difficulty = Literal["easy", "medium", "hard"]


class QuizCitation(BaseModel):
    chunk_id: str
    doc_id: Optional[str] = None
    quote: Optional[str] = None
    # Where it came from, for "file.pdf, p. 14" and opening the passage; None for the question bank
    filename: Optional[str] = None
    page: Optional[int] = None
    chunk_index: Optional[int] = None


class QuizOption(BaseModel):
    id: str
    text: str


class QuizQuestion(BaseModel):
    """A question as shown while taking the quiz: no answer or explanation."""
    id: str
    question: str
    options: List[QuizOption]


class QuizGenerateRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=200)
    subject: Optional[str] = Field(default=None, max_length=100)
    difficulty: Difficulty = "medium"
    num_questions: int = Field(default=5, ge=1, le=20)
    # Notebook text the questions must be about
    text: str = Field(default="", max_length=8000)
    # Browser IANA timezone, so daily missions and streaks follow the learner's calendar day
    tz: Optional[str] = Field(default=None, max_length=64)


class QuizAnotherRequest(BaseModel):
    tz: Optional[str] = Field(default=None, max_length=64)


class QuizSummary(BaseModel):
    id: str
    title: str
    topic: str
    subject: Optional[str] = None
    difficulty: Difficulty
    num_questions: int
    created_at: datetime
    attempts_count: int = 0
    best_score: Optional[float] = None
    last_score: Optional[float] = None


class QuizDetail(QuizSummary):
    questions: List[QuizQuestion]


class QuizListResponse(BaseModel):
    quizzes: List[QuizSummary]
    total: int


class QuizAttemptRequest(BaseModel):
    # question_id -> selected option id
    answers: Dict[str, str]
    # Browser IANA timezone, so daily missions and streaks follow the learner's calendar day
    tz: Optional[str] = Field(default=None, max_length=64)


class QuestionResult(BaseModel):
    question_id: str
    question: str
    options: List[QuizOption]
    selected_option_id: Optional[str] = None
    correct_option_id: str
    is_correct: bool
    explanation: str
    citations: List[QuizCitation]


class QuizAttemptResponse(BaseModel):
    attempt_id: str
    quiz_id: str
    score: int
    total: int
    percentage: float
    results: List[QuestionResult]
    created_at: datetime
    # What this attempt changed in the learner's cultivation (Qi, breakthrough, badges, missions)
    progress: Optional[dict] = None
