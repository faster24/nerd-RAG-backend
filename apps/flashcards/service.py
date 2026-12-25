import logging
import re
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import status
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.collection import Collection

from apps.chat.llm import LLMError, llm_client, preferences
from apps.flashcards import decks
from apps.flashcards.schedule import next_review
from apps.usage import service as usage
from apps.progress.service import progress_service
from apps.retrieval.service import MATERIAL_QUERY_CHARS, SourceBundle, material, retrieval_service
from apps.workspaces import service as workspaces
from core.mongo import get_database

logger = logging.getLogger(__name__)

DEFAULT_CARD_COUNT = 8
MAX_CARD_COUNT = 12

MODE_HINTS = {
    "adaptive": "Mix recall, understanding and application cards, from easier to harder.",
    "quick": "Short, punchy recall cards with one-line answers.",
    "deep": "Conceptual 'why' and 'how' cards that test understanding, with fuller answers.",
    "exam": "Exam-style cards focused on definitions, key facts and common mistakes.",
}

FLASHCARD_SYSTEM_PROMPT = """You are StudyBuddy, an expert tutor who writes high-quality study flashcards.

Write {count} flashcards. Ground them in the numbered sources below when they are relevant; if the sources are missing or unrelated, use accurate general subject knowledge instead.

Rules:
- One idea per card. The question must be answerable on its own.
- Answers are concise; the explanation adds the reasoning or an example (1-3 sentences).
- concept_tags: 1-3 short lowercase concept names.
- sources: labels of the sources you used, e.g. ["S1", "S3"]; use [] when a card is from general knowledge.
- Never invent facts. Markdown and LaTeX ($...$) are allowed in answers and explanations.

Style: {mode_hint}

Respond with ONLY a JSON object, no prose:
{{"cards": [{{"question": "...", "answer": "...", "explanation": "...", "concept_tags": ["..."], "sources": ["S1"]}}]}}

The sources are in the context block below."""


def _as_utc(value: datetime) -> datetime:
    # pymongo returns naive datetimes that are already in UTC
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _clean_text(value) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _card_out(card: dict) -> dict:
    card = {k: v for k, v in card.items() if k != "_id"}
    card["created_at"] = _as_utc(card["created_at"])
    return card


class FlashcardNotFound(Exception):
    pass


