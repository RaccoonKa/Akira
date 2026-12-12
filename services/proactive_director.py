import datetime
import re
from typing import Any, Callable

from core.logger import get_logger

logger = get_logger("proactive_director")

CHATTINESS_MODES = ("quiet", "balanced", "chatty")
DEFAULT_CHATTINESS_MODE = "balanced"
USER_ACTIVITY_PING_COOLDOWN_SEC = 60.0
PROACTIVE_CATEGORIES = ("urgent", "care", "spark", "banter")
MIN_FOLLOWUP_DELAY_SEC = 120
MAX_FOLLOWUP_DELAY_SEC = 43200

FOLLOWUP_TAG_REGEX = re.compile(
    r"\[\[FOLLOWUP:\s*(\d+)\s*([mhчм])\s*(?:\|\s*(.*?))?\]\]",
    re.IGNORECASE,
)

NATURAL_PROMISE_REGEX = re.compile(
    r"(?:напишу|вернусь|проверю|разбужу|загляну|спрошу|пингану|постучусь)"
    r"[^.!?\n]{0,35}?через\s+"
    r"(?:(\d+)\s*(минут\w*|мин|час\w*|ч)|(полчаса|полтора\s+часа))",
    re.IGNORECASE,
)


def normalize_chattiness_mode(mode: str | None) -> str:
    clean = str(mode or "").strip().lower()
    if clean in CHATTINESS_MODES:
        return clean
    return DEFAULT_CHATTINESS_MODE


def _is_night_whisper(now=None) -> bool:
    current = now if now is not None else datetime.datetime.now()
    hour = current.hour
    return hour >= 21 or hour <= 6


def _is_user_or_tts_busy(main_window) -> bool:
    if getattr(main_window, "is_game_mode", False):
        return True
    if getattr(main_window, "is_muted", False):
        return True
    tts_thread = getattr(main_window, "tts_thread", None)
    if tts_thread is not None and hasattr(tts_thread, "isRunning") and tts_thread.isRunning():
        return True
    is_busy_fn = getattr(main_window, "_is_user_actively_chatting", None)
    if callable(is_busy_fn) and is_busy_fn():
        return True
    return False


def _append_chat_and_history(main_window, display_text: str, raw_text: str, emotion: str = "happy") -> None:
    chat_history = getattr(main_window, "chat_history", None)
    if chat_history is not None:
        if hasattr(chat_history, "add_akira_message"):
            chat_history.add_akira_message(display_text, emotion=emotion)
        elif hasattr(chat_history, "append"):
            chat_history.append(f"Акира: {display_text}")

    parser = getattr(main_window, "command_parser", None)
    llm = getattr(parser, "llm", None) if parser is not None else None
    if llm is not None and hasattr(llm, "_record_compact_turn"):
        try:
            llm._record_compact_turn("", raw_text, source="compact")
        except Exception as exc:
            logger.debug("Proactive dispatch compact history record skipped: %s", exc)


def deliver_proactive_dispatch_to_main_window(
    main_window,
    payload: dict[str, Any] | None,
    now=None,
) -> bool:
    if main_window is None or getattr(main_window, "_is_shutting_down", False):
        return False
    if not isinstance(payload, dict):
        return False

    text = str(payload.get("text") or "").strip()
    if not text:
        return False

    category = str(payload.get("category") or "banter").strip().lower()
    if category not in PROACTIVE_CATEGORIES:
        category = "banter"

    if category == "urgent":
        display_text = text if text.startswith(("⚠️", "🚨", "❗")) else f"⚠️ {text}"
        _append_chat_and_history(main_window, display_text, text, emotion="surprise")
        speak_fn = getattr(main_window, "speak_reply", None)
        if callable(speak_fn):
            speak_fn(text, is_whisper=False)
        return True

    if _is_user_or_tts_busy(main_window):
        if category == "care" and not getattr(main_window, "is_game_mode", False):
            _append_chat_and_history(main_window, text, text, emotion="happy")
            return True
        return False

    _append_chat_and_history(main_window, text, text, emotion="happy")

    cfg = getattr(main_window, "config", None)
    whisper_cfg = bool(cfg.get("is_whisper_mode", False)) if isinstance(cfg, dict) else False
    server_whisper = bool(payload.get("whisper", False))
    use_whisper = server_whisper or _is_night_whisper(now=now) or whisper_cfg

    speak_fn = getattr(main_window, "speak_reply", None)
    if callable(speak_fn):
        speak_fn(text, is_whisper=use_whisper)

    if category == "care":
        try:
            from services.care_state import get_care_state_manager
            get_care_state_manager().mark_discussed()
        except Exception as exc:
            logger.debug("Care state mark_discussed after proactive care skipped: %s", exc)

    return True


def _clamp_followup_delay(raw_seconds: int) -> int:
    return max(MIN_FOLLOWUP_DELAY_SEC, min(MAX_FOLLOWUP_DELAY_SEC, int(raw_seconds)))


def extract_and_schedule_followup(
    raw_text: str,
    send_event_cb: Callable[..., Any] | None = None,
) -> str:
    if not raw_text:
        return ""

    text = str(raw_text)
    delay_sec = 0
    reason = ""

    tag_match = FOLLOWUP_TAG_REGEX.search(text)
    if tag_match:
        amount = int(tag_match.group(1))
        unit = tag_match.group(2).lower()
        raw_reason = str(tag_match.group(3) or "").strip()
        mult = 3600 if unit in ("h", "ч") else 60
        delay_sec = _clamp_followup_delay(amount * mult)
        reason = raw_reason
        clean_text = FOLLOWUP_TAG_REGEX.sub("", text)
        clean_text = re.sub(r"[ \t]{2,}", " ", clean_text)
        clean_text = re.sub(r"\n{3,}", "\n\n", clean_text).strip()
    else:
        clean_text = text.strip()
        promise_match = NATURAL_PROMISE_REGEX.search(clean_text)
        if promise_match:
            num_str = promise_match.group(1)
            unit_str = (promise_match.group(2) or "").lower()
            word_span = (promise_match.group(3) or "").lower()
            if word_span:
                raw_sec = 5400 if "полтора" in word_span else 1800
            elif num_str:
                val = int(num_str)
                raw_sec = val * 3600 if unit_str.startswith("ч") else val * 60
            else:
                raw_sec = 0
            if raw_sec > 0:
                delay_sec = _clamp_followup_delay(raw_sec)
                reason = promise_match.group(0).strip()

    if delay_sec >= MIN_FOLLOWUP_DELAY_SEC:
        payload_text = (reason or clean_text[:120]).strip()
        if callable(send_event_cb):
            try:
                send_event_cb(
                    category="spark",
                    source="desktop_followup",
                    payload={"text": payload_text},
                    delay_sec=delay_sec,
                )
            except Exception as exc:
                logger.debug("Followup custom callback failed: %s", exc)
        else:
            try:
                from services.telegram import telegram_bot as tg_mod
                ws_client = getattr(tg_mod, "active_ws_client", None)
                loop = getattr(ws_client, "loop", None) if ws_client is not None else None
                if loop is not None and loop.is_running():
                    tg_mod.send_proactive_event(
                        category="spark",
                        source="desktop_followup",
                        payload={"text": payload_text},
                        delay_sec=delay_sec,
                    )
            except Exception as exc:
                logger.debug("Followup WS schedule skipped: %s", exc)

    return clean_text
