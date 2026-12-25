import os

# Settings are read at import time, so the secret must be set before the app is imported
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-that-is-long-enough-for-hs256")

import pytest
from unittest.mock import patch


@pytest.fixture
def test_db():
    """Point every service's get_database() at a throwaway local MongoDB database."""
    from pymongo import MongoClient
    from pymongo.errors import PyMongoError
    from core.settings import settings

    mongo = MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=2000)
    try:
        mongo.admin.command("ping")
    except PyMongoError:
        pytest.skip("MongoDB is not reachable")

    db = mongo["rag_dashboard_test"]
    targets = [
        "apps.auth.service.get_database",
        "apps.chat.service.get_database",
        "apps.flashcards.service.get_database",
        "apps.flashcards.decks.get_database",
        "apps.quizzes.service.get_database",
        "apps.progress.service.get_database",
        "apps.usage.service.get_database",
        "apps.invites.service.get_database",
        "apps.admin.routes.get_database",
        "apps.plans.service.get_database",
        "apps.notebook.service.get_database",
        "apps.notebook.favorites.get_database",
        "apps.notebook.threads.get_database",
        "apps.calendar.service.get_database",
        "apps.calendar.layers.get_database",
        "apps.integrations.service.get_database",
        "apps.classroom.service.get_database",
        "apps.tasks.service.get_database",
        "apps.mail.findings.get_database",
        "apps.mail.assistant.get_database",
        "apps.obsidian.service.get_database",
        "apps.obsidian.sync.get_database",
        "apps.obsidian.search.get_database",
        "apps.workspaces.service.get_database",
        "scripts.migrate_workspaces.get_database",
    ]
    from apps.documents.service import document_service
    # document_service holds its own handles; point them here too so nothing reaches the dev database
    patches = [patch(t, lambda: db) for t in targets] + [
        patch.object(document_service, "db", db), patch.object(document_service, "collection", db["documents"])]
    for p in patches:
        p.start()
    try:
        yield db
    finally:
        for p in patches:
            p.stop()
        # Empty rather than drop: dropping a database per test leaks open files in mongod until it hits
        # the container's 1024-file limit and aborts (WiredTiger error 24). Dropped once at session end.
        for name in db.list_collection_names():
            db[name].delete_many({})
        mongo.close()


def pytest_sessionfinish(session, exitstatus):
    from pymongo import MongoClient
    from pymongo.errors import PyMongoError
    from core.settings import settings
    try:
        with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=2000) as mongo:
            mongo.drop_database("rag_dashboard_test")
    except PyMongoError:
        pass


@pytest.fixture
def as_user():
    """Authenticate requests as the given uid by overriding verify_token."""
    from core.middleware import verify_token
    from manage import app

    def login(uid, role="student"):
        app.dependency_overrides[verify_token] = lambda: {"uid": uid, "role": role}

    yield login
    app.dependency_overrides = {}
