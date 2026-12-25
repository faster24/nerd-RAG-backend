"""Reads the student's Google Classroom. It never changes anything there, and never asks for grades."""
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import httpx
from fastapi import status

from apps.integrations import service as integrations
from apps.integrations.google import IntegrationError

BASE = "https://classroom.googleapis.com/v1"
TIMEOUT = 20
PAGE = 100
MAX_PAGES = 20
ANNOUNCEMENT_DAYS = 30
TEXT_CHARS = 4000
HANDED_IN = ("TURNED_IN", "RETURNED")
# Where each kind of attachment keeps its name and address
_FILES = {"driveFile": "alternateLink", "youtubeVideo": "alternateLink", "link": "url", "form": "formUrl"}


def _link(value) -> Optional[str]:
    return value if isinstance(value, str) and value.startswith("https://") else None


def _moment(text: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def due_at(work: dict) -> Optional[datetime]:
    """When it's due. Google gives UTC, and leaves out any part that is zero."""
    day = work.get("dueDate")
    if not day:
        return None
    # No time at all means the end of the day; an empty time means midnight
    time = work.get("dueTime", {"hours": 23, "minutes": 59})
    try:
        return datetime(day["year"], day["month"], day["day"], time.get("hours", 0), time.get("minutes", 0), tzinfo=timezone.utc)
    except (KeyError, ValueError):
        return None


def files(item: dict) -> List[dict]:
    out = []
    for material in item.get("materials", []):
        for kind, address in _FILES.items():
            found = material.get(kind)
            if found and kind == "driveFile":
                found = found.get("driveFile")
            if found:
                link = _link(found.get(address))
                out.append({"title": found.get("title") or link or "Attachment", "link": link})
    return out


def _homework(work: dict, submission: dict) -> dict:
    return {"google_id": work["id"], "kind": "homework", "title": work.get("title") or "Untitled",
            "text": work.get("description", "")[:TEXT_CHARS], "link": _link(work.get("alternateLink")), "files": files(work),
            "due_at": due_at(work), "posted_at": _moment(work.get("creationTime")),
            "done": submission.get("state") in HANDED_IN, "late": bool(submission.get("late"))}


def _announcement(post: dict) -> dict:
    return {"google_id": post["id"], "kind": "announcement", "title": "", "text": post.get("text", "")[:TEXT_CHARS],
            "link": _link(post.get("alternateLink")), "files": files(post), "due_at": None,
            "posted_at": _moment(post.get("creationTime")), "done": False, "late": False}


class Classroom:
    """One student's Classroom for the length of a sync. Open it with `await Classroom.open(user_id)`."""

    def __init__(self, user_id: str, token: str):
        self.user_id = user_id
        self._auth = {"Authorization": f"Bearer {token}"}

    @classmethod
    async def open(cls, user_id: str) -> "Classroom":
        return cls(user_id, await integrations.access_token(user_id, integrations.CLASSROOM))

    async def _get(self, path: str, params: dict) -> dict:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as http:
                response = await http.get(f"{BASE}{path}", params=params, headers=self._auth)
        except httpx.HTTPError:
            raise IntegrationError("Google Classroom can't be reached right now. Please try again.", status.HTTP_502_BAD_GATEWAY)
        if response.status_code == 401:
            raise integrations.needs_reconnect(self.user_id, integrations.CLASSROOM)
        if response.status_code == 429 or response.status_code >= 500:
            raise IntegrationError("Google Classroom is busy right now. Please try again in a minute.", status.HTTP_503_SERVICE_UNAVAILABLE)
        if response.status_code >= 400:
            raise IntegrationError("Google Classroom didn't allow this. Your school may have limited it.", status.HTTP_502_BAD_GATEWAY)
        return response.json()

    async def _all(self, path: str, key: str, fields: str, since: Optional[datetime] = None, **params) -> List[dict]:
        """Every page. With `since`, stops at the first page that ends with something older."""
        out: List[dict] = []
        page = None
        for _ in range(MAX_PAGES):
            found = await self._get(path, {**params, "pageSize": PAGE, "fields": f"nextPageToken,{key}({fields})",
                                           **({"pageToken": page} if page else {})})
            items = found.get(key, [])
            out += items
            page = found.get("nextPageToken")
            if not page or (since and items and _moment(items[-1]["updateTime"]) < since):
                return out
        # A partly read class would look as if the rest had been removed
        raise IntegrationError("This class has more in it than StudyBuddy can read.", status.HTTP_502_BAD_GATEWAY)

    async def courses(self) -> List[dict]:
        return await self._all("/courses", "courses", "id,name", studentId="me", courseStates="ACTIVE")

    async def homework(self, course_id: str) -> List[dict]:
        path = f"/courses/{course_id}/courseWork"
        work = await self._all(path, "courseWork", "id,title,description,materials,alternateLink,dueDate,dueTime,creationTime")
        # "-" asks for every piece of work in the class at once
        mine = await self._all(f"{path}/-/studentSubmissions", "studentSubmissions", "courseWorkId,state,late", userId="me")
        by_work = {s["courseWorkId"]: s for s in mine}
        return [_homework(w, by_work.get(w["id"], {})) for w in work]

    async def announcements(self, course_id: str) -> List[dict]:
        since = datetime.now(timezone.utc) - timedelta(days=ANNOUNCEMENT_DAYS)
        posts = await self._all(f"/courses/{course_id}/announcements", "announcements",
                                "id,text,materials,alternateLink,creationTime,updateTime", since=since, orderBy="updateTime desc")
        return [a for a in map(_announcement, posts) if a["posted_at"] and a["posted_at"] >= since]
