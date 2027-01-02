import datetime
import os
import re
import sqlite3
import threading
import time
from typing import Any

from core.logger import get_logger
from core.utils.config import load_config, resolve_user_data_file

logger = get_logger("care_state")

CARE_DISCUSS_INTERVAL_SEC = 6.0 * 3600.0

RECOVERY_PATTERNS = (
    r"\b(?:я\s+)?(?:уже\s+)?(?:выздоровел[аи]?|поправил(?:ся|ась|ись)|оклемал(?:ся|ась))\b",
    r"\bмне\s+(?:уже\s+)?(?:гораздо\s+|намного\s+|сильно\s+)?(?:лучше|полегчало|хорошо)\b",
    r"\b(?:уже\s+)?(?:здоров[а]?|в\s+полном\s+порядке)\b",
    r"\b(?:температура|простуда|головная\s+боль|насморк|кашель|горло)\s+(?:уже\s+)?(?:спала|прошла|прошёл|прошел|отступила|не\s+болит)\b",
    r"\bчувствую\s+себя\s+(?:уже\s+)?(?:отлично|хорошо|прекрасно|нормально|супер)\b",
)


def _is_night_whisper(now=None) -> bool:
    current = now if now is not None else datetime.datetime.now()
    hour = current.hour
    return hour >= 21 or hour <= 6


