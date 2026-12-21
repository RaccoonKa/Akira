from collections import deque
from datetime import datetime
import hashlib
import json
import os
import re
import threading
import time
import uuid

from core.logger import get_logger, get_trace_id, sanitize_log_text, trace_context
from core.utils.config import get_user_data_path

logger = get_logger("memory")

MEMORY_VERSION = 3

MEMORY_CATEGORIES = (
    "identity",
    "tech_and_projects",
    "preferences_and_style",
    "goals_and_context",
    "relationship_with_akira",
)

CATEGORY_TITLES = {
    "identity": "Личность и база",
    "tech_and_projects": "Технологии, железо и проекты",
    "preferences_and_style": "Вкусы, привычки и стиль",
    "goals_and_context": "Цели и контекст",
    "relationship_with_akira": "Отношения с Акирой",
}

MAX_ITEMS_PER_CATEGORY = 12
MAX_TOTAL_ITEMS = 50
MAX_OPEN_LOOPS = 10
DEFAULT_OPEN_LOOP_TTL_HOURS = 72.0
OPEN_LOOP_REMIND_COOLDOWN_SECONDS = 6 * 3600.0
MAX_CHRONICLE_DAYS = 21
MAX_CHRONICLE_ENTRIES_PER_DAY = 6

BACKGROUND_PRIMARY_MODEL = "deepseek/deepseek-v4.1-flash-1214"
BACKGROUND_FALLBACK_MODELS = (
    "deepseek/deepseek-v4-flash-0731",
    "deepseek/deepseek-chat",
)
BACKGROUND_FALLBACK_MODEL = BACKGROUND_FALLBACK_MODELS[0]
BACKGROUND_EXTRACTION_MAX_TOKENS = 2600
DEFAULT_QUEUE_CONCURRENCY = 1
DEFAULT_QUEUE_ITEM_DELAY_SEC = 0.2
MAX_EXTRACTION_ATTEMPTS = 2
RETRY_BASE_DELAY_SEC = 1.5
PROCESSED_FINGERPRINT_TTL_SEC = 3600.0
MAX_PROCESSED_FINGERPRINTS = 512

_NON_RETRYABLE_AUTH_MARKERS = (
    "401",
    "402",
    "unauthorized",
    "invalid api key",
    "incorrect api key",
    "payment required",
    "insufficient",
    "balance",
    "credit",
    "quota",
)


def _empty_categories() -> dict[str, list[str]]:
    return {cat: [] for cat in MEMORY_CATEGORIES}


def _normalize_item(text: str) -> str:
    cleaned = str(text or "").strip().strip(" .\"'«»*-•")
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:]


def _classify_fact_category(text: str) -> str:
    low = str(text or "").lower()
    if any(kw in low for kw in (
        "python", "c#", "c++", "js", "ts", "linux", "windows", "mint",
        "проект", "код", "гит", "github", "видеокарт", "gpu", "cpu", "сервер", "vps",
    )):
        return "tech_and_projects"
    if any(kw in low for kw in ("зовут", "имя", "город", "живёт", "живет", "лет", "учит", "работает", "професс")):
        return "identity"
    if any(kw in low for kw in ("акир", "аки", "создател", "отношен", "вместе с", "шутк")):
        return "relationship_with_akira"
    if any(kw in low for kw in ("любит", "нравится", "музык", "игр", "предпочит", "кофе", "стиль", "привыч")):
        return "preferences_and_style"
    return "goals_and_context"


