from datetime import datetime, timezone

from pydantic import BaseModel


def _to_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    # pymongo returns naive datetimes that are already in UTC
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


class User(BaseModel):
    uid: str
    email: str
    email_verified: bool
    display_name: str | None = None
    photo_url: str | None = None
    provider_id: str
    created_at: str
    last_sign_in_at: str | None = None
    role: str | None = None
    llm_provider: str | None = None

    @classmethod
    def from_document(cls, user: dict):
        return cls(
            uid=user["uid"],
            email=user["email"],
            email_verified=user.get("email_verified", False),
            display_name=user.get("display_name"),
            photo_url=user.get("photo_url"),
            provider_id="password",
            created_at=_to_iso(user["created_at"]),
            last_sign_in_at=_to_iso(user.get("last_sign_in_at")),
            role=user.get("role"),
            llm_provider=user.get("llm_provider"),
        )