class CareStateManager:
    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or resolve_user_data_file("care_state.db", "sql", sqlite_sidecars=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        return sqlite3.connect(self.db_path, timeout=5.0)

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS care_state ("
                    "id INTEGER PRIMARY KEY CHECK (id = 1), "
                    "is_sick INTEGER NOT NULL DEFAULT 0, "
                    "symptom_summary TEXT NOT NULL DEFAULT '', "
                    "started_at REAL NOT NULL DEFAULT 0.0, "
                    "last_discussed_at REAL NOT NULL DEFAULT 0.0, "
                    "should_ask_in_chat INTEGER NOT NULL DEFAULT 0"
                    ")"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO care_state "
                    "(id, is_sick, symptom_summary, started_at, last_discussed_at, should_ask_in_chat) "
                    "VALUES (1, 0, '', 0.0, 0.0, 0)"
                )

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT is_sick, symptom_summary, started_at, last_discussed_at, should_ask_in_chat "
                    "FROM care_state WHERE id = 1"
                ).fetchone()
                if not row:
                    return {
                        "is_sick": False,
                        "symptom_summary": "",
                        "started_at": 0.0,
                        "last_discussed_at": 0.0,
                        "should_ask_in_chat": False,
                    }
                return {
                    "is_sick": bool(row[0]),
                    "symptom_summary": str(row[1] or "").strip(),
                    "started_at": float(row[2] or 0.0),
                    "last_discussed_at": float(row[3] or 0.0),
                    "should_ask_in_chat": bool(row[4]),
                }

    def _save_state_locked(self, state: dict[str, Any]) -> dict[str, Any]:
        clean = {
            "is_sick": bool(state.get("is_sick", False)),
            "symptom_summary": str(state.get("symptom_summary") or "").strip()[:300],
            "started_at": float(state.get("started_at") or 0.0),
            "last_discussed_at": float(state.get("last_discussed_at") or 0.0),
            "should_ask_in_chat": bool(state.get("should_ask_in_chat", False)),
        }
        if not clean["is_sick"]:
            clean["symptom_summary"] = ""
            clean["should_ask_in_chat"] = False
        with self._connect() as conn:
            conn.execute(
                "UPDATE care_state SET is_sick = ?, symptom_summary = ?, started_at = ?, "
                "last_discussed_at = ?, should_ask_in_chat = ? WHERE id = 1",
                (
                    1 if clean["is_sick"] else 0,
                    clean["symptom_summary"],
                    clean["started_at"],
                    clean["last_discussed_at"],
                    1 if clean["should_ask_in_chat"] else 0,
                ),
            )
        return clean

    def sync_from_payload(self, payload: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return self.get_state()
        with self._lock:
            cur = self.get_state()
            is_sick = bool(payload.get("is_sick", cur["is_sick"]))
            if not is_sick:
                return self._save_state_locked(
                    {
                        "is_sick": False,
                        "symptom_summary": "",
                        "started_at": 0.0,
                        "last_discussed_at": float(payload.get("last_discussed_at") or cur["last_discussed_at"] or 0.0),
                        "should_ask_in_chat": False,
                    }
                )

            summary = str(payload.get("symptom_summary") or cur["symptom_summary"] or "").strip()
            started_at = float(payload.get("started_at") or cur["started_at"] or time.time())
            incoming_discussed = float(payload.get("last_discussed_at") or 0.0)
            last_discussed = max(cur["last_discussed_at"], incoming_discussed)
            should_ask = bool(payload.get("should_ask_in_chat", cur["should_ask_in_chat"]))
            return self._save_state_locked(
                {
                    "is_sick": True,
                    "symptom_summary": summary,
                    "started_at": started_at,
                    "last_discussed_at": last_discussed,
                    "should_ask_in_chat": should_ask,
                }
            )

    def mark_discussed(self, now_ts: float | None = None) -> dict[str, Any]:
        ts = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            cur = self.get_state()
            cur["last_discussed_at"] = max(cur["last_discussed_at"], ts)
            cur["should_ask_in_chat"] = False
            return self._save_state_locked(cur)

    def reset_sick(self, now_ts: float | None = None) -> dict[str, Any]:
        ts = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            return self._save_state_locked(
                {
                    "is_sick": False,
                    "symptom_summary": "",
                    "started_at": 0.0,
                    "last_discussed_at": ts,
                    "should_ask_in_chat": False,
                }
            )

    def check_user_recovery_message(self, user_text: str, now_ts: float | None = None) -> bool:
        if not user_text:
            return False
        with self._lock:
            cur = self.get_state()
            if not cur["is_sick"]:
                return False
            low = str(user_text).strip().lower()
            if any(re.search(pat, low) for pat in RECOVERY_PATTERNS):
                self.reset_sick(now_ts=now_ts)
                logger.info("Local care_state reset to healthy based on user message")
                return True
            return False

    def build_prompt_block(self, now_ts: float | None = None) -> tuple[str, bool]:
        cur = self.get_state()
        if not cur["is_sick"]:
            return "", False

        now_val = float(now_ts if now_ts is not None else time.time())
        summary = cur["symptom_summary"] or "недомогание"
        since_discussed = (now_val - cur["last_discussed_at"]) if cur["last_discussed_at"] > 0.0 else CARE_DISCUSS_INTERVAL_SEC + 1.0
        should_ask = bool(cur["should_ask_in_chat"]) or (since_discussed >= CARE_DISCUSS_INTERVAL_SEC)

        if should_ask:
            instruction = (
                "ИНСТРУКЦИЯ: После ответа по сути мягко и тепло поинтересуйся самочувствием пользователя "
                "(1 короткая дружеская фраза о состоянии, отдыхе или тёплом питье). "
                "Не читай медицинских лекций, не ставь диагнозов и не дави нотациями."
            )
        else:
            instruction = (
                "ИНСТРУКЦИЯ: Учитывай состояние пользователя в тоне — будь чуть бережнее и теплее, "
                "но не повторяй вопрос о самочувствии подряд, раз вы недавно это уже обсуждали."
            )

        block = (
            "\n\n[СТАТУС ЗАБОТЫ О ЗДОРОВЬЕ]\n"
            f"Пользователь сейчас приболел: {summary}.\n"
            f"{instruction}\n"
            "[/СТАТУС ЗАБОТЫ О ЗДОРОВЬЕ]"
        )
        return block, should_ask


_care_manager_lock = threading.Lock()
_care_manager_instance: CareStateManager | None = None


def get_care_state_manager() -> CareStateManager:
    global _care_manager_instance
    with _care_manager_lock:
        if _care_manager_instance is None:
            _care_manager_instance = CareStateManager()
        return _care_manager_instance


def _can_deliver_care_checkin(main_window) -> bool:
    if main_window is None or getattr(main_window, "_is_shutting_down", False):
        return False
    if getattr(main_window, "is_game_mode", False):
        return False
    if getattr(main_window, "is_muted", False):
        return False
    tts_thread = getattr(main_window, "tts_thread", None)
    if tts_thread is not None and hasattr(tts_thread, "isRunning") and tts_thread.isRunning():
        return False
    is_busy_fn = getattr(main_window, "_is_user_actively_chatting", None)
    if callable(is_busy_fn) and is_busy_fn():
        return False
    return True


def _generate_care_checkin_text(main_window, symptom_summary: str) -> str:
    cfg = load_config()
    user_name = str(cfg.get("user_name") or "друг").strip()
    is_female = str(cfg.get("user_gender") or "male").strip().lower() == "female"
    gender_hint = "женский (обращайся в женском роде)" if is_female else "мужской (обращайся в мужском роде)"
    symptom_hint = symptom_summary or "недомогание"
    fallback = f"{user_name}, как ты себя сейчас чувствуешь? Не забывай отдыхать и пить что-нибудь тёплое."

    parser = getattr(main_window, "command_parser", None)
    llm = getattr(parser, "llm", None) if parser is not None else None
    if llm is None:
        return fallback

    try:
        from services.usage_tracker import get_usage_tracker
        budget_ok, _ = get_usage_tracker().check_budget(source="chat")
        if not budget_ok:
            return fallback
    except Exception:
        pass

    prompt = (
        f"Пользователь ({user_name}, пол: {gender_hint}) сейчас приболел ({symptom_hint}). "
        "Напиши 1–2 коротких тёплых предложения от лица Акиры (женский род): мягко поинтересуйся его самочувствием, "
        "без медицинских лекций, диагнозов и канцелярита. Текст пойдёт в голос."
    )
    try:
        if hasattr(llm, "_init_routerai") and llm._init_routerai()[0]:
            messages = [
                {"role": "system", "content": llm._get_static_system_prompt()},
                {"role": "user", "content": prompt},
            ]
            reply, _ = llm._ask_routerai_slot("kasumi", messages, usage_source="chat")
            clean = str(reply or "").strip()
            if clean:
                return clean
    except Exception as exc:
        logger.debug("Care check-in LLM generation fallback: %s", exc)
    return fallback


def deliver_care_checkin_to_main_window(main_window, reply_text: str, now=None) -> bool:
    if not reply_text or not _can_deliver_care_checkin(main_window):
        return False

    chat_history = getattr(main_window, "chat_history", None)
    if chat_history is not None:
        if hasattr(chat_history, "add_akira_message"):
            chat_history.add_akira_message(reply_text, emotion="happy")
        elif hasattr(chat_history, "append"):
            chat_history.append(f"Акира: {reply_text}")

    cfg = getattr(main_window, "config", None)
    whisper_cfg = bool(cfg.get("is_whisper_mode", False)) if isinstance(cfg, dict) else False
    whisper_flag = _is_night_whisper(now=now) or whisper_cfg
    speak_fn = getattr(main_window, "speak_reply", None)
    if callable(speak_fn):
        speak_fn(reply_text, is_whisper=whisper_flag)

    get_care_state_manager().mark_discussed()

    parser = getattr(main_window, "command_parser", None)
    llm = getattr(parser, "llm", None) if parser is not None else None
    if llm is not None and hasattr(llm, "_record_compact_turn"):
        try:
            llm._record_compact_turn("", reply_text, source="compact")
        except Exception as exc:
            logger.debug("Care check-in compact history record skipped: %s", exc)

    try:
        from services.telegram.telegram_bot import push_context_snapshot_to_server
        push_context_snapshot_to_server(force=True)
    except Exception as exc:
        logger.debug("Care check-in snapshot push skipped: %s", exc)
    return True


def handle_care_checkin_for_main_window(main_window, care_state: dict[str, Any] | None) -> bool:
    mgr = get_care_state_manager()
    state = mgr.sync_from_payload(care_state)
    if not state.get("is_sick"):
        return False
    if not _can_deliver_care_checkin(main_window):
        return False
    if getattr(main_window, "_care_checkin_inflight", False):
        return False
    main_window._care_checkin_inflight = True

    def _bg():
        try:
            reply = _generate_care_checkin_text(main_window, state.get("symptom_summary", ""))
            if reply and hasattr(main_window, "_care_checkin_ready"):
                main_window._care_checkin_ready.emit(reply)
        except Exception as exc:
            logger.debug("Care check-in background generation skipped: %s", exc)
        finally:
            main_window._care_checkin_inflight = False

    threading.Thread(target=_bg, daemon=True).start()
    return True
