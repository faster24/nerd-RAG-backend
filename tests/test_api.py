import pytest
from fastapi.testclient import TestClient
from manage import app
from datetime import datetime, timezone
from unittest.mock import patch, AsyncMock
from core.middleware import verify_token
from core.security import create_access_token

client = TestClient(app)


def test_admin_dashboard_access_granted():
    app.dependency_overrides[verify_token] = lambda: {"uid": "test", "role": "admin"}
    try:
        response = client.get("/api/v1/auth/admin/dashboard", headers={"Authorization": "Bearer fake_token"})
        assert response.status_code == 200
        assert response.json() == {"message": "Welcome to admin dashboard"}
    finally:
        app.dependency_overrides = {}


def test_admin_dashboard_access_denied_teacher():
    app.dependency_overrides[verify_token] = lambda: {"uid": "test", "role": "teacher"}
    try:
        response = client.get("/api/v1/auth/admin/dashboard", headers={"Authorization": "Bearer fake_token"})
        assert response.status_code == 403
        assert "Insufficient permissions" in response.json()["detail"]
    finally:
        app.dependency_overrides = {}


def test_admin_dashboard_access_denied_student():
    app.dependency_overrides[verify_token] = lambda: {"uid": "test", "role": "student"}
    try:
        response = client.get("/api/v1/auth/admin/dashboard", headers={"Authorization": "Bearer fake_token"})
        assert response.status_code == 403
    finally:
        app.dependency_overrides = {}


def test_teacher_dashboard_access_granted_admin():
    app.dependency_overrides[verify_token] = lambda: {"uid": "test", "role": "admin"}
    try:
        response = client.get("/api/v1/auth/teacher/dashboard", headers={"Authorization": "Bearer fake_token"})
        assert response.status_code == 200
        assert response.json() == {"message": "Welcome to teacher dashboard"}
    finally:
        app.dependency_overrides = {}


def test_teacher_dashboard_access_granted_teacher():
    app.dependency_overrides[verify_token] = lambda: {"uid": "test", "role": "teacher"}
    try:
        response = client.get("/api/v1/auth/teacher/dashboard", headers={"Authorization": "Bearer fake_token"})
        assert response.status_code == 200
    finally:
        app.dependency_overrides = {}


def test_teacher_dashboard_access_denied_student():
    app.dependency_overrides[verify_token] = lambda: {"uid": "test", "role": "student"}
    try:
        response = client.get("/api/v1/auth/teacher/dashboard", headers={"Authorization": "Bearer fake_token"})
        assert response.status_code == 403
    finally:
        app.dependency_overrides = {}


def test_student_dashboard_access_all_roles():
    for role in ["admin", "teacher", "student"]:
        app.dependency_overrides[verify_token] = lambda: {"uid": "test", "role": role}
        try:
            response = client.get("/api/v1/auth/student/dashboard", headers={"Authorization": "Bearer fake_token"})
            assert response.status_code == 200
            assert response.json() == {"message": "Welcome to student dashboard"}
        finally:
            app.dependency_overrides = {}


def _user_document(role=None):
    user = {
        "uid": "test_uid",
        "email": "test@example.com",
        "email_verified": False,
        "display_name": "Test User",
        "photo_url": None,
        "created_at": datetime(2024, 1, 1, tzinfo=timezone.utc),
        "last_sign_in_at": None,
    }
    if role:
        user["role"] = role
    return user


def test_get_current_user():
    app.dependency_overrides[verify_token] = lambda: {"uid": "test_uid", "role": "admin"}

    with patch("apps.auth.routes.auth_service.get_user_by_uid", new=AsyncMock(return_value=_user_document("admin"))):
        try:
            response = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer fake_token"})
            assert response.status_code == 200
            data = response.json()
            assert data["uid"] == "test_uid"
            assert data["email"] == "test@example.com"
            assert data["role"] == "admin"
            assert data["provider_id"] == "password"
        finally:
            app.dependency_overrides = {}


def test_get_current_user_not_found():
    app.dependency_overrides[verify_token] = lambda: {"uid": "missing"}

    with patch("apps.auth.routes.auth_service.get_user_by_uid", new=AsyncMock(return_value=None)):
        try:
            response = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer fake_token"})
            assert response.status_code == 404
        finally:
            app.dependency_overrides = {}


def test_protected_route_without_token():
    response = client.get("/api/v1/auth/student/dashboard")
    assert response.status_code == 401


def test_protected_route_with_invalid_token():
    response = client.get("/api/v1/auth/student/dashboard", headers={"Authorization": "Bearer not-a-jwt"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid token"


def test_revoked_token_rejected():
    token = create_access_token("test_uid", token_version=0)
    user = _user_document("student")
    user["token_version"] = 1  # bumped by logout

    with patch("apps.auth.service.auth_service.get_user_by_uid", new=AsyncMock(return_value=user)):
        response = client.get("/api/v1/auth/student/dashboard", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Token has been revoked"


def test_valid_token_uses_role_from_database():
    token = create_access_token("test_uid", token_version=0)
    user = _user_document("teacher")
    user["token_version"] = 0

    with patch("apps.auth.service.auth_service.get_user_by_uid", new=AsyncMock(return_value=user)):
        teacher = client.get("/api/v1/auth/teacher/dashboard", headers={"Authorization": f"Bearer {token}"})
        admin = client.get("/api/v1/auth/admin/dashboard", headers={"Authorization": f"Bearer {token}"})
    assert teacher.status_code == 200
    assert admin.status_code == 403
