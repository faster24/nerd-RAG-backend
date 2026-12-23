from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from apps.notebook.routes import _run
from apps.notebook.service import MAX_TITLE
from apps.obsidian import search, service, sync
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/obsidian", tags=["Obsidian"])


class CodeRequest(BaseModel):
    workspace_id: str = Field(max_length=100)


class TutorRequest(BaseModel):
    tutor: bool


class ConnectRequest(BaseModel):
    code: str = Field(max_length=200)
    vault: str = Field(max_length=200)
    folder: str = Field(default="", max_length=500)


class _Note(BaseModel):
    # Where the note is, from the linked folder and without ".md". No hash means a folder without a note of its own
    path: str = Field(min_length=1, max_length=1000)
    file_hash: Optional[str] = Field(default=None, max_length=64)
    title: str = Field(max_length=MAX_TITLE)
    parent_id: Optional[str] = Field(default=None, max_length=100)
    properties: Optional[str] = Field(default=None, max_length=50_000)


class NoteCreate(_Note):
    content: Optional[dict] = None
    read_only_reason: Optional[str] = Field(default=None, max_length=200)


class NoteWrite(NoteCreate):
    base_version: int


class NoteConfirm(_Note):
    version: int


class NoteTrash(BaseModel):
    base_version: int


class Problem(BaseModel):
    path: str = Field(max_length=1000)
    reason: str = Field(max_length=300)


class FinishRequest(BaseModel):
    problems: List[Problem] = Field(default=[], max_length=2000)


async def verify_device(authorization: str = Header(default="")) -> dict:
    """The plugin's own key. It opens only the routes below, and a student's login doesn't work on them."""
    link = service.by_key(authorization.removeprefix("Bearer ").strip())
    if not link:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="This folder is no longer linked to StudyBuddy.")
    return link


@router.get("/links", summary="Your linked Obsidian folders")
async def list_links(user: dict = Depends(verify_token)):
    return {"links": service.list_for(user["uid"])}


@router.post("/code", summary="A code for the plugin; works once, for 10 minutes")
async def new_code(payload: CodeRequest, user: dict = Depends(verify_token)):
    return {"code": _run(service.new_code, user["uid"], payload.workspace_id)}


@router.patch("/links/{link_id}", summary="Let the tutor use these notes, or not")
async def set_tutor(link_id: str, payload: TutorRequest, user: dict = Depends(verify_token)):
    return _run(service.set_tutor, user["uid"], link_id, payload.tutor)


@router.delete("/links/{link_id}", status_code=204, summary="Disconnect; notes and pages stay")
async def disconnect(link_id: str, user: dict = Depends(verify_token)):
    _run(service.disconnect, user["uid"], link_id)


@router.post("/device/connect", summary="Plugin: swap a code for a key")
async def connect(payload: ConnectRequest):
    return _run(service.connect, payload.code, payload.vault, payload.folder)


@router.delete("/device/link", status_code=204, summary="Plugin: disconnect; notes and pages stay")
async def disconnect_device(link: dict = Depends(verify_device)):
    service.disconnect(link["user_id"], link["id"])


@router.get("/device/state", summary="Plugin: every page and what it matched last time")
async def get_state(link: dict = Depends(verify_device)):
    return sync.state(link)


@router.get("/device/pages/{page_id}", summary="Plugin: one page with its content")
async def read_page(page_id: str, link: dict = Depends(verify_device)):
    # As in the notebook: FastAPI's encoder fails on deeply nested lists
    return JSONResponse(_run(sync.read, link, page_id))


@router.post("/device/pages", summary="Plugin: a page for a new note or folder")
async def create_page(payload: NoteCreate, link: dict = Depends(verify_device)):
    fields = payload.model_dump()
    return _run(sync.create, link, **{**fields, "properties": fields["properties"] or ""})


@router.put("/device/pages/{page_id}", summary="Plugin: the note changed or moved; 409 if the page has changed too")
async def write_page(page_id: str, payload: NoteWrite, link: dict = Depends(verify_device)):
    return _run(sync.write, link, page_id, **payload.model_dump())


@router.post("/device/pages/{page_id}/confirm", summary="Plugin: the file now matches this version")
async def confirm_page(page_id: str, payload: NoteConfirm, link: dict = Depends(verify_device)):
    return _run(sync.confirm, link, page_id, **payload.model_dump())


@router.post("/device/pages/{page_id}/trash", status_code=204, summary="Plugin: the note was deleted")
async def trash_page(page_id: str, payload: NoteTrash, link: dict = Depends(verify_device)):
    _run(sync.trash, link, page_id, payload.base_version)


@router.post("/device/pages/{page_id}/empty", summary="Plugin: the note was deleted but its folder stays")
async def empty_page(page_id: str, payload: NoteTrash, link: dict = Depends(verify_device)):
    return _run(sync.empty, link, page_id, payload.base_version)


@router.post("/device/pages/{page_id}/restore", summary="Plugin: the note of a trashed page was changed, so bring it back")
async def restore_page(page_id: str, link: dict = Depends(verify_device)):
    return _run(sync.restore, link, page_id)


@router.delete("/device/pages/{page_id}", status_code=204, summary="Plugin: stop tracking a page that is gone on both sides")
async def forget_page(page_id: str, link: dict = Depends(verify_device)):
    sync.forget(link, page_id)


@router.post("/device/finish", summary="Plugin: a sync is done. Call again while `more` is true")
async def finish(payload: FinishRequest, link: dict = Depends(verify_device)):
    service.finish(link, [p.model_dump() for p in payload.problems])
    return {"more": await search.update(link), "tutor": link["tutor"]}
