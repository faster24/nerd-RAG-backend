"""Exam study plans: an exam date and documents, paced into a daily share of chunks turned into flashcards."""
import uuid
from datetime import date, datetime, timezone
from typing import List, Optional

from fastapi import status
from pymongo import ASCENDING, ReturnDocument

from apps.documents.service import document_service
from apps.flashcards.service import flashcard_service
from apps.plans import pacing
from apps.retrieval.service import QUOTE_LENGTH, SourceBundle
from apps.usage import service as usage
from core.mongo import get_database

MAX_PLANS_PER_USER = 10


class PlanError(Exception):
    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _plans():
    return get_database()["exam_plans"]


def ensure_indexes():
    _plans().create_index([("user_id", ASCENDING), ("exam_date", ASCENDING)])


def _today(user_id: str) -> str:
    return usage.local_day(usage.user_timezone(user_id))


def _chunk_counts(doc_ids: List[str]) -> List[int]:
    # Live counts, so a deleted document simply drops out of the plan
    return [document_service.collection.count_documents({"document_id": d}) for d in doc_ids]


def _next_chunks(doc_ids: List[str], covered: int, count: int) -> List[dict]:
    """The `count` chunks after the first `covered`, walking the documents in order."""
    out, skip = [], covered
    for doc_id, n in zip(doc_ids, _chunk_counts(doc_ids)):
        if skip >= n:
            skip -= n
            continue
        cursor = (document_service.collection.find({"document_id": doc_id}, {"text": 1, "document_id": 1, "chunk_index": 1, "page": 1})
                  .sort("chunk_index", ASCENDING).skip(skip).limit(count - len(out)))
        out.extend(cursor)
        skip = 0
        if len(out) >= count:
            break
    return out


def _bundle(chunks: List[dict]) -> SourceBundle:
    filenames = document_service.get_filenames({c["document_id"] for c in chunks})
    blocks, citations = [], {}
    for i, c in enumerate(chunks, 1):
        label, text = f"S{i}", c["text"].strip()
        blocks.append(f"[{label}] From the student's notes ({filenames.get(c['document_id'], 'uploaded notes')}):\n{text}")
        citations[label] = {"chunk_id": str(c["_id"]), "doc_id": c["document_id"], "quote": text[:QUOTE_LENGTH],
                            "filename": filenames.get(c["document_id"]), "page": c.get("page"),
                            "chunk_index": c.get("chunk_index")}
    return SourceBundle(prompt_text="\n\n".join(blocks), citations=citations)


def _status(plan: dict, today: str) -> dict:
    total = sum(_chunk_counts(plan["doc_ids"]))
    covered = min(plan.get("covered", 0), total)
    due = flashcard_service.cards.count_documents({
        "user_id": plan["user_id"], "exam_id": plan["id"],
        "$or": [{"due_day": {"$lte": today}}, {"due_day": None}],
    })
    share = pacing.todays_share(total, covered, plan["exam_date"], today)
    return {
        "id": plan["id"], "name": plan["name"], "exam_date": plan["exam_date"], "doc_ids": plan["doc_ids"],
        "total_sections": total, "covered_sections": covered,
        "days_left": pacing.days_left(plan["exam_date"], today),
        "todays_share": share,
        "behind": pacing.needed_per_day(total, covered, plan["exam_date"], today) > pacing.MAX_CHUNKS_PER_SESSION,
        "done_today": plan.get("last_generated_day") == today,
        "finished": total > 0 and covered >= total,
        "exam_passed": plan["exam_date"] < today,
        "due_today": due,
    }


def create(user_id: str, name: str, exam_date: str, doc_ids: List[str], workspace_id: str) -> dict:
    today = _today(user_id)
    try:
        date.fromisoformat(exam_date)
    except ValueError:
        raise PlanError("Use a date like 2026-06-15.")
    if exam_date <= today:
        raise PlanError("The exam date must be in the future.")
    doc_ids = list(dict.fromkeys(doc_ids))
    owned = {d["id"] for d in document_service.db.metadata.find(
        {"id": {"$in": doc_ids}, "user_id": user_id, "workspace_id": workspace_id, "status": "completed"}, {"id": 1})}
    if not doc_ids or owned != set(doc_ids):
        raise PlanError("Pick one or more of your processed documents in this workspace.")
    if _plans().count_documents({"user_id": user_id}) >= MAX_PLANS_PER_USER:
        raise PlanError(f"You can have up to {MAX_PLANS_PER_USER} exam plans. Delete one to add another.", status.HTTP_409_CONFLICT)
    plan = {"id": f"plan_{uuid.uuid4().hex[:16]}", "user_id": user_id, "workspace_id": workspace_id, "name": name.strip(), "exam_date": exam_date,
            "doc_ids": doc_ids, "covered": 0, "last_generated_day": None, "created_at": datetime.now(timezone.utc)}
    _plans().insert_one(plan)
    return _status(plan, today)


def list_for(user_id: str, workspace_id: str) -> List[dict]:
    today = _today(user_id)
    return [_status(p, today) for p in _plans().find({"user_id": user_id, "workspace_id": workspace_id}).sort("exam_date", ASCENDING)]


def delete(user_id: str, plan_id: str) -> bool:
    # Cards already made stay in the review queue
    return _plans().delete_one({"id": plan_id, "user_id": user_id}).deleted_count == 1


async def make_todays_cards(user_id: str, plan_id: str) -> dict:
    today = _today(user_id)
    plan = _plans().find_one({"id": plan_id, "user_id": user_id})
    if not plan:
        raise PlanError("Exam plan not found.", status.HTTP_404_NOT_FOUND)
    total = sum(_chunk_counts(plan["doc_ids"]))
    share = pacing.todays_share(total, plan.get("covered", 0), plan["exam_date"], today)
    if plan["exam_date"] < today:
        raise PlanError("This exam has passed.")
    if share == 0:
        raise PlanError("Every section of this plan already has cards.")
    # Claim today first, so a double click can't spend two flashcard sets
    claimed = _plans().find_one_and_update(
        {"id": plan_id, "user_id": user_id, "last_generated_day": {"$ne": today}},
        {"$set": {"last_generated_day": today}}, return_document=ReturnDocument.BEFORE)
    if not claimed:
        raise PlanError("Today's cards for this plan are already made. Come back tomorrow.", status.HTTP_409_CONFLICT)
    try:
        chunks = _next_chunks(plan["doc_ids"], plan.get("covered", 0), share)
        cards = await flashcard_service.generate(
            user_id, plan["name"], topic=None, goal="Cover these sections for the exam", mode="exam",
            bundle=_bundle(chunks), extra={"exam_id": plan_id, "cap_day": pacing.cap_day(plan["exam_date"])},
            workspace_id=plan.get("workspace_id"),
        )
    except Exception:
        _plans().update_one({"id": plan_id}, {"$set": {"last_generated_day": claimed.get("last_generated_day")}})
        raise
    _plans().update_one({"id": plan_id}, {"$inc": {"covered": len(chunks)}})
    return {"plan": _status(_plans().find_one({"id": plan_id}), today), "cards": cards}
