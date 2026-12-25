from datetime import date
from typing import List, Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator, model_validator

from apps.classroom import service as classroom
from apps.integrations.google import IntegrationError
from apps.tasks import service
from apps.tasks.service import TaskError
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/tasks", tags=["Task board"])

Column = Literal["todo", "doing", "done"]


class Step(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    done: bool = False


class TaskChange(BaseModel):
    """Only the fields that are sent change. `null` clears a due day or time; the rest can't be empty."""
    title: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = Field(default=None, max_length=4000)
    checklist: Optional[List[Step]] = Field(default=None, max_length=30)
    due_day: Optional[str] = Field(default=None, pattern=r"^20\d\d-\d\d-\d\d$")
    due_time: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: Optional[str] = Field(default=None, max_length=64)
    # Minutes before it's due; 0 is off
    remind_minutes: Optional[Literal[0, 60, 1440, 2880]] = None
    column: Optional[Column] = None

    @field_validator("title")
    @classmethod
    def named(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip()
        if not value:
            raise ValueError("Give the task a title.")
        return value

    @field_validator("due_day")
    @classmethod
    def real_day(cls, value: Optional[str]) -> Optional[str]:
        if value:
            date.fromisoformat(value)  # the pattern lets 2026-02-31 through
        return value

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value: Optional[str]) -> Optional[str]:
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError("Unknown time zone.")
        return value

    @model_validator(mode="after")
    def complete(self):
        sent = self.model_fields_set
        if any(getattr(self, k) is None for k in sent - {"due_day", "due_time"}):
            raise ValueError("Only the due date and time can be empty.")
        # Whose day it is has to be known before "due on Friday" means a moment
        if (self.due_day or self.due_time) and not self.timezone:
            raise ValueError("A due date needs a time zone.")
        return self


class NewTask(TaskChange):
    title: str = Field(max_length=200)


class HomeworkChange(BaseModel):
    column: Column


def _run(fn, *args):
    try:
        return fn(*args)
    except (TaskError, IntegrationError) as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.get("", summary="The task board: your tasks and your current homework")
async def get_board(user: dict = Depends(verify_token)):
    return {"tasks": service.list_for(user["uid"]), "homework": classroom.on_board(user["uid"])}


@router.post("", status_code=status.HTTP_201_CREATED, summary="Add a task to To do")
async def create_task(payload: NewTask, user: dict = Depends(verify_token)):
    return _run(service.create, user["uid"], payload.model_dump(exclude_unset=True, exclude={"column"}))


@router.patch("/homework/{item_id}", summary="Move homework to another column; nothing changes in Classroom")
async def move_homework(item_id: str, payload: HomeworkChange, user: dict = Depends(verify_token)):
    return _run(classroom.move, user["uid"], item_id, payload.column)


@router.patch("/{task_id}", summary="Change or move a task")
async def update_task(task_id: str, payload: TaskChange, user: dict = Depends(verify_token)):
    return _run(service.update, user["uid"], task_id, payload.model_dump(exclude_unset=True))


@router.delete("/{task_id}", summary="Delete a task")
async def delete_task(task_id: str, user: dict = Depends(verify_token)):
    _run(service.delete, user["uid"], task_id)
    return {"deleted": task_id}
