from fastapi import APIRouter, HTTPException, status, Depends, UploadFile, File, Form
from fastapi.responses import JSONResponse
from typing import List, Optional
from pydantic import BaseModel
from apps.documents.service import document_service
from apps.documents.service import validate_file_size, validate_file_type, extract_text, extract_pdf_pages, chunk_text, embed_texts
from apps.documents.schemas import (
    DocumentResponse,
    DocumentListResponse,
    DocumentChunksResponse,
    DocumentChunk,
    BatchUploadResponse,
    UploadError,
    HealthCheckResponse,
    DocumentStatus,
    DocumentType,
    Question,
    QuestionUploadResponse,
)
from apps.workspaces import service as workspaces
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token
from core.auth_dependencies import require_admin
from core.settings import settings
from apps.chat.llm import LLMError
from apps.usage import service as usage
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/documents", tags=["Documents"])


class EmptyDocumentError(Exception):
    message = "No readable text found in this file. Scanned PDFs (images of text) aren't supported yet."


class ChunkingConfig(BaseModel):
    chunk_size: Optional[int] = settings.chunk_size
    chunk_overlap: Optional[int] = settings.chunk_overlap


_READ_CHUNK = 1024 * 1024


async def read_limited(file: UploadFile) -> bytes:
    """Read in chunks and stop as soon as the file passes the size limit, so an oversized
    upload is never loaded into memory whole."""
    parts, size = [], 0
    while chunk := await file.read(_READ_CHUNK):
        size += len(chunk)
        if not validate_file_size(size):
            raise HTTPException(
                status_code=413,  # constant name differs across Starlette versions
                detail=f"File size exceeds maximum allowed size of {settings.max_file_size_mb}MB"
            )
        parts.append(chunk)
    return b"".join(parts)


def check_upload_allowed(user_id: str, role: Optional[str]) -> None:
    """Disabled accounts, the stored-documents cap and the daily upload limit (admins skip the limits)."""
    try:
        usage.check_allowed(user_id, "upload")
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    if role != "admin" and document_service.count_user_documents(user_id) >= settings.max_documents_per_user:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You can keep up to {settings.max_documents_per_user} documents. Delete one to upload another.",
        )


def _chunking_for(user_data: dict, chunk_size: int, chunk_overlap: int) -> Optional[ChunkingConfig]:
    # Only admins may tune chunking; tiny chunks from anyone else would mean a flood of embeddings
    if user_data.get("role") != "admin":
        return None
    return ChunkingConfig(chunk_size=chunk_size, chunk_overlap=chunk_overlap)


async def index_pages(doc_id: str, user_id: str, pages: List[tuple], chunk_size: int, chunk_overlap: int, *,
                      workspace_id: str) -> int:
    """Chunk, embed and save (page number, text) pairs. Returns the number of chunks."""
    # PDFs are chunked page by page so every chunk can cite its page; chunks never span pages
    chunks, chunk_pages = [], []
    for page_number, text in pages:
        for chunk in chunk_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap):
            chunks.append(chunk)
            chunk_pages.append(page_number)
    if chunks:
        await document_service.save_chunks(doc_id, user_id, chunks, embed_texts(chunks), pages=chunk_pages,
                                           workspace_id=workspace_id)
    return len(chunks)