class FlashcardService:
    @property
    def cards(self) -> Collection:
        return get_database()["flashcards"]

    def ensure_indexes(self):
        decks.ensure_indexes()
        self.cards.create_index([("card_id", ASCENDING)], unique=True)
        self.cards.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)])
        self.cards.create_index([("user_id", ASCENDING), ("workspace_id", ASCENDING), ("due_day", ASCENDING)])
        # One review card per missed quiz question; generated cards have no source_question
        self.cards.create_index([("user_id", ASCENDING), ("source_question", ASCENDING)], unique=True,
                                partialFilterExpression={"source_question": {"$exists": True}})

    def build_messages(self, genre: str, topic: Optional[str], goal: Optional[str], mode: Optional[str], sources: str,
                       instructions: str = "", notes: str = "", previous: str = "") -> List[dict]:
        blocks_note, blocks = material("cards", sources, notes, previous)
        mode_key = (mode or "adaptive").strip().lower()
        system = FLASHCARD_SYSTEM_PROMPT.format(
            count=DEFAULT_CARD_COUNT,
            mode_hint=MODE_HINTS.get(mode_key, f"Follow this study mode: {mode}."),
        ) + blocks_note
        request = [f"Subject/genre: {genre}"]
        if topic:
            request.append(f"Topic: {topic}")
        if goal:
            request.append(f"Learning goal: {goal}")
        return [
            {"role": "system", "content": system},
            *preferences(instructions),
            *blocks,
            {"role": "user", "content": "\n".join(request)},
        ]

    async def generate(
        self,
        user_id: str,
        genre: str,
        topic: Optional[str] = None,
        goal: Optional[str] = None,
        mode: Optional[str] = None,
        bundle: Optional[SourceBundle] = None,
        extra: Optional[dict] = None,
        *,
        workspace_id: str,
        notes: str = "",
        previous: str = "",
    ) -> List[dict]:
        """`bundle` replaces retrieval with given sources (the exam plan's daily share); `extra` is stored on each card.

        `notes` is page text the cards must be about; `previous` is an earlier set that shouldn't come back.
        """
        if bundle is None:
            query = " ".join(part for part in (genre, topic, goal, (notes or previous)[:MATERIAL_QUERY_CHARS]) if part)
            bundle = await retrieval_service.gather_sources(user_id, query, workspace_id=workspace_id)
        result, reply = await llm_client.complete_json(
            self.build_messages(genre, topic, goal, mode, bundle.prompt_text, workspaces.instructions_for(user_id, workspace_id),
                                notes, previous),
            user_id=user_id, task="flashcards"
        )

        now = datetime.now(timezone.utc)
        today = usage.local_day(usage.user_timezone(user_id))
        cards = []
        for raw in (result.get("cards") or [])[:MAX_CARD_COUNT]:
            if not isinstance(raw, dict):
                continue
            question, answer = _clean_text(raw.get("question")), _clean_text(raw.get("answer"))
            if not question or not answer:
                continue

            tags = [t.strip().lower() for t in raw.get("concept_tags") or [] if isinstance(t, str) and t.strip()][:3]
            cards.append({
                "card_id": f"card_{uuid.uuid4().hex[:16]}",
                "user_id": user_id,
                "workspace_id": workspace_id,
                "concept_ids": [_slugify(t) for t in tags],
                "question": question,
                "answer": answer,
                "explanation": _clean_text(raw.get("explanation")) or "",
                "concept_tags": tags,
                "citations": bundle.resolve(raw.get("sources")),
                "genre": genre,
                "topic": topic,
                "created_at": now,
                # New cards are due the day they're made
                "step": 0,
                "due_day": today,
                **(extra or {}),
            })

        if not cards:
            logger.error(f"No usable flashcards in LLM response: {str(result)[:500]}")
            raise LLMError("The AI tutor couldn't create flashcards. Please try again.", status.HTTP_502_BAD_GATEWAY)

        self.cards.insert_many(cards)
        usage.mark_counted(reply.usage_id)
        return [_card_out(c) for c in cards]

    def cards_by_id(self, user_id: str, card_ids: List[str]) -> List[dict]:
        """This user's cards in the order asked. Missing and foreign ones are left out alike, so ids can't be probed."""
        found = {c["card_id"]: _card_out(c) for c in self.cards.find({"user_id": user_id, "card_id": {"$in": card_ids}})}
        return [found[i] for i in card_ids if i in found]

    async def another(self, user_id: str, card_ids: List[str]) -> List[dict]:
        """A new set on the same material. The old cards are left as they are."""
        old = self.cards_by_id(user_id, card_ids)
        if not old:
            raise FlashcardNotFound(card_ids)
        previous = "\n\n".join(f"Question: {c['question']}\nAnswer: {c['answer']}\n{c['explanation']}".strip() for c in old)
        return await self.generate(user_id, old[0]["genre"], old[0].get("topic"), workspace_id=old[0]["workspace_id"], previous=previous,
                                   extra={"deck_id": old[0]["deck_id"]} if old[0].get("deck_id") else None)

    def write(self, user_id: str, workspace_id: str, question: str, answer: str, explanation: str, deck_id: Optional[str]) -> dict:
        """A card in the student's own words. Uses no AI."""
        deck = decks.get(user_id, workspace_id, deck_id) if deck_id else decks.general(user_id, workspace_id)
        card = {
            "card_id": f"card_{uuid.uuid4().hex[:16]}", "user_id": user_id, "workspace_id": workspace_id, "deck_id": deck["id"],
            "question": question, "answer": answer, "explanation": explanation, "written": True,
            "concept_ids": [], "concept_tags": [], "citations": [], "genre": deck["name"], "topic": None,
            "created_at": datetime.now(timezone.utc), "step": 0, "due_day": usage.local_day(usage.user_timezone(user_id)),
        }
        self.cards.insert_one(card)
        return _card_out(card)

    def edit(self, user_id: str, card_id: str, changes: dict) -> dict:
        """Change a card's text or deck. Its review schedule stays."""
        mine = {"card_id": card_id, "user_id": user_id}
        card = self.cards.find_one(mine)
        if not card:
            raise FlashcardNotFound(card_id)
        if "deck_id" in changes:
            decks.get(user_id, card.get("workspace_id"), changes["deck_id"])
        changes = {k: v for k, v in changes.items() if card.get(k) != v}
        if not card.get("written") and changes.keys() - {"deck_id"}:
            changes["edited"] = True
        if changes:
            card = self.cards.find_one_and_update(mine, {"$set": changes}, return_document=ReturnDocument.AFTER)
            if not card:
                raise FlashcardNotFound(card_id)
        return _card_out(card)

    def delete(self, user_id: str, card_id: str) -> None:
        if not self.cards.delete_one({"card_id": card_id, "user_id": user_id}).deleted_count:
            raise FlashcardNotFound(card_id)

    async def review(self, user_id: str, card_id: str, result: str, tz: Optional[str] = None) -> dict:
        current = self.cards.find_one({"card_id": card_id, "user_id": user_id}, {"step": 1, "cap_day": 1})
        if not current:
            # Same error for missing and foreign cards so ids can't be probed
            raise FlashcardNotFound(card_id)
        usage.remember_timezone(user_id, tz)
        step, due_day = next_review(current.get("step", 0), result,
                                    usage.local_day(usage.user_timezone(user_id)), current.get("cap_day"))
        card = self.cards.find_one_and_update(
            {"card_id": card_id, "user_id": user_id},
            {"$set": {"last_result": result, "last_reviewed_at": datetime.now(timezone.utc),
                      "step": step, "due_day": due_day},
             "$inc": {"review_count": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if not card:
            raise FlashcardNotFound(card_id)
        try:
            progress = progress_service.record_review(user_id, card, result, tz)
        except Exception as e:
            logger.error(f"Recording review of {card_id} failed: {e}")
            progress = None
        return {"card_id": card_id, "result": result, "review_count": card["review_count"],
                "due_day": due_day, "progress": progress}

    def add_missed_question(self, user_id: str, quiz: dict, question: dict) -> None:
        """Turn a missed quiz question into a review card due today. Missing it again resets the card."""
        today = usage.local_day(usage.user_timezone(user_id))
        options = "\n".join(f"{o['id']}. {o['text']}" for o in question.get("options", []))
        correct = next((o for o in question.get("options", []) if o["id"] == question["correct_option_id"]), None)
        self.cards.update_one(
            {"user_id": user_id, "source_question": f"{quiz['id']}:{question['id']}"},
            {"$setOnInsert": {
                "card_id": f"card_{uuid.uuid4().hex[:16]}",
                "workspace_id": quiz.get("workspace_id"),
                "concept_ids": [], "concept_tags": [],
                "question": f"{question['question']}\n\n{options}".strip(),
                "answer": f"{correct['id']}. {correct['text']}" if correct else question["correct_option_id"],
                "explanation": question.get("explanation") or "",
                "citations": question.get("citations", []),
                "genre": quiz.get("subject") or quiz["topic"],
                "topic": quiz["topic"],
                "created_at": datetime.now(timezone.utc),
            }, "$set": {"step": 0, "due_day": today}},
            upsert=True,
        )

    async def due_cards(self, user_id: str, limit: int, workspace_id: str, deck_id: Optional[str] = None) -> tuple:
        """Cards due today or earlier, oldest first. Cards made before scheduling existed have no due day: due now."""
        today = usage.local_day(usage.user_timezone(user_id))
        query = {"user_id": user_id, "workspace_id": workspace_id, "$or": [{"due_day": {"$lte": today}}, {"due_day": None}]}
        decks.sort_cards(user_id, workspace_id)
        if deck_id:
            query["deck_id"] = deck_id
        docs = self.cards.find(query).sort([("due_day", ASCENDING), ("created_at", ASCENDING)]).limit(limit)
        return [_card_out(d) for d in docs], self.cards.count_documents(query)

    async def list_cards(self, user_id: str, limit: int, workspace_id: str, deck_id: Optional[str] = None,
                         q: str = "", skip: int = 0) -> tuple:
        decks.sort_cards(user_id, workspace_id)
        query = {"user_id": user_id, "workspace_id": workspace_id}
        if deck_id:
            query["deck_id"] = deck_id
        if q.strip():
            text = {"$regex": re.escape(q.strip()), "$options": "i"}
            query["$or"] = [{"question": text}, {"answer": text}]
        # A set shares one creation time, so _id keeps the order the same from page to page
        docs = self.cards.find(query).sort([("created_at", DESCENDING), ("_id", DESCENDING)]).skip(skip).limit(limit)
        return [_card_out(d) for d in docs], self.cards.count_documents(query)


flashcard_service = FlashcardService()
