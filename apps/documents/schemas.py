from pydantic import BaseModel, Field
from typing import List, Optional
from datetime import datetime
from enum import Enum


class DocumentType(str, Enum):
    PDF = "pdf"
    TEXT = "text"
    MARKDOWN = "md"


class DocumentStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class DocumentBase(BaseModel):
    filename: str
    file_type: DocumentType
    file_size: int
    chunk_size: int = 500
    chunk_overlap: int = 50


class DocumentCreate(DocumentBase):
    pass


class DocumentMetadata(BaseModel):
    id: str
    user_id: str
    filename: str
    file_type: DocumentType
    file_size: int
    chunks_count: int
    status: DocumentStatus
    created_at: datetime
    updated_at: Optional[datetime] = None
    error_message: Optional[str] = None
    workspace_id: Optional[str] = None


class DocumentResponse(BaseModel):
    id: str
    message: str
    document: DocumentMetadata


class DocumentListResponse(BaseModel):
    documents: List[DocumentMetadata]
    total: int


class DocumentChunk(BaseModel):
    document_id: str
    chunk_index: int
    content: str
    page: Optional[int] = None
    embedding: Optional[List[float]] = None


class DocumentChunksResponse(BaseModel):
    document_id: str
    chunks: List[DocumentChunk]
    total: int


class UploadError(BaseModel):
    filename: str
    error: str


class BatchUploadResponse(BaseModel):
    successful: List[DocumentResponse]
    failed: List[UploadError]


class HealthCheckResponse(BaseModel):
    redis_connected: bool
    mongodb_connected: bool
    embedding_model_loaded: bool
class QuestionOption(BaseModel):
    id: str
    text: str


class QuestionContent(BaseModel):
    question_stem: str
    options: List[QuestionOption]
    correct_option_id: str
    explanation: str
    flashcard_front: Optional[str] = None
    flashcard_back: Optional[str] = None


class Question(BaseModel):
    subject: str
    exam_source: str
    difficulty: str
    tags: List[str]
    topic_path: List[str]
    search_text: str
    content: QuestionContent
    embedding: Optional[List[float]] = None


class QuestionUploadResponse(BaseModel):
    message: str
    inserted_count: int