async def process_document(
    user_id: str,
    file: UploadFile,
    config: Optional[ChunkingConfig] = None,
    role: Optional[str] = None,
    *,
    workspace_id: str,
) -> DocumentResponse:
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename is required"
        )

    check_upload_allowed(user_id, role)
    file_content = await read_limited(file)
    file_size = len(file_content)

    is_valid_type, file_type = validate_file_type(file.filename)
    if not is_valid_type or not file_type:
        allowed_types = ["pdf", "text", "md"]
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid file type. Allowed types: {', '.join(allowed_types)}"
        )

    chunk_size = config.chunk_size if config and config.chunk_size else settings.chunk_size
    chunk_overlap = config.chunk_overlap if config and config.chunk_overlap else settings.chunk_overlap

    metadata = await document_service.create_document_metadata(
        user_id=user_id,
        filename=file.filename,
        file_type=file_type,
        file_size=file_size,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        workspace_id=workspace_id,
    )
    
    try:
        await document_service.update_document_status(
            metadata.id,
            DocumentStatus.PROCESSING
        )
        
        if file_type == DocumentType.PDF:
            pages = list(enumerate(extract_pdf_pages(file_content), 1))
        else:
            pages = [(None, extract_text(file_content, file_type))]
        if not any(text.strip() for _, text in pages):
            raise EmptyDocumentError()

        chunks_count = await index_pages(metadata.id, user_id, pages, chunk_size, chunk_overlap, workspace_id=workspace_id)

        await document_service.update_document_status(
            metadata.id,
            DocumentStatus.COMPLETED,
            chunks_count=chunks_count
        )
        usage.record(user_id, "upload", mode="upload", counted=True)
        
        final_metadata = await document_service.get_document(metadata.id)
        
        if final_metadata is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to retrieve document metadata after processing"
            )
        
        return DocumentResponse(
            id=metadata.id,
            message="Document uploaded and processed successfully",
            document=final_metadata
        )
    
    except EmptyDocumentError:
        await document_service.update_document_status(
            metadata.id,
            DocumentStatus.FAILED,
            error_message=EmptyDocumentError.message,
        )
        raise HTTPException(
            status_code=422,  # constant name differs across Starlette versions
            detail=EmptyDocumentError.message,
        )
    except Exception as e:
        logger.error(f"Error processing document: {e}")
        await document_service.update_document_status(
            metadata.id,
            DocumentStatus.FAILED,
            error_message=str(e)
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to process document: {str(e)}"
        )


@router.post(
    "/upload",
    response_model=DocumentResponse,
    summary="Upload a document",
    description="Upload a PDF, text, or markdown file. The document will be processed, chunked, and embedded."
)
async def upload_document(
    file: UploadFile = File(...),
    chunk_size: int = Form(settings.chunk_size),
    chunk_overlap: int = Form(settings.chunk_overlap),
    user_data: dict = Depends(current_workspace)
):
    user_id = user_data["uid"]
    return await process_document(user_id, file, _chunking_for(user_data, chunk_size, chunk_overlap), user_data.get("role"),
                                  workspace_id=user_data["workspace_id"])


@router.post(
    "/upload/batch",
    response_model=BatchUploadResponse,
    summary="Upload multiple documents",
    description="Upload multiple PDF, text, or markdown files at once."
)
async def upload_documents_batch(
    files: List[UploadFile] = File(...),
    chunk_size: int = Form(settings.chunk_size),
    chunk_overlap: int = Form(settings.chunk_overlap),
    user_data: dict = Depends(current_workspace)
):
    user_id = user_data["uid"]
    config = _chunking_for(user_data, chunk_size, chunk_overlap)
    
    successful = []
    failed = []
    
    for file in files:
        try:
            result = await process_document(user_id, file, config, user_data.get("role"),
                                            workspace_id=user_data["workspace_id"])
            successful.append(result)
        except HTTPException as e:
            failed.append(UploadError(filename=file.filename or "unknown", error=e.detail))
        except Exception as e:
            failed.append(UploadError(filename=file.filename or "unknown", error=str(e)))
    
    return BatchUploadResponse(successful=successful, failed=failed)


@router.get(
    "",
    response_model=DocumentListResponse,
    summary="List user documents",
    description="Get a list of all documents uploaded by the current user."
)
async def list_documents(
    user_data: dict = Depends(current_workspace)
):
    user_id = user_data["uid"]
    documents = await document_service.get_user_documents(user_id, user_data["workspace_id"])
    return DocumentListResponse(documents=documents, total=len(documents))


@router.get(
    "/{document_id}",
    response_model=DocumentResponse,
    summary="Get document metadata",
    description="Get metadata for a specific document."
)
async def get_document(
    document_id: str,
    user_data: dict = Depends(verify_token)
):
    user_id = user_data["uid"]
    document = await document_service.get_document(document_id)
    
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found"
        )
    
    if document.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to this document"
        )
    
    return DocumentResponse(
        id=document.id,
        message="Document retrieved successfully",
        document=document
    )


