"""Invite codes for the beta: registration needs one, and each code has a sign-up limit."""
import secrets
import string
from datetime import datetime, timezone
from typing import List, Optional

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.mongo import get_database

REASONS = {
    "not_found": "That invite code doesn't exist.",
    "disabled": "That invite code is no longer active.",
    "expired": "That invite code has expired.",
    "full": "That invite code has no sign-ups left.",
}


class InviteError(Exception):
    def __init__(self, reason: str):
        super().__init__(REASONS[reason])
        self.reason = reason
        self.message = REASONS[reason]


def _codes():
    return get_database()["invite_codes"]


def ensure_indexes():
    _codes().create_index("code", unique=True)


def normalize(code: str) -> str:
    return (code or "").strip().upper()


def _generate() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "BETA-" + "".join(secrets.choice(alphabet) for _ in range(6))


def create(max_uses: int, created_by: str, code: Optional[str] = None,
           expires_at: Optional[datetime] = None) -> dict:
    doc = {
        "code": normalize(code) or _generate(), "max_uses": max_uses, "used": 0,
        "expires_at": expires_at, "disabled": False,
        "created_at": datetime.now(timezone.utc), "created_by": created_by,
    }
    ensure_indexes()  # idempotent; creating codes is rare, and the unique index is what stops duplicates
    try:
        _codes().insert_one(doc)
    except DuplicateKeyError:
        raise ValueError(f"The code {doc['code']} already exists.")
    doc.pop("_id", None)
    return doc


def list_all() -> List[dict]:
    return list(_codes().find({}, {"_id": 0}).sort("created_at", -1))


def disable(code: str) -> bool:
    return _codes().update_one({"code": normalize(code)}, {"$set": {"disabled": True}}).matched_count == 1


def redeem(code: str, now: Optional[datetime] = None) -> str:
    """Take one sign-up slot. One atomic update, so two people can't both take the last slot."""
    now = now or datetime.now(timezone.utc)
    code = normalize(code)
    taken = _codes().find_one_and_update(
        {"code": code, "disabled": False, "$expr": {"$lt": ["$used", "$max_uses"]},
         "$or": [{"expires_at": None}, {"expires_at": {"$gt": now}}]},
        {"$inc": {"used": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if taken:
        return code
    doc = _codes().find_one({"code": code})
    if not doc:
        raise InviteError("not_found")
    if doc["disabled"]:
        raise InviteError("disabled")
    expires = doc.get("expires_at")
    if expires and expires.replace(tzinfo=expires.tzinfo or timezone.utc) <= now:
        raise InviteError("expired")
    raise InviteError("full")


def release(code: str) -> None:
    """Give a slot back when registration fails after redeeming."""
    _codes().update_one({"code": normalize(code), "used": {"$gt": 0}}, {"$inc": {"used": -1}})
