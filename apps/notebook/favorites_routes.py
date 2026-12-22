from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from apps.notebook import favorites
from apps.notebook.routes import _run
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token

# Saving takes only an id: the server copies the text itself, into the workspace the original belongs to
router = APIRouter(prefix="/api/v1/notebook/favorites", tags=["Notebook"])


class ChatFavoriteRequest(BaseModel):
    message_id: str = Field(max_length=100)


class PassageFavoriteRequest(BaseModel):
    doc_id: str = Field(max_length=100)
    chunk_index: int = Field(ge=0, le=1_000_000)


@router.get("", summary="Favorites in this workspace, newest first, with a preview of their text")
async def list_favorites(q: Optional[str] = Query(default=None, max_length=100), user: dict = Depends(current_workspace)):
    return {"favorites": favorites.list_favorites(user["uid"], user["workspace_id"], q)}


@router.post("/chat", summary="Save a chat answer with its question and sources")
async def save_chat(payload: ChatFavoriteRequest, user: dict = Depends(verify_token)):
    return _run(favorites.save_chat, user["uid"], payload.message_id)


@router.post("/passage", summary="Save a passage from one of your documents")
async def save_passage(payload: PassageFavoriteRequest, user: dict = Depends(verify_token)):
    return _run(favorites.save_passage, user["uid"], payload.doc_id, payload.chunk_index)


@router.get("/{favorite_id}", summary="One favorite with its full text")
async def get_favorite(favorite_id: str, user: dict = Depends(verify_token)):
    return _run(favorites.get, user["uid"], favorite_id)


@router.delete("/{favorite_id}", summary="Delete a favorite (copies already in pages stay)")
async def delete_favorite(favorite_id: str, user: dict = Depends(verify_token)):
    _run(favorites.delete, user["uid"], favorite_id)
    return {"deleted": favorite_id}
