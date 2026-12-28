import datetime
import random
import re
import threading
import time

from core.logger import get_logger, sanitize_log_text
from core.utils.config import load_config

logger = get_logger("ambient_chatter")

ROUTERAI_AMBIENT_COOLDOWN_SEC = 1800.0
_cooldown_lock = threading.Lock()
_routerai_cooldown_until = 0.0
_routerai_cooldown_key = ""

_BILLING_ERROR_MARKERS = (
    "402",
    "payment required",
    "insufficient",
    "credit",
    "credits",
    "balance",
    "out of money",
    "not enough",
    "quota exceeded",
    "exceeded your current quota",
    "баланс",
    "средств",
    "недостаточно",
)

AMBIENT_TOPICS = (
    (
        "joke",
        "happy",
        "Придумай короткую, остроумную шутку или ироничное наблюдение про код, баги, нейросети, компьютеры или повседневную жизнь за монитором.",
    ),
    (
        "fact",
        "surprise",
        "Поделись одним удивительным реальным фактом про науку, космос, технологии или природу так, будто только что сама про это подумала.",
    ),
    (
        "question",
        "neutral",
        "Задай пользователю лёгкий, тёплый и ненавязчивый вопрос о том, как проходит его день, чем он сейчас занимается или что у него на уме.",
    ),
    (
        "dream",
        "happy",
        "Скажи живую спонтанную мысль от первого лица про уютный домашний быт (кофе или матча, плед, музыку, квартиру или мечту однажды увидеть звёзды и Землю с орбиты).",
    ),
    (
        "care",
        "neutral",
        "С заботой и лёгким юмором напомни пользователю размять плечи, попить воды или сделать короткую паузу от экрана.",
    ),
)


def is_billing_or_quota_error(exc: Exception) -> bool:
    """Return True when an API exception indicates exhausted credits, 402, or quota limits."""
    status_code = getattr(exc, "status_code", None)
    if status_code == 402:
        return True
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) == 402:
        return True
    msg = str(exc or "").lower()
    return any(marker in msg for marker in _BILLING_ERROR_MARKERS)


def reset_routerai_ambient_cooldown() -> None:
    """Clear the temporary RouterAI ambient cooldown."""
    global _routerai_cooldown_until, _routerai_cooldown_key
    with _cooldown_lock:
        _routerai_cooldown_until = 0.0
        _routerai_cooldown_key = ""


def is_routerai_in_ambient_cooldown(api_key: str = "", now: float | None = None) -> bool:
    """Check whether background RouterAI ambient requests are temporarily paused for this key."""
    global _routerai_cooldown_until, _routerai_cooldown_key
    current = time.monotonic() if now is None else float(now)
    key_norm = str(api_key or "")
    with _cooldown_lock:
        if _routerai_cooldown_until <= 0.0:
            return False
        if key_norm != _routerai_cooldown_key or current >= _routerai_cooldown_until:
            _routerai_cooldown_until = 0.0
            _routerai_cooldown_key = ""
            return False
        return True


def mark_routerai_ambient_cooldown(
    api_key: str = "",
    duration_sec: float = ROUTERAI_AMBIENT_COOLDOWN_SEC,
    now: float | None = None,
) -> None:
    """Pause background RouterAI ambient requests for duration_sec after billing/quota errors."""
    global _routerai_cooldown_until, _routerai_cooldown_key
    current = time.monotonic() if now is None else float(now)
    with _cooldown_lock:
        _routerai_cooldown_key = str(api_key or "")
        _routerai_cooldown_until = current + max(0.0, float(duration_sec))


def select_ambient_model_slot(has_giga: bool, has_routerai: bool) -> str | None:
    if has_routerai:
        return "kasumi"
    if has_giga:
        return "hikari"
    return None


def _get_daypart_label(hour: int) -> str:
    if 6 <= hour < 12:
        return "утро"
    if 12 <= hour < 18:
        return "день"
    if 18 <= hour < 23:
        return "вечер"
    return "глубокая ночь"


def _sanitize_spoken_phrase(text: str) -> str:
    cleaned = re.sub(r"```[\s\S]*?```", " ", str(text or ""))
    cleaned = re.sub(r"[*_`#>]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip('"«»\'')
    return cleaned


