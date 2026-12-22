from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from apps.notebook import service as notebook
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token

# Routes for one page find it by owner, never by the X-Workspace-Id header: after a workspace switch the
# header already names the new workspace when the old page's last autosave arrives, and that save must land.
router = APIRouter(prefix="/api/v1/notebook/pages", tags=["Notebook"])


class PageCreateRequest(BaseModel):
    title: str = Field(default="", max_length=notebook.MAX_TITLE)
    content: Optional[dict] = None
    parent_id: Optional[str] = None


class PageContentRequest(BaseModel):
    title: str = Field(max_length=notebook.MAX_TITLE)
    content: dict
    base_version: int


class PageUpdateRequest(BaseModel):
    icon: Optional[str] = Field(default=None, max_length=16)
    cover: Optional[str] = None
    pinned: bool = False
    parent_id: Optional[str] = None


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except notebook.NotebookError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.get("", summary="Pages in this workspace, newest first, without their content")
async def list_pages(q: Optional[str] = Query(default=None, max_length=100), trashed: bool = False,
                     user: dict = Depends(current_workspace)):
    return {"pages": notebook.list_pages(user["uid"], user["workspace_id"], q, trashed)}


@router.post("", summary="Create a page")
async def create_page(payload: PageCreateRequest, user: dict = Depends(current_workspace)):
    page = _run(notebook.create, user["uid"], user["workspace_id"], payload.title, payload.content, payload.parent_id)
    return JSONResponse(page, status_code=status.HTTP_201_CREATED)


@router.get("/{page_id}", summary="One page with its content")
async def get_page(page_id: str, user: dict = Depends(verify_token)):
    # JSONResponse directly: FastAPI's own encoder recurses in Python and fails on deeply nested lists
    return JSONResponse(_run(notebook.get, user["uid"], page_id))


@router.put("/{page_id}/content", summary="Save title and content; 409 if the page changed since base_version")
async def save_page(page_id: str, payload: PageContentRequest, user: dict = Depends(verify_token)):
    return _run(notebook.save_content, user["uid"], page_id, payload.title, payload.content, payload.base_version)


@router.patch("/{page_id}", summary="Change icon, cover, pin or parent (parent_id null moves it to the top level)")
async def update_page(page_id: str, payload: PageUpdateRequest, user: dict = Depends(verify_token)):
    return _run(notebook.update_meta, user["uid"], page_id, payload.model_dump(exclude_unset=True))


@router.delete("/{page_id}", summary="Move a page to Trash; its subpages move up one level")
async def trash_page(page_id: str, user: dict = Depends(verify_token)):
    _run(notebook.trash, user["uid"], page_id)
    return {"trashed": page_id}


@router.post("/{page_id}/restore", summary="Take a page out of Trash")
async def restore_page(page_id: str, user: dict = Depends(verify_token)):
    return _run(notebook.restore, user["uid"], page_id)


@router.delete("/{page_id}/permanent", summary="Permanently delete a page that is in Trash")
async def delete_page(page_id: str, user: dict = Depends(verify_token)):
    _run(notebook.delete_forever, user["uid"], page_id)
    return {"deleted": page_id}
