"""Google sign-in for Gmail and Classroom. Only talks to Google: storage and permissions are in service.py."""
from typing import List
from urllib.parse import urlencode

import httpx
from fastapi import status

from core.settings import settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
READ = "https://www.googleapis.com/auth/gmail.readonly"
# Google has no narrower scope for labels and drafts together: this one can also send
MODIFY = "https://www.googleapis.com/auth/gmail.modify"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
COURSES = "https://www.googleapis.com/auth/classroom.courses.readonly"
COURSEWORK = "https://www.googleapis.com/auth/classroom.coursework.me.readonly"
# Google can report COURSEWORK as granted under this older name
COURSEWORK_ALIAS = "https://www.googleapis.com/auth/classroom.student-submissions.me.readonly"
ANNOUNCEMENTS = "https://www.googleapis.com/auth/classroom.announcements.readonly"
CLASSROOM = ["openid", "email", COURSES, COURSEWORK, ANNOUNCEMENTS]
TIMEOUT = 20


class IntegrationError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class GrantRevoked(Exception):
    """The student's permission has expired or was withdrawn at Google."""


def auth_url(state: str, challenge: str, scopes: List[str]) -> str:
    return f"{AUTH_URL}?" + urlencode({
        "client_id": settings.google_client_id, "redirect_uri": settings.google_redirect_uri, "response_type": "code",
        "scope": " ".join(scopes), "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        # Google gives a refresh token only for offline access, and reliably only after asking for consent
        "access_type": "offline", "prompt": "consent",
    })


async def _token(data: dict) -> dict:
    data = {**data, "client_id": settings.google_client_id, "client_secret": settings.google_client_secret}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as http:
            response = await http.post(TOKEN_URL, data=data)
        body = response.json()
    except (httpx.HTTPError, ValueError):
        raise IntegrationError("Google can't be reached right now. Please try again.", status.HTTP_502_BAD_GATEWAY)
    if response.status_code == 200 and body.get("access_token"):
        return body
    if body.get("error") == "invalid_grant":
        raise GrantRevoked()
    # Google's answer stays out of the message: it can repeat parts of the request
    raise IntegrationError("Google didn't accept the connection. Please try again.", status.HTTP_502_BAD_GATEWAY)


async def exchange(code: str, verifier: str) -> dict:
    return await _token({"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                         "redirect_uri": settings.google_redirect_uri})


async def refresh(refresh_token: str) -> str:
    return (await _token({"grant_type": "refresh_token", "refresh_token": refresh_token}))["access_token"]


async def revoke(refresh_token: str) -> bool:
    """False if Google couldn't be told. A token Google no longer knows counts as revoked."""
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as http:
            return (await http.post(REVOKE_URL, data={"token": refresh_token})).status_code in (200, 400)
    except httpx.HTTPError:
        return False


async def _read(url: str, field: str, access_token: str, service: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as http:
            response = await http.get(url, headers={"Authorization": f"Bearer {access_token}"})
        response.raise_for_status()
        return response.json()[field]
    except (httpx.HTTPError, ValueError, KeyError):
        raise IntegrationError(f"Google connected, but {service} didn't answer. Please try again.", status.HTTP_502_BAD_GATEWAY)


async def address(access_token: str) -> str:
    """The Gmail address, readable with the mail permission alone."""
    return await _read(PROFILE_URL, "emailAddress", access_token, "Gmail")


async def account_email(access_token: str) -> str:
    """The Google account's address, for services that ask for `openid email`."""
    return await _read(USERINFO_URL, "email", access_token, "your Google account")
