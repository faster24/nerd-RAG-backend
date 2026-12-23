"""Services a student has connected. They belong to the account, not to a workspace."""
import base64
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from cryptography.fernet import Fernet, InvalidToken
from fastapi import status
from pymongo import ASCENDING

from apps.integrations import google
from apps.integrations.google import GrantRevoked, IntegrationError
from core.mongo import get_database
from core.settings import settings

GMAIL = "gmail"
STATE_MINUTES = 10
RECONNECT = "Gmail needs to be connected again. Open Integrations to reconnect."
# What each switch needs from Google. Sending has no scope of its own, so only StudyBuddy enforces it.
NEEDS = {"find_events": google.READ, "organise": google.MODIFY, "send": google.MODIFY}
DEFAULTS = {"find_events": True, "organise": False, "send": False}
REFUSED = {
    "find_events": "Finding events is switched off in Integrations.",
    "organise": "Organising mail is switched off in Integrations.",
    "send": "Sending mail is switched off in Integrations.",
}


def _integrations():
    return get_database()["integrations"]


def _states():
    return get_database()["integration_states"]


def ensure_indexes():
    _integrations().create_index([("user_id", ASCENDING), ("provider", ASCENDING)], unique=True)
    _states().create_index("expires_at", expireAfterSeconds=0)


def configured() -> bool:
    return all((settings.google_client_id, settings.google_client_secret, settings.google_redirect_uri, settings.integrations_key))


def _seal(text: str) -> str:
    return Fernet(settings.integrations_key.encode()).encrypt(text.encode()).decode()


def _unseal(text: str) -> str:
    return Fernet(settings.integrations_key.encode()).decrypt(text.encode()).decode()


def find(user_id: str) -> Optional[dict]:
    return _integrations().find_one({"user_id": user_id, "provider": GMAIL})


def _out(found: Optional[dict]) -> dict:
    """What the browser may see. Tokens are left out by naming the fields, not by removing them."""
    if not found:
        return {"provider": GMAIL, "available": configured(), "status": "disconnected", "address": None,
                "permissions": DEFAULTS, "can_organise": False}
    return {"provider": GMAIL, "available": configured(), "status": found["status"], "address": found["address"],
            "permissions": found["permissions"], "can_organise": google.MODIFY in found["scopes"]}


def list_for(user_id: str) -> List[dict]:
    return [_out(find(user_id))]


def _digest(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def start_connect(user_id: str, organise: bool) -> str:
    """The Google address to send the student to."""
    if not configured():
        raise IntegrationError("Gmail isn't available on this server yet.", status.HTTP_503_SERVICE_UNAVAILABLE)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    _states().insert_one({"_id": _digest(state), "user_id": user_id, "verifier": _seal(verifier), "organise": organise,
                          "expires_at": datetime.now(timezone.utc) + timedelta(minutes=STATE_MINUTES)})
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return google.auth_url(state, challenge, [google.MODIFY if organise else google.READ])


async def finish_connect(user_id: str, state: str, code: str) -> dict:
    # Taken in one step with its owner, so it works once and only for the student who started it.
    # The time is checked here too: MongoDB removes expired records up to a minute late.
    started = _states().find_one_and_delete(
        {"_id": _digest(state), "user_id": user_id, "expires_at": {"$gt": datetime.now(timezone.utc)}})
    if not started:
        raise IntegrationError("This connection link has expired. Start again from Integrations.")
    try:
        token = await google.exchange(code, _unseal(started["verifier"]))
    except (GrantRevoked, InvalidToken):
        raise IntegrationError("This connection link has expired. Start again from Integrations.")
    # Google's answer, not the request: the student can untick a permission
    scopes = token.get("scope", "").split()
    if google.READ not in scopes and google.MODIFY not in scopes:
        raise IntegrationError("StudyBuddy needs permission to read your mail. Connect again and leave it ticked.")
    address = await google.address(token["access_token"])

    old = find(user_id)
    same = bool(old) and old["address"] == address
    refresh = token.get("refresh_token")
    if not refresh and not same:
        raise IntegrationError("Google didn't complete the connection. Please try again.", status.HTTP_502_BAD_GATEWAY)
    if old and not same:
        _forget(user_id)
    permissions = dict(old["permissions"]) if same else dict(DEFAULTS)
    if google.MODIFY not in scopes:
        permissions.update(organise=False, send=False)
    elif started["organise"]:
        permissions["organise"] = True
    changes = {"address": address, "scopes": scopes, "permissions": permissions, "status": "connected"}
    if refresh:
        changes["token"] = _seal(refresh)
    _integrations().update_one({"user_id": user_id, "provider": GMAIL},
                               {"$set": changes, "$setOnInsert": {"created_at": datetime.now(timezone.utc)}}, upsert=True)
    return _out(find(user_id))


def _connected(user_id: str) -> dict:
    found = find(user_id)
    if not found:
        raise IntegrationError("Connect Gmail in Integrations first.", status.HTTP_409_CONFLICT)
    return found


def set_permissions(user_id: str, changes: dict) -> dict:
    found = _connected(user_id)
    wanted = {**found["permissions"], **changes}
    if not wanted["organise"]:
        wanted["send"] = False
    if wanted["organise"] and google.MODIFY not in found["scopes"]:
        raise IntegrationError("Google has to allow this first. Connect again to organise mail.", status.HTTP_409_CONFLICT)
    _integrations().update_one({"_id": found["_id"]}, {"$set": {"permissions": wanted}})
    return _out({**found, "permissions": wanted})


def allowed(user_id: str, permission: str) -> bool:
    found = find(user_id)
    # Google's modify scope includes reading
    return bool(found and found["permissions"][permission]
                and (google.MODIFY in found["scopes"] or NEEDS[permission] in found["scopes"]))


def require(user_id: str, permission: str) -> None:
    _connected(user_id)
    if not allowed(user_id, permission):
        raise IntegrationError(REFUSED[permission], status.HTTP_403_FORBIDDEN)


def needs_reconnect(user_id: str) -> IntegrationError:
    """Marks the connection and returns the error to raise. Never a 401: the browser reads that as a StudyBuddy logout."""
    _integrations().update_one({"user_id": user_id, "provider": GMAIL}, {"$set": {"status": "reconnect"}})
    return IntegrationError(RECONNECT, status.HTTP_409_CONFLICT)


async def access_token(user_id: str) -> str:
    found = _connected(user_id)
    if found["status"] != "connected":
        raise IntegrationError(RECONNECT, status.HTTP_409_CONFLICT)
    try:
        return await google.refresh(_unseal(found["token"]))
    except (GrantRevoked, InvalidToken):  # InvalidToken: INTEGRATIONS_KEY has changed
        raise needs_reconnect(user_id)


def _forget(user_id: str) -> None:
    db = get_database()
    db["mail_findings"].delete_many({"user_id": user_id})
    db["mail_actions"].delete_many({"user_id": user_id})
    _integrations().delete_one({"user_id": user_id, "provider": GMAIL})


async def disconnect(user_id: str) -> bool:
    """Deletes everything kept about the mailbox. False if Google couldn't be told to end the access."""
    found = _connected(user_id)
    try:
        revoked = await google.revoke(_unseal(found["token"]))
    except InvalidToken:
        revoked = False
    _forget(user_id)
    return revoked
