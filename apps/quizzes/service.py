import logging
import string
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import status
from pymongo import ASCENDING, DESCENDING
from pymongo.collection import Collection

from apps.chat.llm import LLMError, llm_client, preferences
from apps.flashcards.service import flashcard_service
from apps.usage import service as usage
from apps.progress.service import progress_service
from apps.retrieval.service import MATERIAL_QUERY_CHARS, SourceBundle, material, retrieval_service
from apps.workspaces import service as workspaces
from core.mongo import get_database

logger = logging.getLogger(__name__)

DIFFICULTY_HINTS = {
    "easy": "Straightforward recall of key facts and definitions.",
    "medium": "Understanding and simple application; plausible distractors.",
    "hard": "Multi-step reasoning, application to new situations and subtle distractors.",
}

QUIZ_SYSTEM_PROMPT = """You are StudyBuddy, an expert exam writer.

Write exactly {count} multiple-choice questions. Ground them in the numbered sources below when they are relevant; if the sources are missing or unrelated, use accurate general subject knowledge instead.

Rules:
- Each question has exactly 4 options and exactly one correct answer.
- Distractors must be plausible but clearly wrong to someone who understands the topic.
- Vary which option letter is correct.
- explanation: why the correct answer is right and the most tempting wrong answer is wrong (1-3 sentences).
- sources: labels of the sources you used, e.g. ["S2"]; use [] for general knowledge.
- Difficulty: {difficulty} - {difficulty_hint}
- Never invent facts. Markdown and LaTeX ($...$) are allowed.

Respond with ONLY a JSON object, no prose:
{{"title": "short quiz title", "questions": [{{"question": "...", "options": ["...", "...", "...", "..."], "correct_option": "A", "explanation": "...", "sources": ["S1"]}}]}}

The sources are in the context block below."""


class QuizNotFound(Exception):
    pass


def _as_utc(value: datetime) -> datetime:
    # pymongo returns naive datetimes that are already in UTC
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _summary_out(quiz: dict) -> dict:
    return {
        "id": quiz["id"],
        "title": quiz["title"],
        "topic": quiz["topic"],
        "subject": quiz.get("subject"),
        "difficulty": quiz["difficulty"],
        "num_questions": len(quiz["questions"]),
        "created_at": _as_utc(quiz["created_at"]),
        "attempts_count": quiz.get("attempts_count", 0),
        "best_score": quiz.get("best_score"),
        "last_score": quiz.get("last_score"),
    }


def _detail_out(quiz: dict) -> dict:
    # Answers and explanations stay server-side until the quiz is submitted
    detail = _summary_out(quiz)
    detail["questions"] = [
        {"id": q["id"], "question": q["question"], "options": q["options"]}
        for q in quiz["questions"]
    ]
    return detail


def normalize_question(raw, index: int, bundle: SourceBundle) -> Optional[dict]:
    """Validate one LLM question; returns None if it is unusable."""
    if not isinstance(raw, dict):
        return None
    question = raw.get("question")
    if not isinstance(question, str) or not question.strip():
        return None

    # Accept options as plain strings or {"id", "text"} objects; always relabel A, B, C...
    texts, original_ids = [], []
    for option in raw.get("options") or []:
        if isinstance(option, str) and option.strip():
            texts.append(option.strip())
            original_ids.append(None)
        elif isinstance(option, dict) and isinstance(option.get("text"), str) and option["text"].strip():
            texts.append(option["text"].strip())
            original_ids.append(str(option.get("id", "")).strip().upper() or None)
    if not 3 <= len(texts) <= 5 or len(set(t.lower() for t in texts)) != len(texts):
        return None

    letters = string.ascii_uppercase[:len(texts)]
    correct = str(raw.get("correct_option") or raw.get("correct_option_id") or "").strip().upper().rstrip(".)")
    if correct in original_ids:
        correct = letters[original_ids.index(correct)]
    if correct not in letters:
        # Some models answer with the option text instead of the letter
        matches = [letters[i] for i, t in enumerate(texts) if t.lower() == correct.lower()]
        if len(matches) != 1:
            return None
        correct = matches[0]

    explanation = raw.get("explanation")
    return {
        "id": f"q{index + 1}",
        "question": question.strip(),
        "options": [{"id": letter, "text": text} for letter, text in zip(letters, texts)],
        "correct_option_id": correct,
        "explanation": explanation.strip() if isinstance(explanation, str) else "",
        "citations": bundle.resolve(raw.get("sources")),
    }


