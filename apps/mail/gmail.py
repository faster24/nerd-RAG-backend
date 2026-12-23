"""The student's Gmail. Mail text passes through here and is never logged or put in an error."""
import asyncio
import base64
import re
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import getaddresses
from html.parser import HTMLParser
from typing import Dict, List, Optional

import httpx
from fastapi import status

from apps.integrations import service as integrations
from apps.integrations.google import IntegrationError

BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
TIMEOUT = 20
AT_ONCE = 5
_PAGE = 500  # the most Gmail lists in one answer


class SendUnknown(Exception):
    """Google may or may not have sent the mail, so it must not be tried again automatically."""


@dataclass
class Mail:
    id: str
    thread_id: str
    sender: str
    subject: str
    at_ms: int
    text: str
    labels: List[str] = field(default_factory=list)
    # Everyone in From, Reply-To, To and Cc, lower case
    people: List[str] = field(default_factory=list)
    reply_to: str = ""
    message_id: str = ""
    references: str = ""


class _Text(HTMLParser):
    _SKIP = {"script", "style", "head", "title"}
    _BREAK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skipping += 1
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag == "td":
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts)


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t\r\f\v\u00a0\u200b\u200c\u034f]+", " ", text.replace("\x00", ""))
    return re.sub(r"\n\s*\n\s*", "\n\n", text).strip()


def _headers(part: dict) -> Dict[str, str]:
    return {h["name"].lower(): h["value"] for h in part.get("headers", [])}


def _decoded(part: dict) -> str:
    data = part.get("body", {}).get("data")
    if not data:
        return ""
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    charset = re.search(r'charset="?([\w.:-]+)', _headers(part).get("content-type", ""), re.IGNORECASE)
    try:
        return raw.decode(charset[1] if charset else "utf-8", errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _parts(part: dict) -> List[dict]:
    return [part] + [p for child in part.get("parts", []) for p in _parts(child)]


def text_of(payload: dict) -> str:
    # Named parts are attachments
    parts = [p for p in _parts(payload) if not p.get("filename")]
    plain = "\n".join(filter(None, (_decoded(p) for p in parts if p.get("mimeType") == "text/plain")))
    if plain.strip():
        return _tidy(plain)
    return _tidy("\n".join(html_to_text(_decoded(p)) for p in parts if p.get("mimeType") == "text/html"))


def _addresses(*values: str) -> List[str]:
    return list(dict.fromkeys(a.lower() for _, a in getaddresses([v for v in values if v]) if "@" in a))


def parse(message: dict) -> Mail:
    payload = message.get("payload", {})
    h = _headers(payload)
    sender = h.get("from", "")
    return Mail(
        id=message["id"], thread_id=message["threadId"], sender=sender, subject=h.get("subject", ""),
        at_ms=int(message.get("internalDate", 0)), text=text_of(payload) or _tidy(message.get("snippet", "")),
        labels=message.get("labelIds", []), people=_addresses(sender, h.get("reply-to", ""), h.get("to", ""), h.get("cc", "")),
        reply_to=next(iter(_addresses(h.get("reply-to", "")) or _addresses(sender)), ""),
        message_id=h.get("message-id", ""), references=h.get("references", ""))


def compose(to: str, subject: str, body: str, reply_to: Optional[dict] = None) -> dict:
    """What Gmail's draft and send take. `reply_to` has thread_id, message_id and references."""
    mail = EmailMessage()
    try:
        # EmailMessage refuses line breaks in headers, so text can't add a hidden recipient
        mail["To"], mail["Subject"] = to, subject
        if reply_to and reply_to.get("message_id"):
            mail["In-Reply-To"] = reply_to["message_id"]
            mail["References"] = " ".join(f"{reply_to.get('references', '')} {reply_to['message_id']}".split())
    except ValueError:
        raise IntegrationError("The address or subject has characters that can't be sent.")
    mail.set_content(body)
    out = {"raw": base64.urlsafe_b64encode(mail.as_bytes()).decode()}
    if reply_to:
        out["threadId"] = reply_to["thread_id"]
    return out


class Mailbox:
    """One student's Gmail for the length of a request. Open it with `await Mailbox.open(user_id)`."""

    def __init__(self, user_id: str, token: str):
        self.user_id = user_id
        self._auth = {"Authorization": f"Bearer {token}"}

    @classmethod
    async def open(cls, user_id: str) -> "Mailbox":
        return cls(user_id, await integrations.access_token(user_id))

    async def _call(self, method: str, path: str, *, sending: bool = False, missing_ok: bool = False, **kwargs) -> Optional[dict]:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as http:
                response = await http.request(method, f"{BASE}{path}", headers=self._auth, **kwargs)
        except httpx.HTTPError as e:
            if sending and not isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
                raise SendUnknown()
            raise IntegrationError("Gmail can't be reached right now. Please try again.", status.HTTP_502_BAD_GATEWAY)
        if response.status_code == 401:
            raise integrations.needs_reconnect(self.user_id)
        if response.status_code == 404 and missing_ok:
            return None
        if response.status_code == 404:
            raise IntegrationError("That mail isn't in Gmail any more.", status.HTTP_404_NOT_FOUND)
        if sending and response.status_code >= 500:
            raise SendUnknown()
        if response.status_code == 429 or response.status_code >= 500:
            raise IntegrationError("Gmail is busy right now. Please try again in a minute.", status.HTTP_503_SERVICE_UNAVAILABLE)
        if response.status_code >= 400:
            raise IntegrationError("Gmail didn't accept this. Please try again.", status.HTTP_502_BAD_GATEWAY)
        return response.json() if response.content else {}

    async def search(self, query: str, limit: int) -> List[str]:
        """Ids, newest first."""
        ids: List[str] = []
        page = None
        while len(ids) < limit:
            params = {"q": query, "maxResults": min(_PAGE, limit - len(ids)), **({"pageToken": page} if page else {})}
            found = await self._call("GET", "/messages", params=params)
            ids += [m["id"] for m in found.get("messages", [])]
            page = found.get("nextPageToken")
            if not page:
                break
        return ids[:limit]

    async def read(self, ids: List[str]) -> List[Mail]:
        """In the order asked for. Mail deleted in the meantime is left out."""
        gate = asyncio.Semaphore(AT_ONCE)

        async def one(mail_id: str):
            async with gate:
                return await self._call("GET", f"/messages/{mail_id}", params={"format": "full"}, missing_ok=True)

        return [parse(m) for m in await asyncio.gather(*(one(i) for i in ids)) if m]

    async def label_id(self, name: str) -> str:
        """The label with this name, created if it's new."""
        labels = (await self._call("GET", "/labels")).get("labels", [])
        for label in labels:
            if label["name"].lower() == name.lower() and label.get("type") == "user":
                return label["id"]
        return (await self._call("POST", "/labels", json={"name": name}))["id"]

    async def modify(self, mail_id: str, add: List[str], remove: List[str]) -> None:
        # Mail deleted in the meantime has nothing left to change
        await self._call("POST", f"/messages/{mail_id}/modify", missing_ok=True, json={"addLabelIds": add, "removeLabelIds": remove})

    async def create_draft(self, message: dict) -> None:
        await self._call("POST", "/drafts", json={"message": message})

    async def send(self, message: dict) -> None:
        await self._call("POST", "/messages/send", json=message, sending=True)