def _extract_json_object(raw_text: str) -> dict | None:
    text = str(raw_text or "").strip()
    if not text:
        return None
    text = re.sub(r"```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = text.replace("```", "").strip()
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception as exc:
        logger.debug("Memory JSON extraction failed: %s", exc)
        return None


def _topic_stems(text: str) -> tuple[set[str], set[str]]:
    tokens = re.findall(r"[a-zа-яё0-9]+", str(text or "").lower())
    stems: set[str] = set()
    digits: set[str] = set()
    for tok in tokens:
        if tok.isdigit():
            digits.add(tok)
            continue
        if len(tok) <= 2:
            continue
        if len(tok) == 4 and tok[-1] in "аяуюыиео":
            stems.add(tok[:3])
        elif len(tok) >= 4:
            stems.add(tok[:4])
        else:
            stems.add(tok)
    return stems, digits


def _topics_match(a: str, b: str) -> bool:
    a_low = _normalize_item(a).lower()
    b_low = _normalize_item(b).lower()
    if not a_low or not b_low:
        return False
    if a_low == b_low or a_low in b_low or b_low in a_low:
        return True
    stems_a, digits_a = _topic_stems(a_low)
    stems_b, digits_b = _topic_stems(b_low)
    if digits_a and digits_b and digits_a != digits_b:
        return False
    if not stems_a or not stems_b:
        return False
    common = stems_a & stems_b
    needed = 2 if min(len(stems_a), len(stems_b)) >= 2 else 1
    return len(common) >= needed


_GENERIC_FACT_STEMS = frozenset({
    "люб", "нрав", "обож", "пред", "испо", "рабо", "пише", "учит",
    "живе", "живё", "план", "хоче", "имее", "счит", "поль", "осно",
})


def _extract_fact_key_prefix(text: str) -> str:
    cleaned = _normalize_item(text)
    for sep in (" — ", " - ", ": "):
        if sep in cleaned:
            prefix = cleaned.split(sep, 1)[0].strip().lower()
            if len(prefix) >= 4:
                return prefix
    return ""


def _items_semantically_match(a: str, b: str) -> bool:
    a_low = _normalize_item(a).lower()
    b_low = _normalize_item(b).lower()
    if not a_low or not b_low:
        return False
    if a_low == b_low:
        return True
    if min(len(a_low), len(b_low)) >= 8 and (a_low in b_low or b_low in a_low):
        return True
    stems_a, digits_a = _topic_stems(a_low)
    stems_b, digits_b = _topic_stems(b_low)
    if digits_a and digits_b and digits_a != digits_b:
        return False
    spec_a = stems_a - _GENERIC_FACT_STEMS
    spec_b = stems_b - _GENERIC_FACT_STEMS
    if not spec_a or not spec_b:
        return False
    common = spec_a & spec_b
    needed = 2 if min(len(spec_a), len(spec_b)) >= 2 else 1
    return len(common) >= needed


def _notify_telegram_memory_sync():
    try:
        from services.telegram.telegram_bot import push_context_snapshot_to_server
        push_context_snapshot_to_server()
    except Exception as exc:
        logger.debug("Telegram memory snapshot sync skipped: %s", exc)


def _is_valid_portrait_summary(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    if re.fullmatch(r"[\s.…\-—–,;:/\\]+", s):
        return False
    alnum = re.findall(r"[а-яА-ЯёЁa-zA-Z0-9]", s)
    return len(alnum) >= 8


class MemoryManager:
    def __init__(self):
        self.memory_dir = get_user_data_path("memory")
        self.memory_file = os.path.join(self.memory_dir, "user_memory.json")
        self.lock = threading.RLock()
        self._portrait_summary = ""
        self._categories: dict[str, list[str]] = _empty_categories()
        self._open_loops: list[dict] = []
        self._chronicle: list[dict] = []
        self._ensure_queue_state()
        self._migrate_old_files()
        self._load_portrait()

    def _ensure_queue_state(self) -> None:
        if not hasattr(self, "lock") or self.lock is None:
            self.lock = threading.RLock()
        if not hasattr(self, "_queue_lock") or self._queue_lock is None:
            self._queue_lock = threading.Lock()
        if not hasattr(self, "_extraction_queue"):
            self._extraction_queue = deque()
        if not hasattr(self, "_in_flight_fingerprints"):
            self._in_flight_fingerprints: set[str] = set()
        if not hasattr(self, "_processed_fingerprints"):
            self._processed_fingerprints: dict[str, float] = {}
        if not hasattr(self, "_queue_worker_thread"):
            self._queue_worker_thread: threading.Thread | None = None
        if not hasattr(self, "_queue_idle_event"):
            self._queue_idle_event = threading.Event()
            self._queue_idle_event.set()
        if not hasattr(self, "_queue_delay_sec"):
            self._queue_delay_sec = DEFAULT_QUEUE_ITEM_DELAY_SEC
        if not hasattr(self, "_max_extraction_attempts"):
            self._max_extraction_attempts = MAX_EXTRACTION_ATTEMPTS
        if not hasattr(self, "_retry_base_delay_sec"):
            self._retry_base_delay_sec = RETRY_BASE_DELAY_SEC
        if not hasattr(self, "_concurrency_semaphore"):
            self._concurrency_semaphore = threading.Semaphore(DEFAULT_QUEUE_CONCURRENCY)

    def _migrate_old_files(self):
        old_candidates = [
            get_user_data_path("user_memory.json"),
            get_user_data_path("configs", "user_memory.json"),
        ]
        os.makedirs(self.memory_dir, exist_ok=True)

        for old_path in old_candidates:
            if os.path.exists(old_path) and os.path.abspath(old_path) != os.path.abspath(self.memory_file):
                try:
                    with open(old_path, "r", encoding="utf-8") as f:
                        old_data = json.load(f)
                    if not os.path.exists(self.memory_file):
                        with open(self.memory_file, "w", encoding="utf-8") as cur_f:
                            json.dump(old_data, cur_f, ensure_ascii=False, indent=4)
                    os.remove(old_path)
                except Exception as e:
                    logger.warning("Memory migration warning: %s", sanitize_log_text(e))

    def _build_fallback_summary_unlocked(self) -> str:
        items = self._flatten_items_unlocked()
        if not items:
            return ""
        joined = ". ".join(items[:6])
        if len(joined) > 600:
            joined = joined[:597].rsplit(" ", 1)[0] + "..."
        return joined + ("." if not joined.endswith((".", "!", "?", "...")) else "")

    def _flatten_items_unlocked(self) -> list[str]:
        all_items: list[str] = []
        for cat in MEMORY_CATEGORIES:
            all_items.extend(self._categories.get(cat, []))
        return all_items

    def _prune_open_loops_unlocked(self, now: float | None = None) -> bool:
        if not hasattr(self, "_open_loops"):
            self._open_loops = []
        ts = time.time() if now is None else float(now)
        valid: list[dict] = []
        changed = False
        for item in self._open_loops:
            if not isinstance(item, dict):
                changed = True
                continue
            topic = _normalize_item(item.get("topic") or "")
            if not topic:
                changed = True
                continue
            expires_at = float(item.get("expires_at") or 0.0)
            if expires_at <= ts:
                changed = True
                continue
            status = str(item.get("status") or "open").strip().lower()
            if status not in ("open", "closed"):
                status = "open"
            valid.append({
                "id": str(item.get("id") or uuid.uuid4().hex[:8]),
                "topic": topic[:140],
                "context": str(item.get("context") or "").strip()[:240],
                "created_at": float(item.get("created_at") or ts),
                "expires_at": expires_at,
                "last_reminded_at": float(item.get("last_reminded_at") or 0.0),
                "status": status,
            })

        active = [x for x in valid if x["status"] == "open"]
        closed = [x for x in valid if x["status"] == "closed"]
        if len(active) > MAX_OPEN_LOOPS:
            active = sorted(active, key=lambda x: x["created_at"])[-MAX_OPEN_LOOPS:]
            changed = True
        if len(closed) > MAX_OPEN_LOOPS:
            closed = sorted(closed, key=lambda x: x["created_at"])[-MAX_OPEN_LOOPS:]
            changed = True

        self._open_loops = active + closed
        return changed

    def _prune_chronicle_unlocked(self) -> bool:
        if not hasattr(self, "_chronicle"):
            self._chronicle = []
        by_date: dict[str, list[str]] = {}
        changed = False
        for day in self._chronicle:
            if not isinstance(day, dict):
                changed = True
                continue
            date_str = str(day.get("date") or "").strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
                changed = True
                continue
            raw_entries = day.get("entries")
            if not isinstance(raw_entries, list):
                changed = True
                continue
            bucket = by_date.setdefault(date_str, [])
            seen_low = {e.lower() for e in bucket}
            for raw_entry in raw_entries:
                norm = _normalize_item(raw_entry)
                if not norm:
                    continue
                if len(norm) > 120:
                    norm = norm[:117].rstrip() + "..."
                if norm.lower() not in seen_low:
                    bucket.append(norm)
                    seen_low.add(norm.lower())
            if len(bucket) > MAX_CHRONICLE_ENTRIES_PER_DAY:
                by_date[date_str] = bucket[-MAX_CHRONICLE_ENTRIES_PER_DAY:]
                changed = True

        sorted_dates = sorted(d for d, entries in by_date.items() if entries)
        if len(sorted_dates) > MAX_CHRONICLE_DAYS:
            sorted_dates = sorted_dates[-MAX_CHRONICLE_DAYS:]
            changed = True
        self._chronicle = [{"date": d, "entries": by_date[d]} for d in sorted_dates]
        return changed

    def _enforce_limits_unlocked(self):
        for cat in MEMORY_CATEGORIES:
            items = self._categories.get(cat, [])
            if len(items) > MAX_ITEMS_PER_CATEGORY:
                self._categories[cat] = items[-MAX_ITEMS_PER_CATEGORY:]

        total = sum(len(self._categories[c]) for c in MEMORY_CATEGORIES)
        while total > MAX_TOTAL_ITEMS:
            longest_cat = max(MEMORY_CATEGORIES, key=lambda c: len(self._categories[c]))
            if not self._categories[longest_cat]:
                break
            self._categories[longest_cat].pop(0)
            total -= 1

        self._prune_open_loops_unlocked()
        self._prune_chronicle_unlocked()

    def _load_portrait(self):
        with self.lock:
            categories = _empty_categories()
            summary = ""
            open_loops: list[dict] = []
            chronicle: list[dict] = []
            needs_migration_save = False

            if os.path.exists(self.memory_file):
                try:
                    with open(self.memory_file, "r", encoding="utf-8") as f:
                        data = json.load(f)

                    if isinstance(data, dict) and isinstance(data.get("categories"), dict):
                        raw_cats = data["categories"]
                        for cat in MEMORY_CATEGORIES:
                            raw_list = raw_cats.get(cat, [])
                            if isinstance(raw_list, list):
                                seen = {x.lower() for cats in categories.values() for x in cats}
                                for raw_item in raw_list:
                                    norm = _normalize_item(raw_item)
                                    if norm and norm.lower() not in seen:
                                        categories[cat].append(norm)
                                        seen.add(norm.lower())
                        summary = str(data.get("portrait_summary") or "").strip()
                        raw_loops = data.get("open_loops")
                        if isinstance(raw_loops, list):
                            open_loops = list(raw_loops)
                        raw_chronicle = data.get("chronicle")
                        if isinstance(raw_chronicle, list):
                            chronicle = list(raw_chronicle)
                        if data.get("version") != MEMORY_VERSION:
                            needs_migration_save = True
                    else:
                        raw_facts = data if isinstance(data, list) else (data.get("facts", []) if isinstance(data, dict) else [])
                        seen_low: set[str] = set()
                        for raw_item in raw_facts:
                            norm = _normalize_item(raw_item)
                            if norm and norm.lower() not in seen_low:
                                cat = _classify_fact_category(norm)
                                categories[cat].append(norm)
                                seen_low.add(norm.lower())
                        needs_migration_save = True
                except Exception as e:
                    logger.warning("Memory load error: %s", sanitize_log_text(e))

            self._categories = categories
            self._open_loops = open_loops
            self._chronicle = chronicle
            pruned_loops = self._prune_open_loops_unlocked()
            pruned_chron = self._prune_chronicle_unlocked()
            self._enforce_limits_unlocked()
            self._portrait_summary = summary if _is_valid_portrait_summary(summary) else self._build_fallback_summary_unlocked()

            if needs_migration_save or pruned_loops or pruned_chron:
                self._save_portrait_unlocked()

    def _save_portrait_unlocked(self):
        self._prune_open_loops_unlocked()
        self._prune_chronicle_unlocked()
        os.makedirs(self.memory_dir, exist_ok=True)
        payload = {
            "version": MEMORY_VERSION,
            "portrait_summary": self._portrait_summary,
            "categories": {cat: list(self._categories.get(cat, [])) for cat in MEMORY_CATEGORIES},
            "open_loops": [dict(x) for x in self._open_loops],
            "chronicle": [{"date": d["date"], "entries": list(d["entries"])} for d in self._chronicle],
        }
        try:
            with open(self.memory_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=4)
        except Exception as e:
            logger.error("Memory save error: %s", sanitize_log_text(e))

    def reload(self):
        self._load_portrait()

    @property
    def facts(self) -> list[str]:
        with self.lock:
            return self._flatten_items_unlocked()

    @facts.setter
    def facts(self, values: list[str]):
        with self.lock:
            self._categories = _empty_categories()
            seen: set[str] = set()
            for raw_item in (values or []):
                norm = _normalize_item(raw_item)
                if norm and norm.lower() not in seen:
                    self._categories[_classify_fact_category(norm)].append(norm)
                    seen.add(norm.lower())
            self._enforce_limits_unlocked()
            self._portrait_summary = self._build_fallback_summary_unlocked()

    def get_portrait_snapshot(self) -> dict:
        with self.lock:
            self._prune_open_loops_unlocked()
            self._prune_chronicle_unlocked()
            return {
                "version": MEMORY_VERSION,
                "portrait_summary": self._portrait_summary,
                "categories": {cat: list(self._categories.get(cat, [])) for cat in MEMORY_CATEGORIES},
                "open_loops": [dict(x) for x in self._open_loops],
                "chronicle": [{"date": d["date"], "entries": list(d["entries"])} for d in self._chronicle],
            }

    def get_active_open_loops(self) -> list[dict]:
        with self.lock:
            now = time.time()
            self._prune_open_loops_unlocked(now)
            return [dict(x) for x in self._open_loops if x.get("status") == "open" and x.get("expires_at", 0.0) > now]

    def _remove_item_unlocked(self, target_text: str) -> bool:
        target_low = str(target_text or "").strip().strip(" .\"'«»*-•").lower()
        if not target_low:
            return False
        removed = False
        for cat in MEMORY_CATEGORIES:
            current = self._categories.get(cat, [])
            filtered = [item for item in current if item.strip().strip(" .\"'«»*-•").lower() != target_low]
            if len(filtered) != len(current):
                self._categories[cat] = filtered
                removed = True
        if removed:
            return True
        for cat in MEMORY_CATEGORIES:
            current = self._categories.get(cat, [])
            filtered = [item for item in current if not _items_semantically_match(item, target_text)]
            if len(filtered) != len(current):
                self._categories[cat] = filtered
                removed = True
        return removed

    def _remove_contradicting_item_unlocked(self, category: str, new_item: str) -> bool:
        new_prefix = _extract_fact_key_prefix(new_item)
        removed = False
        if new_prefix:
            for cat in MEMORY_CATEGORIES:
                current = self._categories.get(cat, [])
                filtered = [item for item in current if _extract_fact_key_prefix(item) != new_prefix]
                if len(filtered) != len(current):
                    self._categories[cat] = filtered
                    removed = True
        current_cat = self._categories.get(category, [])
        filtered_cat = []
        for item in current_cat:
            if _items_semantically_match(item, new_item):
                removed = True
                continue
            filtered_cat.append(item)
        if len(filtered_cat) != len(current_cat):
            self._categories[category] = filtered_cat
        return removed

    def _item_exists_unlocked(self, item_text: str) -> bool:
        target_low = item_text.strip().lower()
        for cat in MEMORY_CATEGORIES:
            if any(existing.strip().lower() == target_low for existing in self._categories.get(cat, [])):
                return True
        return False

    def add_fact(self, fact: str, category: str | None = None, push_sync: bool = True) -> bool:
        norm = _normalize_item(fact)
        if not norm:
            return False
        target_cat = category if category in MEMORY_CATEGORIES else _classify_fact_category(norm)

        changed = False
        with self.lock:
            if not self._item_exists_unlocked(norm):
                self._categories[target_cat].append(norm)
                self._enforce_limits_unlocked()
                if not self._portrait_summary:
                    self._portrait_summary = self._build_fallback_summary_unlocked()
                self._save_portrait_unlocked()
                changed = True

        if changed and push_sync:
            _notify_telegram_memory_sync()
        return changed

    def set_portrait_summary(self, summary: str, push_sync: bool = True) -> str:
        cleaned = str(summary or "").strip()[:800]
        with self.lock:
            self._portrait_summary = cleaned
            self._save_portrait_unlocked()
        if push_sync:
            _notify_telegram_memory_sync()
        return cleaned

    def update_item(
        self,
        old_text: str,
        new_text: str,
        category: str | None = None,
        new_category: str | None = None,
        push_sync: bool = True,
    ) -> bool:
        norm_new = _normalize_item(new_text)
        if not norm_new or len(norm_new) > 180:
            return False
        old_low = str(old_text or "").strip().strip(" .\"'«»*-•").lower()
        if not old_low:
            return False
        updated = False
        with self.lock:
            source_cat = category if category in MEMORY_CATEGORIES else None
            found_cat = None
            found_idx = -1
            search_cats = (source_cat,) if source_cat else MEMORY_CATEGORIES
            for cat in search_cats:
                for idx, item in enumerate(self._categories.get(cat, [])):
                    if item.strip().strip(" .\"'«»*-•").lower() == old_low:
                        found_cat = cat
                        found_idx = idx
                        break
                if found_idx != -1:
                    break
            if found_idx == -1:
                return False
            target_cat = new_category if new_category in MEMORY_CATEGORIES else found_cat
            if norm_new.lower() != old_low and self._item_exists_unlocked(norm_new):
                return False
            if target_cat == found_cat:
                self._categories[found_cat][found_idx] = norm_new
            else:
                self._categories[found_cat].pop(found_idx)
                self._categories[target_cat].append(norm_new)
            self._enforce_limits_unlocked()
            if not self._portrait_summary:
                self._portrait_summary = self._build_fallback_summary_unlocked()
            self._save_portrait_unlocked()
            updated = True
        if updated and push_sync:
            _notify_telegram_memory_sync()
        return updated

    def remove_item(self, item_text: str, category: str | None = None, push_sync: bool = True) -> bool:
        removed = False
        with self.lock:
            if category and category in MEMORY_CATEGORIES:
                target_low = str(item_text or "").strip().strip(" .\"'«»*-•").lower()
                before = len(self._categories[category])
                self._categories[category] = [
                    x for x in self._categories[category]
                    if x.strip().strip(" .\"'«»*-•").lower() != target_low
                ]
                removed = len(self._categories[category]) != before
            if not removed:
                removed = self._remove_item_unlocked(item_text)
            if removed:
                self._portrait_summary = self._build_fallback_summary_unlocked()
                self._save_portrait_unlocked()

        if removed and push_sync:
            _notify_telegram_memory_sync()
        return removed

    def _open_loop_unlocked(self, topic: str, context: str = "", ttl_hours: float = DEFAULT_OPEN_LOOP_TTL_HOURS) -> dict | None:
        norm_topic = _normalize_item(topic)[:140]
        if not norm_topic:
            return None
        now = time.time()
        self._prune_open_loops_unlocked(now)
        for existing in self._open_loops:
            if existing.get("status") == "open" and _topics_match(existing.get("topic", ""), norm_topic):
                return None

        try:
            hours = float(ttl_hours) if ttl_hours is not None else DEFAULT_OPEN_LOOP_TTL_HOURS
        except Exception as exc:
            logger.debug("Invalid open loop ttl_hours %r (%s), using default", ttl_hours, exc)
            hours = DEFAULT_OPEN_LOOP_TTL_HOURS
        if hours <= 0:
            hours = DEFAULT_OPEN_LOOP_TTL_HOURS

        loop_obj = {
            "id": uuid.uuid4().hex[:8],
            "topic": norm_topic,
            "context": str(context or "").strip()[:240],
            "created_at": now,
            "expires_at": now + hours * 3600.0,
            "last_reminded_at": 0.0,
            "status": "open",
        }
        self._open_loops.append(loop_obj)
        self._prune_open_loops_unlocked(now)
        return dict(loop_obj)

    def add_open_loop(
        self,
        topic: str,
        context: str = "",
        ttl_hours: float = DEFAULT_OPEN_LOOP_TTL_HOURS,
        push_sync: bool = True,
    ) -> dict | None:
        created = None
        with self.lock:
            created = self._open_loop_unlocked(topic, context=context, ttl_hours=ttl_hours)
            if created is not None:
                self._save_portrait_unlocked()
        if created is not None and push_sync:
            _notify_telegram_memory_sync()
        return created

    def _close_open_loop_unlocked(self, topic_or_id: str) -> bool:
        needle = str(topic_or_id or "").strip()
        if not needle:
            return False
        closed_any = False
        now = time.time()
        self._prune_open_loops_unlocked(now)
        for item in self._open_loops:
            if item.get("status") != "open":
                continue
            if item.get("id") == needle or _topics_match(item.get("topic", ""), needle):
                item["status"] = "closed"
                closed_any = True
        return closed_any

    def close_open_loop(self, topic_or_id: str, push_sync: bool = True) -> bool:
        closed = False
        with self.lock:
            closed = self._close_open_loop_unlocked(topic_or_id)
            if closed:
                self._save_portrait_unlocked()
        if closed and push_sync:
            _notify_telegram_memory_sync()
        return closed

    def _add_chronicle_entry_unlocked(self, entry_text: str, date_str: str | None = None) -> bool:
        norm = _normalize_item(entry_text)
        if not norm:
            return False
        if len(norm) > 120:
            norm = norm[:117].rstrip() + "..."
        target_date = date_str or datetime.now().strftime("%Y-%m-%d")
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", target_date):
            target_date = datetime.now().strftime("%Y-%m-%d")

        target_day = None
        for day in self._chronicle:
            if day.get("date") == target_date:
                target_day = day
                break
        if target_day is None:
            target_day = {"date": target_date, "entries": []}
            self._chronicle.append(target_day)

        existing_low = {str(x).strip().lower() for x in target_day["entries"]}
        if norm.lower() in existing_low:
            return False

        target_day["entries"].append(norm)
        self._prune_chronicle_unlocked()
        return True

    def add_chronicle_entry(self, entry_text: str, date_str: str | None = None, push_sync: bool = True) -> bool:
        added = False
        with self.lock:
            added = self._add_chronicle_entry_unlocked(entry_text, date_str=date_str)
            if added:
                self._save_portrait_unlocked()
        if added and push_sync:
            _notify_telegram_memory_sync()
        return added

    def clear_memory(self):
        with self.lock:
            self._categories = _empty_categories()
            self._portrait_summary = ""
            self._open_loops = []
            self._chronicle = []
            self._save_portrait_unlocked()
        _notify_telegram_memory_sync()

    def _apply_single_portrait_op_unlocked(self, op: dict) -> tuple[bool, str]:
        if not isinstance(op, dict):
            return False, "NONE"
        action = str(op.get("action") or "NONE").strip().upper()
        if action not in ("ADD", "UPDATE", "REMOVE"):
            return False, "NONE"

        raw_cat = str(op.get("category") or "").strip().lower()
        old_item = str(op.get("old_item") or "").strip()
        new_item = _normalize_item(op.get("new_item") or "")

        changed = False
        if action == "REMOVE":
            target_old = old_item or new_item
            if target_old:
                changed = self._remove_item_unlocked(target_old)
        elif action == "UPDATE":
            if not new_item or len(new_item) > 180:
                return False, action
            cat = raw_cat if raw_cat in MEMORY_CATEGORIES else _classify_fact_category(new_item)
            if old_item:
                if self._remove_item_unlocked(old_item):
                    changed = True
            else:
                if self._remove_contradicting_item_unlocked(cat, new_item):
                    changed = True
            if not self._item_exists_unlocked(new_item):
                self._categories[cat].append(new_item)
                changed = True
        elif action == "ADD":
            if not new_item or len(new_item) > 180:
                return False, action
            cat = raw_cat if raw_cat in MEMORY_CATEGORIES else _classify_fact_category(new_item)
            if not self._item_exists_unlocked(new_item):
                self._remove_contradicting_item_unlocked(cat, new_item)
                self._categories[cat].append(new_item)
                changed = True

        return changed, action

    def _apply_portrait_action_unlocked(self, parsed: dict) -> bool:
        raw_ops = parsed.get("operations")
        ops: list[dict] = []
        if isinstance(raw_ops, list) and raw_ops:
            ops = [op for op in raw_ops[:5] if isinstance(op, dict)]
        else:
            ops = [parsed]

        changed = False
        saw_remove = False
        for op in ops:
            op_changed, op_action = self._apply_single_portrait_op_unlocked(op)
            if op_changed:
                changed = True
                if op_action == "REMOVE":
                    saw_remove = True

        new_summary = str(parsed.get("portrait_summary") or "").strip()
        if changed:
            self._enforce_limits_unlocked()
            if _is_valid_portrait_summary(new_summary):
                self._portrait_summary = new_summary[:800]
            elif not _is_valid_portrait_summary(self._portrait_summary) or saw_remove:
                self._portrait_summary = self._build_fallback_summary_unlocked()

        return changed

    def _apply_extraction_result(self, parsed: dict, context_hint: str = "") -> bool:
        if not isinstance(parsed, dict):
            return False

        changed = False
        with self.lock:
            if self._apply_portrait_action_unlocked(parsed):
                changed = True

            raw_loop = parsed.get("open_loop")
            if isinstance(raw_loop, dict):
                loop_action = str(raw_loop.get("action") or "NONE").strip().upper()
                loop_topic = str(raw_loop.get("topic") or "").strip()
                if loop_action == "OPEN" and loop_topic:
                    if self._open_loop_unlocked(
                        loop_topic,
                        context=context_hint,
                        ttl_hours=raw_loop.get("ttl_hours", DEFAULT_OPEN_LOOP_TTL_HOURS),
                    ) is not None:
                        changed = True
                elif loop_action == "CLOSE" and loop_topic:
                    if self._close_open_loop_unlocked(loop_topic):
                        changed = True

            chron_entry = parsed.get("chronicle_entry")
            if isinstance(chron_entry, str) and chron_entry.strip():
                if chron_entry.strip().lower() != "null":
                    if self._add_chronicle_entry_unlocked(chron_entry):
                        changed = True

            if changed:
                self._save_portrait_unlocked()

        if changed:
            _notify_telegram_memory_sync()
        return changed

    def _apply_portrait_action(self, parsed: dict) -> bool:
        return self._apply_extraction_result(parsed)

    def apply_remote_portrait_ops(self, ops: list[dict]) -> int:
        if not isinstance(ops, (list, tuple)) or not ops:
            return 0

        indexed_ops: list[tuple[int, int, int, dict]] = []
        for idx, raw_op in enumerate(ops):
            if not isinstance(raw_op, dict):
                continue
            raw_id = raw_op.get("id")
            if raw_id is None:
                indexed_ops.append((1, 0, idx, raw_op))
            else:
                try:
                    num_id = int(raw_id)
                except (TypeError, ValueError):
                    num_id = 0
                indexed_ops.append((0, num_id, idx, raw_op))

        if not indexed_ops:
            return 0

        indexed_ops.sort(key=lambda item: (item[0], item[1], item[2]))

        applied_count = 0
        with self.lock:
            if not hasattr(self, "_categories") or not isinstance(self._categories, dict):
                self._categories = _empty_categories()
            if not hasattr(self, "_portrait_summary"):
                self._portrait_summary = ""
            if not hasattr(self, "_open_loops"):
                self._open_loops = []
            if not hasattr(self, "_chronicle"):
                self._chronicle = []

            saw_remove = False
            saw_stale_summary = False
            for _, _, _, raw_op in indexed_ops:
                action = str(raw_op.get("op") or raw_op.get("action") or "NONE").strip().upper()
                old_text_raw = raw_op.get("old_text")
                if old_text_raw is None:
                    old_text_raw = raw_op.get("old_item")
                new_text_raw = raw_op.get("text")
                if new_text_raw is None:
                    new_text_raw = raw_op.get("new_item")

                normalized_op = {
                    "action": action,
                    "category": raw_op.get("category") or "",
                    "old_item": str(old_text_raw or "").strip(),
                    "new_item": str(new_text_raw or "").strip(),
                }
                op_changed, op_action = self._apply_single_portrait_op_unlocked(normalized_op)
                if op_changed:
                    applied_count += 1
                    if op_action == "REMOVE":
                        saw_remove = True
                    elif op_action == "UPDATE" and normalized_op["old_item"] and self._portrait_summary:
                        old_norm = _normalize_item(normalized_op["old_item"])
                        if old_norm and old_norm.lower() in self._portrait_summary.lower():
                            saw_stale_summary = True

            if applied_count > 0:
                self._enforce_limits_unlocked()
                if not self._portrait_summary or saw_remove or saw_stale_summary:
                    self._portrait_summary = self._build_fallback_summary_unlocked()
                self._save_portrait_unlocked()

        return applied_count

    def get_memory_context(self) -> str:
        with self.lock:
            now = time.time()
            pruned = self._prune_open_loops_unlocked(now)
            has_items = any(self._categories[cat] for cat in MEMORY_CATEGORIES)
            remindable_loops = [
                loop for loop in self._open_loops
                if loop.get("status") == "open"
                and loop.get("expires_at", 0.0) > now
                and (now - float(loop.get("last_reminded_at") or 0.0)) >= OPEN_LOOP_REMIND_COOLDOWN_SECONDS
            ]
            recent_chronicle = self._chronicle[-5:] if self._chronicle else []

            if not has_items and not self._portrait_summary and not remindable_loops and not recent_chronicle:
                if pruned:
                    self._save_portrait_unlocked()
                return ""

            sections: list[str] = []
            if has_items or self._portrait_summary:
                sections.append("\n\nДОСЬЕ И ПОРТРЕТ ПОЛЬЗОВАТЕЛЯ (ДОЛГОВРЕМЕННАЯ ПАМЯТЬ):")
                if self._portrait_summary:
                    sections.append(f"ПОРТРЕТ ПОЛЬЗОВАТЕЛЯ (РЕЗЮМЕ):\n{self._portrait_summary}")

                for cat in MEMORY_CATEGORIES:
                    items = self._categories.get(cat, [])
                    if items:
                        title = CATEGORY_TITLES.get(cat, cat)
                        bullets = "\n".join(f"- {item}" for item in items)
                        sections.append(f"[{title}]:\n{bullets}")

            if remindable_loops:
                loop_lines = "\n".join(f"- {loop['topic']}" for loop in remindable_loops)
                sections.append(
                    "АКТИВНЫЕ НЕЗАКРЫТЫЕ ДЕЛА ПОЛЬЗОВАТЕЛЯ (OPEN LOOPS):\n"
                    f"{loop_lines}\n"
                    "ИНСТРУКЦИЯ: Ненавязчиво поинтересуйся ими при подходящем случае, не задавая все вопросы подряд."
                )
                for loop in remindable_loops:
                    loop["last_reminded_at"] = now
                self._save_portrait_unlocked()
            elif pruned:
                self._save_portrait_unlocked()

            if recent_chronicle:
                chron_lines = [f"- {day['date']}: {'; '.join(day['entries'])}" for day in recent_chronicle if day.get("entries")]
                if chron_lines:
                    sections.append(
                        "ЭПИЗОДИЧЕСКАЯ ХРОНИКА ПОСЛЕДНИХ ДНЕЙ:\n" + "\n".join(chron_lines)
                    )

            sections.append("Используй эти знания естественным образом в общении, если это уместно.")
            result = "\n\n".join(sections)
            return result if result.startswith("\n\n") else f"\n\n{result}"

    def get_memory_summary(self, max_chars: int = 2000) -> str:
        with self.lock:
            now = time.time()
            self._prune_open_loops_unlocked(now)
            blocks: list[str] = []
            if getattr(self, "_portrait_summary", ""):
                blocks.append(f"Резюме: {self._portrait_summary}")

            active_loop_items: list[str] = []
            for loop in getattr(self, "_open_loops", []):
                if loop.get("status") != "open" or loop.get("expires_at", 0.0) <= now:
                    continue
                topic = str(loop.get("topic") or "").strip()
                if not topic:
                    continue
                ctx = str(loop.get("context") or "").strip()
                if ctx and ctx.lower() != topic.lower() and topic.lower() not in ctx.lower():
                    short_ctx = ctx[:80].rstrip() + ("..." if len(ctx) > 80 else "")
                    active_loop_items.append(f"{topic} ({short_ctx})")
                else:
                    active_loop_items.append(topic)
            if active_loop_items:
                blocks.append(f"Незакрытые дела: {'; '.join(active_loop_items[:MAX_OPEN_LOOPS])}")

            recent_days = [
                f"{day['date']}: {'; '.join(day['entries'])}"
                for day in getattr(self, "_chronicle", [])[-3:]
                if day.get("entries")
            ]
            if recent_days:
                blocks.append(f"Хроника: {' | '.join(recent_days)}")

            for cat in MEMORY_CATEGORIES:
                items = self._categories.get(cat, [])
                if items:
                    title = CATEGORY_TITLES.get(cat, cat)
                    joined_items = "; ".join(items)
                    blocks.append(f"{title}: {joined_items}")

            if not blocks:
                return ""

            result = ""
            for block in blocks:
                candidate = f"{result}\n{block}" if result else block
                if len(candidate) > max_chars:
                    remaining = max_chars - len(result) - (1 if result else 0)
                    if remaining > 20:
                        part = block[: remaining - 3].rstrip() + "..."
                        result = f"{result}\n{part}" if result else part
                    elif not result:
                        result = block[:max_chars]
                    break
                result = candidate
            return result

    @staticmethod
    def _is_non_worth_extracting(clean_user: str) -> bool:
        if len(clean_user) < 4:
            return True
        ignore_prefixes = (
            "включи", "выключи", "поставь", "пауза", "громкость",
            "погода", "запусти", "открой", "найди", "сколько время", "покажи",
        )
        personal_markers = (
            "запомни", "теперь", "переш", "больше не", "любл", "нрав", "обожа",
            "ненавиж", "мой ", "моя ", "моё ", "мои ", "у меня", "поменял",
            "сменил", "купил", "переехал", "зовут", "акир", "аки",
        )
        low_text = clean_user.lower()
        return (
            len(low_text) < 48
            and low_text.startswith(ignore_prefixes)
            and not any(marker in low_text for marker in personal_markers)
        )

    @staticmethod
    def _build_extraction_fingerprint(user_text: str, assistant_reply: str) -> str:
        norm_u = " ".join(str(user_text or "").strip().lower().split())[:1000]
        norm_a = " ".join(str(assistant_reply or "").strip().lower().split())[:1000]
        raw = f"{norm_u}\n---\n{norm_a}".encode("utf-8", errors="ignore")
        return hashlib.sha256(raw).hexdigest()

    def _is_duplicate_or_processed_unlocked(self, fingerprint: str, now_mono: float) -> bool:
        if fingerprint in self._in_flight_fingerprints:
            return True
        prev_ts = self._processed_fingerprints.get(fingerprint)
        if prev_ts is not None:
            if (now_mono - prev_ts) < PROCESSED_FINGERPRINT_TTL_SEC:
                return True
            self._processed_fingerprints.pop(fingerprint, None)
        return False

    def _mark_fingerprint_done(self, fingerprint: str) -> None:
        self._ensure_queue_state()
        now_mono = time.monotonic()
        with self._queue_lock:
            self._in_flight_fingerprints.discard(fingerprint)
            self._processed_fingerprints[fingerprint] = now_mono
            if len(self._processed_fingerprints) > MAX_PROCESSED_FINGERPRINTS:
                oldest_key = min(self._processed_fingerprints, key=self._processed_fingerprints.get)
                self._processed_fingerprints.pop(oldest_key, None)

    def _discard_in_flight(self, fingerprint: str) -> None:
        self._ensure_queue_state()
        with self._queue_lock:
            self._in_flight_fingerprints.discard(fingerprint)

    def flush_extraction_queue(self, timeout: float = 10.0) -> bool:
        """Wait until all currently queued background memory extraction items finish."""
        self._ensure_queue_state()
        return self._queue_idle_event.wait(timeout=max(0.0, float(timeout)))

    def extract_facts_async(
        self,
        client,
        model_name: str,
        user_text: str,
        assistant_reply: str,
        recent_context: list[dict] | None = None,
    ):
        clean_user = str(user_text or "").strip()
        if not client or self._is_non_worth_extracting(clean_user):
            return False

        self._ensure_queue_state()
        fingerprint = self._build_extraction_fingerprint(clean_user, str(assistant_reply or ""))
        parent_trace_id = get_trace_id()
        now_mono = time.monotonic()

        with self._queue_lock:
            if self._is_duplicate_or_processed_unlocked(fingerprint, now_mono):
                return False
            self._in_flight_fingerprints.add(fingerprint)
            self._extraction_queue.append({
                "client": client,
                "model_name": model_name,
                "user_text": clean_user,
                "assistant_reply": str(assistant_reply or ""),
                "recent_context": list(recent_context) if recent_context else None,
                "parent_trace_id": parent_trace_id,
                "fingerprint": fingerprint,
                "attempt": 1,
                "ready_at": now_mono,
            })
            self._queue_idle_event.clear()
            if self._queue_worker_thread is None or not self._queue_worker_thread.is_alive():
                self._queue_worker_thread = threading.Thread(
                    target=self._run_extraction_queue_loop,
                    name="MemoryExtractionQueue",
                    daemon=True,
                )
                self._queue_worker_thread.start()
        return True

    def _run_extraction_queue_loop(self) -> None:
        self._ensure_queue_state()
        while True:
            wait_sec = 0.0
            item = None
            with self._queue_lock:
                if not self._extraction_queue:
                    self._queue_idle_event.set()
                    return
                now_mono = time.monotonic()
                head = self._extraction_queue[0]
                ready_at = float(head.get("ready_at", 0.0) or 0.0)
                if ready_at > now_mono:
                    wait_sec = ready_at - now_mono
                else:
                    item = self._extraction_queue.popleft()

            if item is None:
                if wait_sec > 0.0:
                    time.sleep(min(wait_sec, 0.5))
                continue

            fp = str(item.get("fingerprint") or "")
            succeeded = True
            with self._concurrency_semaphore:
                try:
                    succeeded = bool(
                        self._extract_worker(
                            item["client"],
                            item["model_name"],
                            item["user_text"],
                            item["assistant_reply"],
                            item["recent_context"],
                            item["parent_trace_id"],
                        )
                    )
                except Exception as exc:
                    logger.warning("Queued memory extraction unexpected error: %s", sanitize_log_text(exc))
                    succeeded = False

            max_attempts = max(1, int(getattr(self, "_max_extraction_attempts", MAX_EXTRACTION_ATTEMPTS)))
            cur_attempt = int(item.get("attempt", 1) or 1)
            if not succeeded and cur_attempt < max_attempts:
                backoff = float(getattr(self, "_retry_base_delay_sec", RETRY_BASE_DELAY_SEC)) * cur_attempt
                item["attempt"] = cur_attempt + 1
                item["ready_at"] = time.monotonic() + max(0.0, backoff)
                with self._queue_lock:
                    self._extraction_queue.append(item)
            else:
                if not succeeded:
                    logger.warning(
                        "Memory extraction dropped item after %d attempt(s)",
                        cur_attempt,
                    )
                if fp:
                    self._mark_fingerprint_done(fp)

            with self._queue_lock:
                has_more = bool(self._extraction_queue)
            delay_sec = float(getattr(self, "_queue_delay_sec", DEFAULT_QUEUE_ITEM_DELAY_SEC) or 0.0)
            if has_more and delay_sec > 0.0:
                time.sleep(delay_sec)

    def _extract_worker(
        self,
        client,
        model_name: str,
        user_text: str,
        assistant_reply: str,
        recent_context: list[dict] | None = None,
        parent_trace_id: str = "-",
    ) -> bool:
        if parent_trace_id and parent_trace_id != "-":
            with trace_context(parent_trace_id):
                return self._extract_worker_traced(client, model_name, user_text, assistant_reply, recent_context)
        return self._extract_worker_traced(client, model_name, user_text, assistant_reply, recent_context)

    @staticmethod
    def _is_auth_or_billing_error(exc: Exception) -> bool:
        code = getattr(exc, "status_code", None)
        if code in (401, 402, 403):
            return True
        msg = str(exc or "").lower()
        return any(marker in msg for marker in _NON_RETRYABLE_AUTH_MARKERS)

    @staticmethod
    def _is_unsupported_extra_body_error(exc: Exception) -> bool:
        code = getattr(exc, "status_code", None)
        msg = str(exc or "").lower()
        if code == 400 and any(
            kw in msg for kw in ("extra_body", "reasoning", "unrecognized", "unexpected", "additional")
        ):
            return True
        return False

    @staticmethod
    def _create_background_completion(client, model_slug: str, messages: list[dict]):
        kwargs = {
            "model": model_slug,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": BACKGROUND_EXTRACTION_MAX_TOKENS,
            "extra_body": {"reasoning": {"enabled": False}},
        }
        try:
            return client.chat.completions.create(**kwargs)
        except TypeError:
            kwargs.pop("extra_body", None)
            return client.chat.completions.create(**kwargs)
        except Exception as exc:
            if not MemoryManager._is_unsupported_extra_body_error(exc):
                raise
            kwargs.pop("extra_body", None)
            return client.chat.completions.create(**kwargs)

    @staticmethod
    def _extract_response_content(response) -> tuple[str, str]:
        if not response or not getattr(response, "choices", None):
            return "", ""
        choice = response.choices[0]
        msg = getattr(choice, "message", None)
        content = str(getattr(msg, "content", None) or "").strip()
        reasoning = str(getattr(msg, "reasoning", None) or "").strip()
        return content, reasoning

    def _call_background_routerai(self, client, tracker, extraction_prompt: str) -> tuple[str, bool]:
        from services.model_resolver import get_model_resolver
        from services.usage_tracker import log_if_reasoning_truncated

        messages = [{"role": "user", "content": extraction_prompt}]
        resolver = get_model_resolver()

        def _invoke(model_slug: str):
            return self._create_background_completion(client, model_slug, messages)

        used_model = ""
        response = None
        fallback_used = False
        tried_models: set[str] = set()

        try:
            response, used_model = resolver.execute_sync_with_recovery("background", "", _invoke)
            if used_model:
                tried_models.add(used_model)
        except Exception as exc:
            if self._is_auth_or_billing_error(exc):
                raise
            last_fb_exc: Exception = exc
            for fb_model in BACKGROUND_FALLBACK_MODELS:
                if fb_model in tried_models:
                    continue
                tried_models.add(fb_model)
                logger.warning(
                    "Memory background model failed (%s), falling back to %s",
                    sanitize_log_text(last_fb_exc),
                    fb_model,
                )
                try:
                    response = self._create_background_completion(client, fb_model, messages)
                    used_model = fb_model
                    fallback_used = True
                    break
                except Exception as fb_exc:
                    if self._is_auth_or_billing_error(fb_exc):
                        raise
                    last_fb_exc = fb_exc
            if response is None:
                raise last_fb_exc

        def _record_and_inspect(resp_obj, model_id: str) -> tuple[str, str, bool]:
            try:
                tracker.record_from_response_payload(
                    resp_obj,
                    source="memory",
                    slot="background",
                    model_slug=model_id,
                    trace_id=get_trace_id(),
                )
            except Exception as rec_exc:
                logger.debug("Memory extraction usage recording skipped: %s", rec_exc)
            truncated = log_if_reasoning_truncated(
                resp_obj,
                model_slug=model_id,
                source="memory",
                slot="background",
            )
            c_text, r_text = self._extract_response_content(resp_obj)
            return c_text, r_text, truncated

        content_text, reasoning_text, was_truncated = _record_and_inspect(response, used_model)
        parsed = _extract_json_object(content_text)

        if parsed is None and not fallback_used and (was_truncated or not content_text):
            for fb_model in BACKGROUND_FALLBACK_MODELS:
                if fb_model in tried_models:
                    continue
                tried_models.add(fb_model)
                logger.warning(
                    "Memory extraction retrying with %s after empty/truncated response from %s",
                    fb_model,
                    used_model,
                )
                try:
                    fb_resp = self._create_background_completion(client, fb_model, messages)
                    fb_c, fb_r, fb_trunc = _record_and_inspect(fb_resp, fb_model)
                    fb_parsed = _extract_json_object(fb_c)
                    if fb_parsed is not None or fb_c:
                        return fb_c or fb_r, True
                    if not fb_trunc:
                        return fb_c or fb_r, True
                except Exception as fb_exc:
                    if self._is_auth_or_billing_error(fb_exc):
                        raise
                    logger.warning(
                        "Memory extraction fallback model %s failed: %s",
                        fb_model,
                        sanitize_log_text(fb_exc),
                    )
            return "", False

        candidate = content_text if content_text else reasoning_text
        if was_truncated and not content_text and _extract_json_object(candidate) is None:
            return "", False
        return candidate, True

    def _extract_worker_traced(
        self,
        client,
        model_name: str,
        user_text: str,
        assistant_reply: str,
        recent_context: list[dict] | None = None,
    ) -> bool:
        clean_user = str(user_text or "").strip()
        if not client or self._is_non_worth_extracting(clean_user):
            return True

        snapshot = self.get_portrait_snapshot()
        active_loops_preview = [
            {"id": x["id"], "topic": x["topic"]}
            for x in snapshot.get("open_loops", [])
            if x.get("status") == "open"
        ]
        compact_context = {
            "portrait_summary": snapshot.get("portrait_summary", ""),
            "categories": snapshot.get("categories", {}),
            "active_open_loops": active_loops_preview,
        }
        current_portrait_json = json.dumps(compact_context, ensure_ascii=False)

        context_block = ""
        if recent_context:
            ctx_lines = []
            for turn in list(recent_context)[-4:]:
                if not isinstance(turn, dict):
                    continue
                r = str(turn.get("role") or "").strip()
                c = str(turn.get("content") or "").strip()
                if r in ("user", "assistant") and c:
                    label = "Пользователь" if r == "user" else "Акира"
                    ctx_lines.append(f"{label}: {c[:180]}")
            if ctx_lines:
                context_block = "Недавний контекст до этого сообщения:\n" + "\n".join(ctx_lines) + "\n\n"

        extraction_prompt = (
            "Ты — чувствительный аналитик долговременной и эпизодической памяти Акиры. В диалоге участвуют Пользователь и Ассистент (Акира / Аки).\n"
            "За ОДИН проход внимательно проверь текущий портрет, активные незакрытые дела и последнюю пару реплик.\n"
            "1. ПОРТРЕТ (будь внимательным к неявным деталям и смене фактов!):\n"
            "- UPDATE (перезапись): Если пользователь изменил инструмент, ОС, железо, город, привычку, вкус, цель или статус "
            "(например: 'перешёл на...', 'теперь использую...', 'купил новую...', 'уже не...', 'бросил...', 'поменял...'), "
            "или уточнил существующий факт — обязательно делай UPDATE и указывай заменяемый старый факт из categories в old_item.\n"
            "- ADD (запись): Если даже вскользь в обычном вопросе или фразе прозвучал новый устойчивый факт о личности, стеке, проекте, железе, вкусах, целях или тёплом отношении к Акире — делай ADD, не дожидаясь слова 'запомни'.\n"
            "- REMOVE: Если пользователь просит забыть или факт стал ложным без замены.\n"
            "- NONE: Только если в реплике нет ни одного устойчивого личного факта (разовые бытовые вопросы, команды или баг-репорт без новой информации о человеке).\n"
            "- Если за одну реплику нужно выполнить несколько действий (например, обновить один факт и добавить другой), верни массив operations (1–3 операции).\n"
            "Категории портрета: identity, tech_and_projects, preferences_and_style, goals_and_context, relationship_with_akira.\n"
            "Акира (Аки) — сам ассистент, теплое отношение к ней пиши в relationship_with_akira. При любом изменении обнови portrait_summary (3–5 предложений от 3-го лица).\n"
            "2. НЕЗАКРЫТЫЕ ГЕШТАЛЬТЫ (open_loop): Если пользователь упомянул предстоящее дело/экзамен/дедлайн/задачу — action: OPEN и краткий topic (ttl_hours обычно 72). "
            "Если пользователь сообщил, что закрыл/сдал/выполнил активное дело из active_open_loops — action: CLOSE и укажи его topic. Иначе — NONE.\n"
            "3. ХРОНИКА ДНЯ (chronicle_entry): Если произошло значимое событие, достижение или важная решённая задача — краткая фраза до 120 символов от 3-го лица; иначе null.\n"
            "ОТВЕТЬ СТРОГО В JSON БЕЗ ЛИШНЕГО ТЕКСТА:\n"
            '{"action": "ADD|UPDATE|REMOVE|NONE", "category": "...", "old_item": "...", "new_item": "...", '
            '"operations": [], "portrait_summary": "...", "open_loop": {"action": "OPEN|CLOSE|NONE", "topic": "...", "ttl_hours": 72}, '
            '"chronicle_entry": null}\n\n'
            f"Текущее состояние памяти:\n{current_portrait_json}\n\n"
            f"{context_block}"
            f"Реплика пользователя: {clean_user}\n"
            f"Ответ ассистента: {assistant_reply}\n"
        )

        try:
            raw_content = ""

            if hasattr(client, "chat") and callable(client.chat):
                res = client.chat({
                    "model": model_name if model_name else "GigaChat",
                    "messages": [{"role": "user", "content": extraction_prompt}],
                })
                if res and getattr(res, "choices", None):
                    raw_content = getattr(res.choices[0].message, "content", "")

            elif hasattr(client, "chat") and hasattr(client.chat, "completions"):
                from services.usage_tracker import get_usage_tracker

                tracker = get_usage_tracker()
                budget_ok, budget_reason = tracker.check_budget(source="memory")
                if not budget_ok:
                    logger.info("Memory extraction skipped due to budget limit: %s", budget_reason)
                    return True

                raw_content, completed = self._call_background_routerai(client, tracker, extraction_prompt)
                if not completed:
                    return False

            parsed = _extract_json_object(str(raw_content or ""))
            if parsed:
                self._apply_extraction_result(parsed, context_hint=str(user_text or "")[:200])
            return True
        except Exception as e:
            logger.warning("Memory extract error: %s", sanitize_log_text(e))
            return self._is_auth_or_billing_error(e)
