from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from apps.workspaces import service as workspaces
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/workspaces", tags=["Workspaces"])


class WorkspaceCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    instructions: str = Field(default="", max_length=workspaces.MAX_INSTRUCTIONS)


class WorkspaceUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=60)
    instructions: Optional[str] = Field(default=None, max_length=workspaces.MAX_INSTRUCTIONS)
    archived: Optional[bool] = None


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except workspaces.WorkspaceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.get("", summary="Your workspaces, General first")
async def list_workspaces(user: dict = Depends(verify_token)):
    return {"workspaces": workspaces.list_for(user["uid"])}


@router.post("", status_code=status.HTTP_201_CREATED, summary="Create a workspace")
async def create_workspace(payload: WorkspaceCreateRequest, user: dict = Depends(verify_token)):
    return _run(workspaces.create, user["uid"], payload.name, payload.instructions)


@router.patch("/{workspace_id}", summary="Rename, edit instructions, archive or restore")
async def update_workspace(workspace_id: str, payload: WorkspaceUpdateRequest, user: dict = Depends(verify_token)):
    return _run(workspaces.update, user["uid"], workspace_id, payload.name, payload.instructions, payload.archived)


@router.delete("/{workspace_id}", summary="Permanently delete an archived workspace and everything in it")
async def delete_workspace(workspace_id: str, user: dict = Depends(verify_token)):
    _run(workspaces.delete, user["uid"], workspace_id)
    return {"deleted": workspace_id}
