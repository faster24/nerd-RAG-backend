from fastapi import Request, HTTPException, status, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.middleware.cors import CORSMiddleware
import jwt
from core.roles import Role
from core.security import ACCESS_TOKEN_TYPE, decode_token
from core.settings import settings
import logging

logger = logging.getLogger(__name__)

security = HTTPBearer(auto_error=False)


async def verify_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> dict:
    from apps.auth.service import auth_service

    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No authentication credentials provided",
        )

    try:
        payload = decode_token(credentials.credentials, ACCESS_TOKEN_TYPE)
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )

    user = await auth_service.get_user_by_uid(payload["sub"])
    if not user or user.get("disabled") or user.get("token_version", 0) != payload.get("ver"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked",
        )

    current_user = {
        "uid": user["uid"],
        "email": user["email"],
        "role": user.get("role", Role.STUDENT.value),
    }
    request.state.user = current_user
    return current_user


def setup_cors_middleware(app):
    origins = settings.allowed_origins

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def setup_middleware(app):
    setup_cors_middleware(app)
    logger.info("CORS middleware configured")
