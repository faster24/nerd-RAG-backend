import logging
import random
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pymongo import ASCENDING
from pymongo.collection import Collection
from pymongo.errors import DuplicateKeyError

from apps.progress import rules
from core.mongo import get_database

logger = logging.getLogger(__name__)


class CosmeticLocked(Exception):
    pass


def local_day(tz: Optional[str]) -> str:
    """The learner's calendar day; an unknown or missing timezone falls back to UTC."""
    try:
        zone = ZoneInfo(tz) if tz else timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    return datetime.now(zone).date().isoformat()


def realm_for(total: int) -> dict:
    last = len(rules.REALMS) - 1
    for i, (key, name, start) in enumerate(rules.REALMS):
        end = rules.REALMS[i + 1][2] if i < last else rules.REALM_CAP
        if total < end or i == last:
            band = (end - start) / len(rules.STAGES)
            stage = min(len(rules.STAGES) - 1, int((total - start) // band))
            stage_start = start + stage * band
            index = i * len(rules.STAGES) + stage
            return {
                "index": index,
                "key": key,
                "name": name,
                "stage": rules.STAGES[stage],
                "xp_into_stage": round(min(total, stage_start + band) - stage_start),
                "xp_for_stage": round(band),
                "next_at": round(stage_start + band) if index < len(rules.UNLOCKS) - 1 else None,
            }


def streaks(days: List[str], today: str) -> dict:
    """Current and longest runs of consecutive days. Today not yet studied doesn't break the run."""
    if not days:
        return {"current": 0, "longest": 0, "today_done": False}
    parsed = sorted({date.fromisoformat(d) for d in days})
    longest = run = 1
    for prev, cur in zip(parsed, parsed[1:]):
        run = run + 1 if cur - prev == timedelta(days=1) else 1
        longest = max(longest, run)

    day = date.fromisoformat(today)
    studied = set(parsed)
    cursor = day if day in studied else day - timedelta(days=1)
    current = 0
    while cursor in studied:
        current += 1
        cursor -= timedelta(days=1)
    return {"current": current, "longest": longest, "today_done": day in studied}


def missions_for(user_id: str, day: str) -> List[str]:
    # Seeded so the same three missions show all day, without storing them
    return random.Random(f"{user_id}:{day}").sample(sorted(rules.MISSIONS), rules.MISSIONS_PER_DAY)


def mission_progress(key: str, today_events: List[dict]) -> int:
    duels = [e["meta"] for e in today_events if e["type"] == "duel"]
    if key == "win_duel":
        return sum(d["percentage"] >= rules.VICTORY_PERCENT for d in duels)
    if key == "perfect_duel":
        return sum(d["percentage"] == 100 for d in duels)
    if key == "meditate_10":
        return sum(e["type"] == "review" for e in today_events)
    if key == "new_manual":
        return sum(e["type"] == "manual" for e in today_events)
    if key == "two_topics":
        return len({(e.get("meta") or {}).get("topic") for e in today_events
                    if e["type"] in ("duel", "review", "manual") and (e.get("meta") or {}).get("topic")})
    if key == "keep_streak":
        return int(any(e["xp"] > 0 and e["type"] != "mission" for e in today_events))
    return 0


class ProgressService:
    @property
    def events(self) -> Collection:
        return get_database()["xp_events"]

    def ensure_indexes(self):
        # Unique ref makes every award idempotent: replays and double-submits pay nothing twice
        self.events.create_index([("user_id", ASCENDING), ("type", ASCENDING), ("ref", ASCENDING)], unique=True)
        self.events.create_index([("user_id", ASCENDING), ("day", ASCENDING)])

    def _insert(self, user_id: str, type_: str, ref: str, xp: int, day: str, meta: Optional[dict] = None) -> bool:
        try:
            self.events.insert_one({
                "user_id": user_id, "type": type_, "ref": ref, "xp": xp, "day": day,
                "meta": meta or {}, "created_at": datetime.now(timezone.utc),
            })
            return True
        except DuplicateKeyError:
            return False

    def snapshot(self, user_id: str, tz: Optional[str] = None) -> dict:
        # shortcut: reads the user's whole ledger each time; fine for one learner, add a summary doc if it grows
        events = list(self.events.find({"user_id": user_id}, {"_id": 0, "created_at": 0}))
        day = local_day(tz)
        total = sum(e["xp"] for e in events)
        realm = realm_for(total)
        today_events = [e for e in events if e["day"] == day]
        done_missions = {e["ref"] for e in today_events if e["type"] == "mission"}

        missions = []
        for key in missions_for(user_id, day):
            title, goal, xp = rules.MISSIONS[key]
            missions.append({
                "key": key, "title": title, "goal": goal, "xp": xp,
                "progress": min(goal, mission_progress(key, today_events)),
                "done": f"mission:{key}:{day}" in done_missions,
            })

        streak = streaks([e["day"] for e in events if e["xp"] > 0], day)
        duels = [e["meta"] for e in events if e["type"] == "duel"]
        earned = {
            "first_blood": bool(duels),
            "flawless_victory": any(d["percentage"] == 100 for d in duels),
            "unbroken_meditation": streak["longest"] >= 7,
            "wanderer": len({d.get("subject") or d.get("topic") for d in duels} - {None}) >= 3,
            "library_keeper": get_database()["metadata"].count_documents({"user_id": user_id}) >= 5,
            "elder_slayer": any(d.get("difficulty") == "hard" and d["percentage"] >= rules.VICTORY_PERCENT for d in duels),
            "diligent_disciple": sum(e["type"] == "review" for e in events) >= 100,
            "breakthrough": total >= rules.REALMS[1][2],
        }

        unlocked = [{"slot": slot, "id": item, "unlocked_at": index}
                    for index, items in rules.UNLOCKS.items() for slot, item in items]
        for item in unlocked:
            item["unlocked"] = item["unlocked_at"] <= realm["index"]
        user = get_database()["users"].find_one({"uid": user_id}, {"equipped": 1}) or {}
        owned = {(i["slot"], i["id"]) for i in unlocked if i["unlocked"]}
        equipped = {**rules.DEFAULT_EQUIPPED, **(user.get("equipped") or {})}
        # A choice that is no longer owned (rules changed) falls back to the default
        equipped = {s: v if v is None or (s, v) in owned else rules.DEFAULT_EQUIPPED[s] for s, v in equipped.items()}

        return {
            "xp": total,
            "day": day,
            "realm": realm,
            "streak": streak,
            "missions": missions,
            "badges": [{"key": k, "name": rules.BADGES[k], "earned": v} for k, v in earned.items()],
            "cosmetics": unlocked,
            "equipped": equipped,
        }

    def _record(self, user_id: str, tz: Optional[str], awards: List[tuple]) -> dict:
        """Insert awards, pay any missions they complete, and report what changed for the UI to celebrate."""
        before = self.snapshot(user_id, tz)
        day = before["day"]
        for type_, ref, xp, meta in awards:
            self._insert(user_id, type_, ref, xp, day, meta)

        mid = self.snapshot(user_id, tz)
        for m in mid["missions"]:
            if m["progress"] >= m["goal"] and not m["done"]:
                self._insert(user_id, "mission", f"mission:{m['key']}:{day}", m["xp"], day, {"key": m["key"]})

        after = self.snapshot(user_id, tz)
        had_badges = {b["key"] for b in before["badges"] if b["earned"]}
        had_missions = {m["key"] for m in before["missions"] if m["done"]}
        had_items = {(c["slot"], c["id"]) for c in before["cosmetics"] if c["unlocked"]}
        return {
            "xp_gained": after["xp"] - before["xp"],
            "breakthrough": after["realm"] if after["realm"]["index"] > before["realm"]["index"] else None,
            "badges": [b for b in after["badges"] if b["earned"] and b["key"] not in had_badges],
            "missions": [m for m in after["missions"] if m["done"] and m["key"] not in had_missions],
            "unlocked": [c for c in after["cosmetics"] if c["unlocked"] and (c["slot"], c["id"]) not in had_items],
            "progress": after,
        }

    def record_duel(self, user_id: str, quiz: dict, attempt: dict, tz: Optional[str]) -> dict:
        previous = self.events.find({"user_id": user_id, "type": "duel", "meta.quiz_id": quiz["id"]}, {"meta.correct": 1})
        best = max((e["meta"]["correct"] for e in previous), default=0)
        score, percentage = attempt["score"], attempt["percentage"]
        awards = [(
            "duel", attempt["attempt_id"], rules.XP_PER_CORRECT * max(0, score - best),
            {"quiz_id": quiz["id"], "correct": score, "total": attempt["total"], "percentage": percentage,
             "difficulty": quiz.get("difficulty"), "topic": quiz.get("topic"), "subject": quiz.get("subject")},
        )]
        if percentage >= rules.VICTORY_PERCENT:
            awards.append(("victory", f"quiz:{quiz['id']}:victory", rules.VICTORY_XP, {"quiz_id": quiz["id"]}))
        return self._record(user_id, tz, awards)

    def record_review(self, user_id: str, card: dict, result: str, tz: Optional[str]) -> dict:
        day = local_day(tz)
        paid_today = self.events.count_documents({"user_id": user_id, "type": "review", "day": day, "xp": {"$gt": 0}})
        xp = rules.REVIEW_XP if paid_today < rules.REVIEW_DAILY_CAP else 0
        meta = {"card_id": card["card_id"], "result": result, "topic": card.get("topic") or card.get("genre")}
        # One paid review per card per day; re-rating the same card the same day pays nothing
        return self._record(user_id, tz, [("review", f"review:{card['card_id']}:{day}", xp, meta)])

    def record_manual(self, user_id: str, ref: str, topic: Optional[str], tz: Optional[str]) -> Optional[dict]:
        # The game layer must never break generation, so failures are only logged
        try:
            return self._record(user_id, tz, [("manual", ref, 0, {"topic": topic})])
        except Exception as e:
            logger.error(f"Recording manual {ref} failed: {e}")
            return None

    def equip(self, user_id: str, changes: Dict[str, Optional[str]], tz: Optional[str]) -> dict:
        progress = self.snapshot(user_id, tz)
        owned = {(c["slot"], c["id"]) for c in progress["cosmetics"] if c["unlocked"]}
        for slot, item in changes.items():
            if item is not None and (slot, item) not in owned:
                raise CosmeticLocked(f"{slot} '{item}' is not unlocked yet")
            if item is None and slot in ("robe", "weapon"):
                raise CosmeticLocked(f"The {slot} slot can't be empty")
        if changes:
            get_database()["users"].update_one(
                {"uid": user_id}, {"$set": {f"equipped.{slot}": item for slot, item in changes.items()}}
            )
        return self.snapshot(user_id, tz)


progress_service = ProgressService()