class QuizService:
    @property
    def quizzes(self) -> Collection:
        return get_database()["quizzes"]

    @property
    def attempts(self) -> Collection:
        return get_database()["quiz_attempts"]

    def ensure_indexes(self):
        self.quizzes.create_index([("id", ASCENDING)], unique=True)
        self.quizzes.create_index([("user_id", ASCENDING), ("workspace_id", ASCENDING), ("created_at", DESCENDING)])
        self.attempts.create_index([("quiz_id", ASCENDING), ("created_at", DESCENDING)])
        self.attempts.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)])

    def build_messages(self, topic: str, subject: Optional[str], difficulty: str, count: int, sources: str,
                       instructions: str = "", notes: str = "", previous: str = "") -> List[dict]:
        blocks_note, blocks = material("questions", sources, notes, previous)
        system = QUIZ_SYSTEM_PROMPT.format(
            count=count,
            difficulty=difficulty,
            difficulty_hint=DIFFICULTY_HINTS[difficulty],
        ) + blocks_note
        request = f"Topic: {topic}" + (f"\nSubject: {subject}" if subject else "")
        return [
            {"role": "system", "content": system},
            *preferences(instructions),
            *blocks,
            {"role": "user", "content": request},
        ]

    async def generate(self, user_id: str, topic: str, subject: Optional[str], difficulty: str, num_questions: int,
                       *, workspace_id: str, notes: str = "", previous: str = "") -> dict:
        """`notes` is page text to ask about; `previous` is an earlier quiz whose questions shouldn't come back."""
        query = " ".join(part for part in (subject, topic, (notes or previous)[:MATERIAL_QUERY_CHARS]) if part)
        bundle = await retrieval_service.gather_sources(user_id, query, workspace_id=workspace_id)
        result, reply = await llm_client.complete_json(
            self.build_messages(topic, subject, difficulty, num_questions, bundle.prompt_text,
                                workspaces.instructions_for(user_id, workspace_id), notes, previous),
            user_id=user_id, task="quizzes"
        )

        questions = []
        for raw in (result.get("questions") or [])[:num_questions]:
            normalized = normalize_question(raw, len(questions), bundle)
            if normalized:
                questions.append(normalized)

        if not questions:
            logger.error(f"No usable quiz questions in LLM response: {str(result)[:500]}")
            raise LLMError("The AI tutor couldn't create this quiz. Please try again.", status.HTTP_502_BAD_GATEWAY)
        if len(questions) < num_questions:
            logger.warning(f"Quiz generated {len(questions)} of {num_questions} requested questions")

        title = result.get("title")
        quiz = {
            "id": f"quiz_{uuid.uuid4().hex[:16]}",
            "user_id": user_id,
            "workspace_id": workspace_id,
            "title": title.strip()[:120] if isinstance(title, str) and title.strip() else topic[:120],
            "topic": topic,
            "subject": subject,
            "difficulty": difficulty,
            "questions": questions,
            "attempts_count": 0,
            "best_score": None,
            "last_score": None,
            "created_at": datetime.now(timezone.utc),
        }
        self.quizzes.insert_one(quiz)
        usage.mark_counted(reply.usage_id)
        return _detail_out(quiz)

    async def another(self, user_id: str, quiz_id: str) -> dict:
        """A new quiz on the same material. The old one is left as it is."""
        old = self._get_owned_quiz(quiz_id, user_id)

        def answer(q):
            return next(o["text"] for o in q["options"] if o["id"] == q["correct_option_id"])
        previous = "\n\n".join(f"Question: {q['question']}\nAnswer: {answer(q)}\n{q['explanation']}".strip() for q in old["questions"])
        return await self.generate(user_id, old["topic"], old.get("subject"), old["difficulty"], len(old["questions"]),
                                   workspace_id=old["workspace_id"], previous=previous)

    def _get_owned_quiz(self, quiz_id: str, user_id: str) -> dict:
        quiz = self.quizzes.find_one({"id": quiz_id, "user_id": user_id})
        if not quiz:
            # Same error for missing and foreign quizzes so ids can't be probed
            raise QuizNotFound(quiz_id)
        return quiz

    async def list_quizzes(self, user_id: str, limit: int, workspace_id: str) -> tuple:
        query = {"user_id": user_id, "workspace_id": workspace_id}
        docs = self.quizzes.find(query, {"questions.explanation": 0}).sort("created_at", DESCENDING).limit(limit)
        return [_summary_out(d) for d in docs], self.quizzes.count_documents(query)

    async def get_quiz(self, quiz_id: str, user_id: str) -> dict:
        return _detail_out(self._get_owned_quiz(quiz_id, user_id))

    async def submit_attempt(self, quiz_id: str, user_id: str, answers: Dict[str, str], tz: Optional[str] = None) -> dict:
        quiz = self._get_owned_quiz(quiz_id, user_id)

        results = []
        for q in quiz["questions"]:
            selected = answers.get(q["id"])
            selected = selected.strip().upper() if isinstance(selected, str) and selected.strip() else None
            results.append({
                "question_id": q["id"],
                "question": q["question"],
                "options": q["options"],
                "selected_option_id": selected,
                "correct_option_id": q["correct_option_id"],
                "is_correct": selected == q["correct_option_id"],
                "explanation": q["explanation"],
                "citations": q.get("citations", []),
            })

        score = sum(r["is_correct"] for r in results)
        total = len(results)
        percentage = round(score / total * 100, 1) if total else 0.0
        attempt = {
            "attempt_id": f"attempt_{uuid.uuid4().hex[:16]}",
            "quiz_id": quiz_id,
            "user_id": user_id,
            "answers": {r["question_id"]: r["selected_option_id"] for r in results},
            "score": score,
            "total": total,
            "percentage": percentage,
            "created_at": datetime.now(timezone.utc),
        }
        self.attempts.insert_one(attempt)

        try:
            for q, r in zip(quiz["questions"], results):
                if not r["is_correct"]:
                    flashcard_service.add_missed_question(user_id, quiz, q)
        except Exception as e:
            # The attempt is already saved; failing to schedule reviews must not lose it
            logger.error(f"Adding missed questions of {attempt['attempt_id']} to review failed: {e}")

        best = quiz.get("best_score")
        self.quizzes.update_one(
            {"id": quiz_id},
            {
                "$inc": {"attempts_count": 1},
                "$set": {"last_score": percentage, "best_score": percentage if best is None else max(best, percentage)},
            },
        )

        try:
            progress = progress_service.record_duel(user_id, quiz, attempt, tz)
        except Exception as e:
            # The attempt is already saved; a game-layer failure must not lose it
            logger.error(f"Recording duel {attempt['attempt_id']} failed: {e}")
            progress = None

        return {
            "attempt_id": attempt["attempt_id"],
            "quiz_id": quiz_id,
            "score": score,
            "total": total,
            "percentage": percentage,
            "results": results,
            "created_at": attempt["created_at"],
            "progress": progress,
        }

    async def delete_quiz(self, quiz_id: str, user_id: str):
        self._get_owned_quiz(quiz_id, user_id)
        self.quizzes.delete_one({"id": quiz_id, "user_id": user_id})
        self.attempts.delete_many({"quiz_id": quiz_id})


quiz_service = QuizService()
