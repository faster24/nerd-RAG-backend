"""Create an admin user, or promote an existing user to admin.

Usage:
    python scripts/create_admin.py admin@example.com 'StrongPassword123' --name "Admin"
"""
import argparse
import asyncio
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from apps.auth.service import AuthError, auth_service
from apps.users.schemas import UserCreate
from core.roles import Role


async def create_admin(email: str, password: str, display_name: str | None):
    auth_service.ensure_indexes()

    existing = auth_service.users.find_one({"email": email.lower()})
    if existing:
        await auth_service.set_user_role(existing["uid"], Role.ADMIN.value)
        print(f"Promoted existing user {email} to admin (password unchanged)")
        return

    user = await auth_service.register_user(
        UserCreate(email=email, password=password, display_name=display_name)
    )
    await auth_service.set_user_role(user["uid"], Role.ADMIN.value)
    print(f"Created admin user {email} (uid: {user['uid']})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create or promote an admin user")
    parser.add_argument("email")
    parser.add_argument("password")
    parser.add_argument("--name", dest="display_name", default=None)
    args = parser.parse_args()

    try:
        asyncio.run(create_admin(args.email, args.password, args.display_name))
    except AuthError as e:
        print(f"Error: {e.message}")
        sys.exit(1)
