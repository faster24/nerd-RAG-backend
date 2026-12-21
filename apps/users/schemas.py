from pydantic import BaseModel, EmailStr, Field, field_validator, ConfigDict
from typing import Optional


class UserCreate(BaseModel):
    email: EmailStr
    password: str
    display_name: Optional[str] = None

    @field_validator("password")
    @classmethod
    def validate_password(cls, v):
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters long")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 bytes long")
        return v

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "email": "user@example.com",
                "password": "securepassword123",
                "display_name": "John Doe",
            }
        }
    )


class RegisterRequest(UserCreate):
    """Public sign-up: needs an invite code during the beta. Admin scripts use UserCreate directly."""
    invite_code: str = Field(min_length=1, max_length=40)


class UserLogin(BaseModel):
    email: EmailStr
    password: str

    model_config = ConfigDict(
        json_schema_extra={
            "example": {"email": "user@example.com", "password": "securepassword123"}
        }
    )


class UserResponse(BaseModel):
    uid: str
    email: str
    email_verified: bool
    display_name: Optional[str] = None
    photo_url: Optional[str] = None
    provider_id: str
    created_at: str
    role: Optional[str] = None

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "uid": "abc123xyz",
                "email": "user@example.com",
                "email_verified": True,
                "display_name": "John Doe",
                "photo_url": None,
                "provider_id": "password",
                "created_at": "2024-01-01T00:00:00Z",
                "role": "student",
            }
        }
    )


class LoginResponse(BaseModel):
    user: UserResponse
    tokens: dict


class RefreshTokenRequest(BaseModel):
    refresh_token: str

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "refresh_token": "refresh_token_here",
            }
        }
    )


class RefreshTokenResponse(BaseModel):
    id_token: str
    access_token: str
    refresh_token: str
    expires_in: int
    token_type: str = "Bearer"

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id_token": "eyJhbGciOiJSUzI1NiIsImtpZCI6IjEyMzQ1Njc4OTAifQ...",
                "access_token": "ya29.a0AfH6SMB...",
                "refresh_token": "AMf4BbI2qjL...Z5y7w",
                "expires_in": 3600,
                "token_type": "Bearer",
            }
        }
    )


class AuthTokens(BaseModel):
    id_token: str
    refresh_token: str
    access_token: Optional[str] = None
    expires_in: int
    token_type: str = "Bearer"

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id_token": "eyJhbGciOiJSUzI1NiIsImtpZCI6IjEyMzQ1Njc4OTAifQ...",
                "refresh_token": "AMf4BbI2qjL...Z5y7w",
                "expires_in": 3600,
            }
        }
    )


class PasswordResetRequest(BaseModel):
    email: EmailStr

    model_config = ConfigDict(
        json_schema_extra={"example": {"email": "user@example.com"}}
    )


class PasswordResetConfirm(BaseModel):
    oob_code: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v):
        if len(v) < 8:
            raise ValueError("New password must be at least 8 characters long")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("New password must be at most 72 bytes long")
        return v

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "oob_code": "ABC123XYZ",
                "new_password": "newpassword123",
            }
        }
    )


class MessageResponse(BaseModel):
    message: str

    model_config = ConfigDict(
        json_schema_extra={"example": {"message": "Operation successful"}}
    )


class UpdateProfileRequest(BaseModel):
    display_name: Optional[str] = None

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, v):
        if v is None:
            return None
        v = v.strip()
        if len(v) > 100:
            raise ValueError("Display name must be at most 100 characters long")
        return v or None

    model_config = ConfigDict(
        json_schema_extra={"example": {"display_name": "Jane Doe"}}
    )


class SetRoleRequest(BaseModel):
    role: str

    model_config = ConfigDict(
        json_schema_extra={"example": {"role": "admin"}}
    )