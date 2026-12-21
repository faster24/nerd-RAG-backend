import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import status
from pymongo import ASCENDING, ReturnDocument
from pymongo.collection import Collection
from pymongo.errors import DuplicateKeyError

from apps.users.schemas import UserCreate, UserLogin
from core.mongo import get_database
from core.roles import Role
from core.security import (
    REFRESH_TOKEN_TYPE,
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_reset_code,
    hash_password,
    hash_reset_code,
    verify_password,
)
from core.settings import settings

logger = logging.getLogger(__name__)


class AuthError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class AuthService:
    @property
    def users(self) -> Collection:
        return get_database()["users"]

    def ensure_indexes(self):
        self.users.create_index([("email", ASCENDING)], unique=True)
        self.users.create_index([("uid", ASCENDING)], unique=True)
        self.users.create_index([("password_reset.code_hash", ASCENDING)], sparse=True)

    def issue_tokens(self, user: dict) -> dict:
        token_version = user.get("token_version", 0)
        access_token = create_access_token(user["uid"], token_version)
        return {
            # id_token mirrors access_token so the frontend contract stays unchanged
            "id_token": access_token,
            "access_token": access_token,
            "refresh_token": create_refresh_token(user["uid"], token_version),
            "expires_in": settings.jwt_access_token_expire_minutes * 60,
            "token_type": "Bearer",
        }

    async def register_user(self, user_data: UserCreate, invite_code: Optional[str] = None) -> dict:
        email = user_data.email.lower()
        if self.users.find_one({"email": email}):
            raise AuthError("An account with this email already exists.")

        now = datetime.now(timezone.utc)
        user = {
            "uid": uuid.uuid4().hex,
            "email": email,
            "password_hash": hash_password(user_data.password),
            "display_name": user_data.display_name,
            "photo_url": None,
            "email_verified": False,
            "role": Role.STUDENT.value,
            "token_version": 0,
            "disabled": False,
            "invite_code": invite_code,
            "created_at": now,
            "last_sign_in_at": now,
        }

        try:
            self.users.insert_one(user)
        except DuplicateKeyError:
            raise AuthError("An account with this email already exists.")

        logger.info(f"User registered successfully: {email}")
        return user

    async def login_user(self, user_data: UserLogin) -> dict:
        email = user_data.email.lower()
        user = self.users.find_one({"email": email})

        if not user or not verify_password(user_data.password, user["password_hash"]):
            logger.warning(f"Login failed for {email}")
            raise AuthError("Invalid email or password.", status.HTTP_401_UNAUTHORIZED)

        if user.get("disabled"):
            raise AuthError("This account has been disabled.", status.HTTP_401_UNAUTHORIZED)

        user = self.users.find_one_and_update(
            {"uid": user["uid"]},
            {"$set": {"last_sign_in_at": datetime.now(timezone.utc)}},
            return_document=ReturnDocument.AFTER,
        )
        logger.info(f"User logged in successfully: {email}")
        return user

    async def refresh_tokens(self, refresh_token: str) -> dict:
        try:
            payload = decode_token(refresh_token, REFRESH_TOKEN_TYPE)
        except jwt.ExpiredSignatureError:
            raise AuthError("Refresh token has expired.", status.HTTP_401_UNAUTHORIZED)
        except jwt.InvalidTokenError:
            raise AuthError("Invalid refresh token.", status.HTTP_401_UNAUTHORIZED)

        user = await self.get_user_by_uid(payload["sub"])
        if not user or user.get("disabled") or user.get("token_version", 0) != payload.get("ver"):
            raise AuthError("Refresh token has been revoked.", status.HTTP_401_UNAUTHORIZED)

        logger.info("Token refreshed successfully")
        return self.issue_tokens(user)

    async def logout_user(self, uid: str):
        # Bumping token_version invalidates every access and refresh token issued so far
        self.users.update_one({"uid": uid}, {"$inc": {"token_version": 1}})
        logger.info(f"User logged out successfully: {uid}")
        return True

    async def send_password_reset(self, email: str):
        email = email.lower()
        user = self.users.find_one({"email": email})
        if not user:
            # Same response either way so account existence is not revealed
            logger.info(f"Password reset requested for unknown email: {email}")
            return True

        code = generate_reset_code()
        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=settings.password_reset_expire_minutes
        )
        self.users.update_one(
            {"uid": user["uid"]},
            {"$set": {"password_reset": {"code_hash": hash_reset_code(code), "expires_at": expires_at}}},
        )

        # No email delivery yet: the code is only written to the server log
        logger.warning(f"Password reset code for {email} (expires {expires_at.isoformat()}): {code}")
        return True

    async def confirm_password_reset(self, oob_code: str, new_password: str):
        result = self.users.update_one(
            {
                "password_reset.code_hash": hash_reset_code(oob_code),
                "password_reset.expires_at": {"$gt": datetime.now(timezone.utc)},
            },
            {
                "$set": {"password_hash": hash_password(new_password)},
                "$unset": {"password_reset": ""},
                "$inc": {"token_version": 1},
            },
        )
        if result.matched_count == 0:
            raise AuthError("Invalid or expired reset code.")

        logger.info("Password reset confirmed successfully")
        return True

    async def get_user_by_uid(self, uid: str) -> Optional[dict]:
        return self.users.find_one({"uid": uid})

    async def update_profile(self, uid: str, fields: dict) -> Optional[dict]:
        # Only fields the client sent are changed, so saving one setting never clears another
        if not fields:
            return self.users.find_one({"uid": uid})
        return self.users.find_one_and_update(
            {"uid": uid},
            {"$set": fields},
            return_document=ReturnDocument.AFTER,
        )

    async def set_user_role(self, uid: str, role: str):
        result = self.users.update_one({"uid": uid}, {"$set": {"role": role}})
        if result.matched_count == 0:
            raise AuthError("User not found.", status.HTTP_404_NOT_FOUND)

        logger.info(f"Role set for user {uid}: {role}")
        return True


auth_service = AuthService()
