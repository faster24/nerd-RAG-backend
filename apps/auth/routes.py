import logging

from fastapi import APIRouter, HTTPException, status, Request, Depends

from apps.auth.service import AuthError, auth_service
from apps.users.models import User
from apps.invites import service as invites
from apps.users.schemas import (
    RegisterRequest,
    UserLogin,
    LoginResponse,
    RefreshTokenRequest,
    RefreshTokenResponse,
    PasswordResetRequest,
    PasswordResetConfirm,
    MessageResponse,
    SetRoleRequest, UserResponse,
    UpdateProfileRequest,
)
from core.auth_dependencies import require_admin, require_teacher
from core.middleware import verify_token
from core.roles import Role

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])


def _login_response(user: dict) -> LoginResponse:
    return LoginResponse(
        user=UserResponse(**User.from_document(user).model_dump(exclude={"last_sign_in_at"})),
        tokens=auth_service.issue_tokens(user),
    )


@router.post(
    "/register",
    response_model=LoginResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user",
    description="Create a new user account with email, password and a beta invite code. Returns user data and authentication tokens.",
)
async def register(user_data: RegisterRequest):
    try:
        code = invites.redeem(user_data.invite_code)
    except invites.InviteError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)
    try:
        user = await auth_service.register_user(user_data, invite_code=code)
        return _login_response(user)
    except AuthError as e:
        invites.release(code)
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        invites.release(code)
        logger.error(f"Registration failed: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Registration failed",
        )


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="Authenticate user",
    description="Login with email and password. Returns user data and authentication tokens.",
)
async def login(user_data: UserLogin):
    try:
        user = await auth_service.login_user(user_data)
        return _login_response(user)
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Login failed: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Login failed",
        )


@router.post(
    "/refresh",
    response_model=RefreshTokenResponse,
    summary="Refresh authentication tokens",
    description="Exchange refresh token for new access and ID tokens.",
)
async def refresh_token(refresh_request: RefreshTokenRequest):
    try:
        result = await auth_service.refresh_tokens(refresh_request.refresh_token)

        return RefreshTokenResponse(
            id_token=result["id_token"],
            access_token=result["access_token"],
            refresh_token=result["refresh_token"],
            expires_in=result["expires_in"],
        )
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Token refresh failed: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Token refresh failed",
        )


@router.post(
    "/logout",
    response_model=MessageResponse,
    summary="Logout user",
    description="Revoke all tokens and log out the current user.",
)
async def logout(request: Request, user_data: dict = Depends(verify_token)):
    try:
        await auth_service.logout_user(user_data["uid"])

        return MessageResponse(message="Logged out successfully")
    except Exception as e:
        logger.error(f"Logout failed: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Logout failed",
        )


@router.post(
    "/password-reset",
    response_model=MessageResponse,
    summary="Request password reset",
    description="Generate a password reset code. The code is currently written to the server log only.",
)
async def request_password_reset(reset_request: PasswordResetRequest):
    try:
        await auth_service.send_password_reset(reset_request.email)

        return MessageResponse(
            message="Password reset email sent if account exists"
        )
    except Exception as e:
        logger.error(f"Password reset request failed: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Password reset request failed",
        )


@router.post(
    "/password-reset/confirm",
    response_model=MessageResponse,
    summary="Confirm password reset",
    description="Confirm password reset using the reset code and set new password.",
)
async def confirm_password_reset(reset_confirm: PasswordResetConfirm):
    try:
        await auth_service.confirm_password_reset(
            reset_confirm.oob_code, reset_confirm.new_password
        )

        return MessageResponse(message="Password reset successfully")
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Password reset confirmation failed: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Password reset confirmation failed",
        )


@router.get(
    "/me",
    response_model=User,
    summary="Get current user profile",
    description="Retrieve the current authenticated user's profile information including role.",
)
async def get_current_user(decoded_token: dict = Depends(verify_token)):
    user = await auth_service.get_user_by_uid(decoded_token["uid"])
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return User.from_document(user)


@router.patch(
    "/me",
    response_model=User,
    summary="Update current user profile",
    description="Update the current user's display name and/or AI provider. Only fields sent are changed; an empty name clears it.",
)
async def update_current_user(payload: UpdateProfileRequest, decoded_token: dict = Depends(verify_token)):
    user = await auth_service.update_profile(decoded_token["uid"], payload.model_dump(exclude_unset=True))
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return User.from_document(user)


@router.get(
    "/admin/dashboard",
    summary="Admin dashboard",
    description="Access admin-only dashboard. Requires admin role.",
)
async def admin_dashboard(decoded_token: dict = Depends(require_admin)):
    return {"message": "Welcome to admin dashboard"}


@router.get(
    "/teacher/dashboard",
    summary="Teacher dashboard",
    description="Access teacher dashboard. Requires teacher or admin role.",
)
async def teacher_dashboard(decoded_token: dict = Depends(require_teacher)):
    return {"message": "Welcome to teacher dashboard"}


@router.get(
    "/student/dashboard",
    summary="Student dashboard",
    description="Access student dashboard. Requires any authenticated role.",
)
async def student_dashboard(decoded_token: dict = Depends(verify_token)):
    return {"message": "Welcome to student dashboard"}


@router.put(
    "/users/{uid}/role",
    response_model=MessageResponse,
    summary="Update user role",
    description="Update the role of a specific user. Requires admin privileges.",
)
async def update_user_role(uid: str, role_data: SetRoleRequest, decoded_token: dict = Depends(require_admin)):
    if role_data.role not in [r.value for r in Role]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid role. Must be one of: student, teacher, admin",
        )
    try:
        await auth_service.set_user_role(uid, role_data.role)
        return MessageResponse(message=f"Role updated to {role_data.role}")
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Role update failed: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update role",
        )
