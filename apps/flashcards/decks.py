"""Flashcard decks. Every card is in one: chosen by the student, or sorted here by where the card came from."""
import re
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import status
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from apps.usage import service as usage
from core.mongo import get_database

MAX_DECKS = 100
MAX_NAME = 60
GENERAL = "general"


class DeckError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _decks():
    return get_database()["flashcard_decks"]


def _cards():
    return get_database()["flashcards"]


def ensure_indexes():
    _decks().create_index([("id", ASCENDING)], unique=True)
    # One automatic deck of each kind, even if two requests race to create it
    _decks().create_index([("user_id", ASCENDING), ("workspace_id", ASCENDING), ("key", ASCENDING)], unique=True)
    _cards().create_index([("user_id", ASCENDING), ("workspace_id", ASCENDING), ("deck_id", ASCENDING)])


def _insert(user_id: str, workspace_id: str, name: str, key: Optional[str] = None) -> dict:
    deck_id = f"deck_{uuid.uuid4().hex[:16]}"
    deck = {"id": deck_id, "user_id": user_id, "workspace_id": workspace_id, "key": key or deck_id,
            "name": name, "created_at": datetime.now(timezone.utc)}
    _decks().insert_one(deck)
    return deck


def _automatic(user_id: str, workspace_id: str, key: str, name: str) -> dict:
    mine = {"user_id": user_id, "workspace_id": workspace_id, "key": key}
    found = _decks().find_one(mine)
    if found:
        return found
    try:
        return _insert(user_id, workspace_id, name.strip()[:MAX_NAME] or "Exam plan", key)
    except DuplicateKeyError:  # lost the race: the other request created it
        return _decks().find_one(mine)


def sort_cards(user_id: str, workspace_id: str) -> None:
    """Give a deck to every card that has none, or whose deck was deleted while it was being made. Safe to repeat."""
    mine = {"user_id": user_id, "workspace_id": workspace_id}
    general = _automatic(user_id, workspace_id, GENERAL, "General")
    # Cards before decks: a deck made in between then can't be mistaken for a deleted one
    used = set(_cards().distinct("deck_id", mine))
    gone = used - {d["id"] for d in _decks().find(mine, {"id": 1})}
    homeless = {**mine, "$or": [{"deck_id": {"$exists": False}}, {"deck_id": {"$in": list(gone)}}]}
    if not _cards().find_one(homeless, {"_id": 1}):
        return
    for exam_id in _cards().distinct("exam_id", homeless):
        # `genre` is the plan's name, and is there even if the plan has been deleted
        card = _cards().find_one({**homeless, "exam_id": exam_id}, {"genre": 1}) or {}
        deck = _automatic(user_id, workspace_id, f"plan:{exam_id}", card.get("genre") or "Exam plan")
        _cards().update_many({**homeless, "exam_id": exam_id}, {"$set": {"deck_id": deck["id"]}})
    missed = {**homeless, "source_question": {"$exists": True}}
    if _cards().find_one(missed, {"_id": 1}):
        deck = _automatic(user_id, workspace_id, "missed", "Missed questions")
        _cards().update_many(missed, {"$set": {"deck_id": deck["id"]}})
    _cards().update_many(homeless, {"$set": {"deck_id": general["id"]}})


def get(user_id: str, workspace_id: str, deck_id: str) -> dict:
    deck = _decks().find_one({"id": deck_id, "user_id": user_id, "workspace_id": workspace_id})
    if not deck:
        # Same answer for someone else's deck and a missing one, so ids can't be probed
        raise DeckError("Deck not found.", status.HTTP_404_NOT_FOUND)
    return deck


def general(user_id: str, workspace_id: str) -> dict:
    return _automatic(user_id, workspace_id, GENERAL, "General")


def _out(deck: dict, total: int = 0, due: int = 0) -> dict:
    return {"id": deck["id"], "name": deck["name"], "is_general": deck["key"] == GENERAL, "total": total, "due": due}


def list_for(user_id: str, workspace_id: str) -> List[dict]:
    """General first, then by name, each with its number of cards and how many are due."""
    sort_cards(user_id, workspace_id)
    mine = {"user_id": user_id, "workspace_id": workspace_id}
    today = usage.local_day(usage.user_timezone(user_id))
    # A missing due day sorts below any text, so those cards count as due, as they are in the review queue
    counts = {row["_id"]: row for row in _cards().aggregate([{"$match": mine}, {"$group": {
        "_id": "$deck_id", "total": {"$sum": 1}, "due": {"$sum": {"$cond": [{"$lte": ["$due_day", today]}, 1, 0]}}}}])}
    decks = sorted(_decks().find(mine), key=lambda d: (d["key"] != GENERAL, d["name"].lower()))
    return [_out(d, counts.get(d["id"], {}).get("total", 0), counts.get(d["id"], {}).get("due", 0)) for d in decks]


def _check_name(user_id: str, workspace_id: str, name: str, but: Optional[str] = None) -> str:
    name = name.strip()
    if not name:
        raise DeckError("Give the deck a name.")
    same = {"user_id": user_id, "workspace_id": workspace_id, "id": {"$ne": but},
            "name": {"$regex": f"^{re.escape(name)}$", "$options": "i"}}
    if _decks().find_one(same, {"_id": 1}):
        raise DeckError(f'You already have a deck called "{name}".', status.HTTP_409_CONFLICT)
    return name


def create(user_id: str, workspace_id: str, name: str) -> dict:
    general(user_id, workspace_id)
    name = _check_name(user_id, workspace_id, name)
    if _decks().count_documents({"user_id": user_id, "workspace_id": workspace_id}) >= MAX_DECKS:
        raise DeckError(f"You can have up to {MAX_DECKS} decks in a workspace. Delete one to add another.", status.HTTP_409_CONFLICT)
    return _out(_insert(user_id, workspace_id, name))


def rename(user_id: str, workspace_id: str, deck_id: str, name: str) -> None:
    get(user_id, workspace_id, deck_id)
    _decks().update_one({"id": deck_id}, {"$set": {"name": _check_name(user_id, workspace_id, name, but=deck_id)}})


def delete(user_id: str, workspace_id: str, deck_id: str) -> None:
    """The deck and its cards."""
    if get(user_id, workspace_id, deck_id)["key"] == GENERAL:
        raise DeckError("General can't be deleted.")
    # Cards first: without their deck, sort_cards would move them to General instead
    _cards().delete_many({"user_id": user_id, "workspace_id": workspace_id, "deck_id": deck_id})
    _decks().delete_one({"id": deck_id})
