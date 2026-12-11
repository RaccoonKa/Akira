import datetime
from typing import Any

from core.logger import get_logger

logger = get_logger("proactive_director")

CHATTINESS_MODES = ("quiet", "balanced", "chatty")
DEFAULT_CHATTINESS_MODE = "balanced"
USER_ACTIVITY_PING_COOLDOWN_SEC = 60.0
PROACTIVE_CATEGORIES = ("urgent", "care", "spark", "banter")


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