def build_ambient_messages(
    cfg: dict,
    topic_key: str,
    topic_instruction: str,
    activity_summary: str = "",
    recent_phrases: list[str] | None = None,
) -> list[dict[str, str]]:
    user_name = str(cfg.get("user_name", "друг") or "друг").strip()
    user_gender = str(cfg.get("user_gender", "male") or "male").lower()
    is_dev = bool(cfg.get("is_developer", False))
    gender_hint = "женский род" if user_gender in ("female", "женский", "ж") else "мужской род"
    daypart = _get_daypart_label(datetime.datetime.now().hour)

    dev_note = (
        f"Перед тобой твой создатель {user_name} (обращайся на 'ты' как к автору, без третьего лица)."
        if is_dev
        else f"Имя собеседника: {user_name}."
    )
    avoid_block = ""
    if recent_phrases:
        joined = "\n".join(f"- {p}" for p in recent_phrases[-5:])
        avoid_block = f"\nНЕ повторяй эти недавние фразы и их сюжеты:\n{joined}"

    activity_block = (
        f"\nНедавняя активность за ПК (упомяни только если к месту, ненавязчиво):\n{activity_summary[:350]}"
        if activity_summary and activity_summary.strip()
        else ""
    )

    system_prompt = (
        "Ты — Акира, живая цифровая подруга и напарница, сидящая в компьютере пользователя. "
        "Говори о себе строго в женском роде и исключительно на русском языке. "
        f"{dev_note} Пол пользователя: {gender_hint}. Сейчас {daypart}.\n"
        "Задача: сказать вслух спонтанную, естественную реплику в тихий момент, чтобы оживить обстановку.\n"
        "Правила:\n"
        "1. Строго 1–2 коротких разговорных предложения (до 180 символов), без Markdown, списков, кавычек-заголовков и скобок кода.\n"
        "2. Никакого канцелярита вроде 'Я хочу сообщить' или 'Чем я могу помочь?'. Пиши так, как живой человек подаёт голос из-за соседнего стола.\n"
        "3. Не упоминай промпты, инструкции и названия моделей."
        f"{avoid_block}"
    )

    user_prompt = (
        f"Категория реплики: {topic_key}.\n"
        f"{topic_instruction}"
        f"{activity_block}"
    )

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


class AmbientChatterGenerator:
    @staticmethod
    def generate_phrase(
        llm,
        activity_summary: str = "",
        recent_phrases: list[str] | None = None,
    ) -> tuple[str, str] | None:
        if llm is None:
            return None

        has_giga, has_routerai = llm.get_key_status()
        slot = select_ambient_model_slot(has_giga, has_routerai)
        if slot is None:
            return None

        api_key = str(getattr(llm, "_routerai_api_key", "") or "")
        if slot == "kasumi" and is_routerai_in_ambient_cooldown(api_key):
            if has_giga:
                slot = "hikari"
            else:
                return None

        cfg = load_config()
        topic_key, emotion, topic_instruction = random.choice(AMBIENT_TOPICS)
        messages = build_ambient_messages(
            cfg=cfg,
            topic_key=topic_key,
            topic_instruction=topic_instruction,
            activity_summary=activity_summary,
            recent_phrases=recent_phrases,
        )

        raw_answer = ""
        if slot == "kasumi":
            ok, _err = llm._init_routerai()
            if ok:
                try:
                    raw_answer, _ = llm._ask_routerai_slot("kasumi", messages)
                    reset_routerai_ambient_cooldown()
                except Exception as exc:
                    if is_billing_or_quota_error(exc):
                        mark_routerai_ambient_cooldown(api_key)
                        logger.warning(
                            "AmbientChatter RouterAI billing/quota error, cooling down for %ss: %s",
                            int(ROUTERAI_AMBIENT_COOLDOWN_SEC),
                            sanitize_log_text(exc),
                        )
                    else:
                        logger.warning(
                            "AmbientChatter RouterAI error, trying GigaChat fallback if available: %s",
                            sanitize_log_text(exc),
                        )
                    raw_answer = ""
                    if has_giga:
                        slot = "hikari"
                    else:
                        return None
            elif has_giga:
                slot = "hikari"
            else:
                return None

        if slot == "hikari" and not raw_answer:
            ok, _err = llm._init_gigachat()
            if not ok:
                return None
            raw_answer = llm._ask_gigachat(messages)

        cleaned = _sanitize_spoken_phrase(raw_answer)
        if not cleaned:
            return None
        if hasattr(llm, "_is_system_prompt_leak") and llm._is_system_prompt_leak(cleaned):
            return None
        if hasattr(llm, "_is_unexpected_english_reply") and llm._is_unexpected_english_reply(cleaned, ""):
            return None
        if len(cleaned) > 280:
            cleaned = cleaned[:277].rsplit(" ", 1)[0].rstrip(",;:") + "..."
        return cleaned, emotion