@router.get(
    "/{document_id}/chunks",
    response_model=DocumentChunksResponse,
    summary="Get document chunks",
    description="Get a document's chunks with their page numbers; embeddings only when asked for."
)
async def get_document_chunks(
    document_id: str,
    embeddings: bool = False,
    user_data: dict = Depends(verify_token)
):
    user_id = user_data["uid"]
    document = await document_service.get_document(document_id)
    
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found"
        )
    
    if document.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to this document"
        )
    
    chunks = await document_service.get_document_chunks(document_id, with_embeddings=embeddings)
    
    return DocumentChunksResponse(
        document_id=document_id,
        chunks=chunks,
        total=len(chunks)
    )


class DocumentMoveRequest(BaseModel):
    workspace_id: str


@router.post("/{document_id}/move", summary="Move a document and its chunks to another of your workspaces")
async def move_document(document_id: str, payload: DocumentMoveRequest, user_data: dict = Depends(verify_token)):
    user_id = user_data["uid"]
    target = workspaces.get_owned(user_id, payload.workspace_id)
    if not target or target.get("archived"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found.")
    moved = document_service.db.metadata.update_one(
        {"id": document_id, "user_id": user_id}, {"$set": {"workspace_id": target["id"]}})
    if moved.matched_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    # Chats, cards and quizzes made from it stay put; their citations still open it by id
    document_service.collection.update_many({"document_id": document_id}, {"$set": {"workspace_id": target["id"]}})
    return {"id": document_id, "workspace_id": target["id"]}


@router.delete(
    "/{document_id}",
    summary="Delete a document",
    description="Delete a document and all its chunks from the system."
)
async def delete_document(
    document_id: str,
    user_data: dict = Depends(verify_token)
):
    user_id = user_data["uid"]
    document = await document_service.get_document(document_id)
    
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found"
        )
    
    if document.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to this document"
        )
    
    success = await document_service.delete_document(document_id, user_id)
    
    if not success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete document"
        )
    
    return {"message": "Document deleted successfully"}


@router.get(
    "/health/check",
    response_model=HealthCheckResponse,
    summary="Health check",
    description="Check if Redis, MongoDB and embedding model are available."
)
async def health_check():
    from core.redis import check_redis_connection
    from apps.documents.service import document_service
    
    redis_connected = check_redis_connection()
    
    mongodb_connected = False
    try:
        document_service.mongo_client.admin.command('ping')
        mongodb_connected = True
    except Exception:
        mongodb_connected = False
    
    embedding_model_loaded = False
    try:
        from apps.documents.service import get_embedding_model
        get_embedding_model()
        embedding_model_loaded = True
    except Exception:
        embedding_model_loaded = False
    
    return HealthCheckResponse(
        redis_connected=redis_connected,
        mongodb_connected=mongodb_connected,
        embedding_model_loaded=embedding_model_loaded
    )


@router.post(
    "/questions/upload",
    response_model=QuestionUploadResponse,
    summary="Upload questions from JSON",
    description="Upload a JSON file containing a list of questions to be embedded and inserted into the shared questions collection. Admin only."
)
async def upload_questions_json(
    file: UploadFile = File(...),
    # Admin only: the bank is shared by every user's chat and quizzes
    user_data: dict = Depends(require_admin)
):
    if not file.filename.endswith(".json"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only JSON files are supported"
        )
    
    try:
        import json
        content = await file.read()
        data = json.loads(content)
        
        if not isinstance(data, list):
            raise ValueError("JSON content must be a list of questions")
            
        # Validate questions using Pydantic
        questions = [Question(**q).model_dump() for q in data]
        
        inserted_count = await document_service.add_questions(questions)
        
        return QuestionUploadResponse(
            message="Questions uploaded and embedded successfully",
            inserted_count=inserted_count
        )
        
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON format"
        )
    except Exception as e:
        logger.error(f"Error uploading questions: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to process questions: {str(e)}"
        )
