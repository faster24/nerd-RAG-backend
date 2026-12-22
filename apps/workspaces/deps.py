from typing import Optional

from fastapi import Depends, Header, HTTPException, status

from apps.workspaces import service as workspaces
from core.middleware import verify_token


async def current_workspace(
    x_workspace_id: Optional[str] = Header(default=None),
    user: dict = Depends(verify_token),
) -> dict:
    """The authenticated user plus the workspace their request is about (General if none is named)."""
    if x_workspace_id:
        ws = workspaces.get_owned(user["uid"], x_workspace_id)
        # Same answer for someone else's id and a missing one, so ids can't be probed
        if not ws or ws.get("archived"):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found.")
    else:
        ws = workspaces.get_default(user["uid"])
    return {**user, "workspace_id": ws["id"], "instructions": ws.get("instructions") or "",
            "workspace_is_default": bool(ws.get("is_default"))}
