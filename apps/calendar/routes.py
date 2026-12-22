from datetime import date, datetime, timezone
from typing import List, Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator, model_validator
from typing_extensions import Annotated

from apps.calendar import layers, service
from apps.calendar.service import CalendarError
from apps.workspaces.deps import current_workspace
from core.middleware import verify_token

router = APIRouter(prefix="/api/v1/calendar", tags=["Calendar"])

Day = Annotated[str, Field(pattern=r"^20\d\d-\d\d-\d\d$")]
Scope = Literal["this", "following", "all"]


def _day(value: str) -> str:
    date.fromisoformat(value)  # the pattern lets 2026-02-31 through
    return value


class CalendarRequest(BaseModel):
    name: str = Field(max_length=40)
    color: str = Field(max_length=20)


class Repeat(BaseModel):
    freq: Literal["daily", "weekly", "monthly"]
    interval: int = Field(default=1, ge=1, le=99)
    weekdays: List[Annotated[int, Field(ge=0, le=6)]] = Field(default=[], max_length=7)  # 0 is Monday
    until: Optional[Day] = None
    count: Optional[int] = Field(default=None, ge=1, le=500)

    @model_validator(mode="after")
    def consistent(self):
        if self.until:
            _day(self.until)
        if self.until and self.count:
            raise ValueError("A repeat ends on a date or after a number of times, not both.")
        self.weekdays = sorted(set(self.weekdays)) if self.freq == "weekly" else []
        if self.freq == "weekly" and not self.weekdays:
            raise ValueError("Choose at least one day of the week.")
        return self


class EventRequest(BaseModel):
    calendar_id: str = Field(max_length=100)
    title: str = Field(max_length=200)
    location: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=4000)
    page_id: Optional[str] = Field(default=None, max_length=100)
    all_day: bool = False
    # Local time in `timezone`; plain days for an all-day event, where `end` is the day after the last one
    start: str = Field(max_length=16)
    end: str = Field(max_length=16)
    timezone: str = Field(max_length=64)
    repeat: Optional[Repeat] = None
    # Minutes before the start; for an all-day event, before 9:00 that day
    reminders: List[Literal[0, 5, 10, 30, 60, 1440]] = Field(default=[], max_length=3)

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError("Unknown time zone.")
        return value

    @model_validator(mode="after")
    def valid_times(self):
        for value in (self.start, self.end):
            datetime.strptime(value, "%Y-%m-%d" if self.all_day else "%Y-%m-%dT%H:%M")
            if not "2000" <= value[:4] <= "2099":
                raise ValueError("Choose a date between 2000 and 2099.")
        self.reminders = sorted(m for m in set(self.reminders) if not self.all_day or m in (0, 1440))
        return self


class EventChange(EventRequest):
    version: int
    scope: Scope = "all"
    day: Day


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except CalendarError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except ValueError:  # a day that doesn't exist, such as 2026-02-31
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Use real dates, like 2026-06-15.")


@router.get("/calendars", summary="Your calendars; the first request creates three")
async def list_calendars(user: dict = Depends(verify_token)):
    return {"calendars": service.list_calendars(user["uid"])}


@router.post("/calendars", status_code=status.HTTP_201_CREATED, summary="Add a calendar")
async def create_calendar(payload: CalendarRequest, user: dict = Depends(verify_token)):
    return _run(service.create_calendar, user["uid"], payload.name, payload.color)


@router.patch("/calendars/{calendar_id}", summary="Rename or recolour a calendar")
async def update_calendar(calendar_id: str, payload: CalendarRequest, user: dict = Depends(verify_token)):
    return _run(service.update_calendar, user["uid"], calendar_id, payload.name, payload.color)


@router.delete("/calendars/{calendar_id}", summary="Delete a calendar, moving or deleting its events")
async def delete_calendar(calendar_id: str, move_to: Optional[str] = None, delete_events: bool = False, user: dict = Depends(verify_token)):
    _run(service.delete_calendar, user["uid"], calendar_id, move_to, delete_events)
    return {"deleted": calendar_id}


@router.get("/events", summary="Every occurrence between two days, and a day either side")
async def list_events(low: str = Query(alias="from"), high: str = Query(alias="to"), user: dict = Depends(verify_token)):
    return {"events": _run(service.list_events, user["uid"], low, high)}


@router.post("/events", status_code=status.HTTP_201_CREATED, summary="Add an event")
async def create_event(payload: EventRequest, user: dict = Depends(verify_token)):
    return _run(service.create, user["uid"], payload.model_dump())


@router.put("/events/{event_id}", summary="Save an event: this occurrence, this and following, or all")
async def update_event(event_id: str, payload: EventChange, user: dict = Depends(verify_token)):
    fields = payload.model_dump(exclude={"version", "scope", "day"})
    return _run(service.update, user["uid"], event_id, payload.version, payload.scope, payload.day, fields)


@router.delete("/events/{event_id}", summary="Delete an event: this occurrence, this and following, or all")
async def delete_event(event_id: str, version: int, day: str, scope: Scope = "all", user: dict = Depends(verify_token)):
    _run(service.delete, user["uid"], event_id, version, scope, day)
    return {"deleted": event_id}


@router.get("/layers", summary="Exams, due reviews and past study in this workspace")
async def get_layers(low: str = Query(alias="from"), high: str = Query(alias="to"), user: dict = Depends(current_workspace)):
    return _run(layers.between, user["uid"], user["workspace_id"], low, high)


@router.get("/reminders", summary="Event reminders between two moments")
async def get_reminders(since: datetime = Query(alias="from"), until: datetime = Query(alias="to"), user: dict = Depends(verify_token)):
    as_utc = [t.astimezone(timezone.utc) if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in (since, until)]
    return {"reminders": _run(service.reminders, user["uid"], *as_utc)}
