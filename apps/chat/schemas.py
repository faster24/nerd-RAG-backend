from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str
    history: Optional[List[dict]] = None


class ChatSource(BaseModel):
    subject: str
    topic_path: List[str]
    content: str
    # Set for the student's own notes, so the source can show its page and open the passage
    doc_id: Optional[str] = None
    filename: Optional[str] = None
    page: Optional[int] = None
    chunk_index: Optional[int] = None


class ChatResponse(BaseModel):
    answer: str
    sources: List[ChatSource]


class ChatSessionCreateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    message: Optional[str] = None


class ChatSessionResponse(BaseModel):
    id: str
    user_id: str
    title: str
    created_at: datetime
    updated_at: datetime


class ChatSessionListResponse(BaseModel):
    sessions: List[ChatSessionResponse]
    next_cursor: Optional[str] = None
    total: int


class ChatMessageCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    # Browser IANA timezone: stored once on the user, so daily limits follow their calendar day
    tz: Optional[str] = Field(default=None, max_length=64)


class ChatMessageResponse(BaseModel):
    id: str
    session_id: str
    role: Literal["user", "assistant", "system"]
    content: str
    sources: Optional[List[ChatSource]] = None
    created_at: datetime


class ChatMessageListResponse(BaseModel):
    messages: List[ChatMessageResponse]
    next_cursor: Optional[str] = None
    total: int
