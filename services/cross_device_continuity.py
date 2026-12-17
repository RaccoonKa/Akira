import datetime
import json
import os
import threading
import time
from typing import Any

from core.logger import get_logger
from core.utils.config import get_api_key, get_user_data_path, load_config

logger = get_logger("cross_device_continuity")

CROSS_DEVICE_TTL_SEC = 14400
MIN_SWITCH_GAP_SEC = 180
MAX_TAIL_MESSAGES = 6
CONTINUITY_TIMEOUT_SEC = 3.0
CONTINUITY_MAX_TOKENS = 110
CONTINUITY_TEMPERATURE = 0.65

_state_lock = threading.Lock()


def _get_state_path() -> str:
    return get_user_data_path("configs", "cross_device_state.json")


def load_continuity_state() -> dict[str, Any]:
    with _state_lock:
        path = _get_state_path()
        if not os.path.exists(path):
            return {"last_greeted_tg_event_id": "", "last_greeted_ts": 0.0}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {
                    "last_greeted_tg_event_id": str(data.get("last_greeted_tg_event_id") or ""),
                    "last_greeted_ts": float(data.get("last_greeted_ts") or 0.0),
                }
        except Exception as exc:
            logger.debug("Loading cross_device_state failed: %s", exc)
        return {"last_greeted_tg_event_id": "", "last_greeted_ts": 0.0}


def save_continuity_state(last_greeted_tg_event_id: str, last_greeted_ts: float | None = None) -> None:
    with _state_lock:
        path = _get_state_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {
            "last_greeted_tg_event_id": str(last_greeted_tg_event_id or ""),
            "last_greeted_ts": float(last_greeted_ts if last_greeted_ts is not None else time.time()),
        }
        tmp_path = f"{path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        except Exception as exc:
            logger.warning("Saving cross_device_state failed: %s", exc)


def mark_tg_event_greeted(event_id: str, now_ts: float | None = None) -> None:
    if not event_id:
        return
    save_continuity_state(str(event_id), last_greeted_ts=now_ts if now_ts is not None else time.time())


def parse_message_timestamp(raw_ts: Any) -> float:
    if isinstance(raw_ts, (int, float)):
        return float(raw_ts)
    if isinstance(raw_ts, str):
        text = raw_ts.strip()
        if not text:
            return 0.0
        try:
            return float(text)
        except ValueError:
            pass
        try:
            iso = text.replace("Z", "+00:00")
            return datetime.datetime.fromisoformat(iso).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _build_event_id(msg: dict[str, Any], ts_val: float) -> str:
    raw_id = msg.get("id")
    try:
        mid = int(raw_id or 0)
    except (TypeError, ValueError):
        mid = 0
    if mid > 0:
        return f"tg:{mid}"
    role = str(msg.get("role") or "user")
    content = str(msg.get("content") or "").strip()[:32]
    return f"tg_ts:{int(ts_val)}:{role}:{content}"


def _plural_ru(n: int, one: str, few: str, many: str) -> str:
    n_abs = abs(int(n))
    if n_abs % 10 == 1 and n_abs % 100 != 11:
        return f"{n_abs} {one}"
    if n_abs % 10 in (2, 3, 4) and n_abs % 100 not in (12, 13, 14):
        return f"{n_abs} {few}"
    return f"{n_abs} {many}"


def format_elapsed_ru(age_sec: float) -> str:
    total_minutes = max(1, int(round(float(age_sec) / 60.0)))
    hours = int(total_minutes / 60)
    minutes = total_minutes % 60
    if hours > 0 and minutes > 0:
        return f"{_plural_ru(hours, 'час', 'часа', 'часов')} {_plural_ru(minutes, 'минуту', 'минуты', 'минут')} назад"
    if hours > 0:
        return f"{_plural_ru(hours, 'час', 'часа', 'часов')} назад"
    return f"{_plural_ru(minutes, 'минуту', 'минуты', 'минут')} назад"


def select_continuity_candidate(
    messages: list[dict[str, Any]],
    now_ts: float | None = None,
    state: dict[str, Any] | None = None,
    min_gap_sec: int = MIN_SWITCH_GAP_SEC,
    ttl_sec: int = CROSS_DEVICE_TTL_SEC,
) -> dict[str, Any] | None:
    if not isinstance(messages, list) or not messages:
        return None

    normalized: list[dict[str, Any]] = []
    for raw in messages:
        if not isinstance(raw, dict):
            continue
        role = str(raw.get("role") or "").strip().lower()
        content = str(raw.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        ts_val = parse_message_timestamp(raw.get("created_at"))
        try:
            mid = int(raw.get("id") or 0)
        except (TypeError, ValueError):
            mid = 0
        normalized.append(
            {
                "id": mid,
                "role": role,
                "content": content,
                "created_at": ts_val,
                "event_id": _build_event_id(raw, ts_val),
            }
        )

    if not normalized:
        return None

    normalized.sort(key=lambda item: (item["created_at"], item["id"]))
    tail = normalized[-MAX_TAIL_MESSAGES:]
    latest = tail[-1]
    prev = tail[-2] if len(tail) >= 2 else None

    if latest["role"] != "user" and (prev is None or prev["role"] != "user"):
        return None

    latest_ts = float(latest["created_at"] or 0.0)
    if latest_ts <= 0.0:
        return None

    now_val = float(now_ts if now_ts is not None else time.time())
    age_sec = now_val - latest_ts
    if age_sec < float(min_gap_sec) or age_sec > float(ttl_sec):
        return None

    st = state if isinstance(state, dict) else load_continuity_state()
    last_greeted = str(st.get("last_greeted_tg_event_id") or "")
    if last_greeted and last_greeted == latest["event_id"]:
        return None

    return {
        "event_id": latest["event_id"],
        "age_sec": age_sec,
        "latest_ts": latest_ts,
        "tail": tail,
    }


def _describe_time_of_day(now_dt: datetime.datetime) -> str:
    hour = now_dt.hour
    if hour >= 21 or hour <= 6:
        return f"ночное время ({now_dt.strftime('%H:%M')}, режим шёпота)"
    if hour < 12:
        return f"утро ({now_dt.strftime('%H:%M')})"
    if hour < 18:
        return f"день ({now_dt.strftime('%H:%M')})"
    return f"вечер ({now_dt.strftime('%H:%M')})"


def build_continuity_prompt(
    candidate: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    activity_summary: str = "",
    now_dt: datetime.datetime | None = None,
) -> tuple[str, str]:
    conf = cfg if isinstance(cfg, dict) else load_config()
    dt = now_dt if now_dt is not None else datetime.datetime.now()
    user_name = str(conf.get("user_name") or "друг").strip() or "друг"
    user_gender = str(conf.get("user_gender") or "male").strip().lower()
    gender_note = "женский" if user_gender == "female" else "мужской"
    elapsed_str = format_elapsed_ru(candidate.get("age_sec", 0.0))
    time_desc = _describe_time_of_day(dt)

    tail_lines = []
    now_ts = dt.timestamp()
    for item in candidate.get("tail") or []:
        speaker = user_name if item.get("role") == "user" else "Акира"
        item_ts = float(item.get("created_at") or 0.0)
        item_age = format_elapsed_ru(max(60.0, now_ts - item_ts)) if item_ts > 0 else elapsed_str
        tail_lines.append(f"- [{item_age}] {speaker}: {item.get('content', '')[:260]}")

    activity_line = f"\nТекущая активность на ПК: {activity_summary.strip()}" if activity_summary and activity_summary.strip() else ""

    system_prompt = (
        "Ты — Акира, живой и тёплый цифровой компаньон на компьютере пользователя. "
        "Ты и Акира в Telegram — одна и та же личность. "
        "Пользователь только что перешёл за компьютер после недавней переписки с тобой в Telegram. "
        "Начни разговор первой как естественное продолжение той беседы: 1-2 коротких живых предложения для озвучки голосом. "
        "Если в Telegram пользователь обещал отдохнуть, полечиться, лечь спать или не трогать код, а сам включил ПК — "
        "по-доброму и игриво подколи его за нарушение договора. "
        "Строго запрещено использовать канцелярит, списки, markdown и слова вроде «синхронизация», «база данных», «контекст»."
    )

    user_prompt = (
        f"Имя пользователя: {user_name} (пол: {gender_note}).\n"
        f"Сейчас на ПК: {time_desc}.{activity_line}\n"
        f"Последняя реплика в Telegram была {elapsed_str}.\n"
        "Недавняя переписка в Telegram:\n"
        + "\n".join(tail_lines)
        + "\n\nСформируй короткое естественное приветствие-продолжение на русском языке (1-2 предложения)."
    )
    return system_prompt, user_prompt


def generate_continuity_greeting(
    candidate: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    llm=None,
    activity_summary: str = "",
    now_dt: datetime.datetime | None = None,
    timeout_sec: float = CONTINUITY_TIMEOUT_SEC,
) -> str | None:
    if not candidate or not candidate.get("tail"):
        return None

    conf = cfg if isinstance(cfg, dict) else load_config()
    api_key = get_api_key("routerai", cfg=conf) or get_api_key("openrouter", cfg=conf)
    if not api_key:
        return None

    try:
        from services.usage_tracker import get_usage_tracker
        tracker = get_usage_tracker()
        budget_ok, reason = tracker.check_budget(source="chat")
        if not budget_ok:
            logger.info("Cross-device continuity skipped due to budget limit: %s", reason)
            return None
    except Exception as exc:
        logger.debug("Budget check failed in continuity service: %s", exc)
        tracker = None

    system_prompt, user_prompt = build_continuity_prompt(
        candidate,
        cfg=conf,
        activity_summary=activity_summary,
        now_dt=now_dt,
    )

    client = None
    if llm is not None:
        if hasattr(llm, "_init_routerai"):
            ok, _ = llm._init_routerai()
            if ok:
                client = getattr(llm, "routerai_client", None)
    if client is None:
        try:
            from openai import OpenAI
            from services.model_resolver import ROUTERAI_BASE_URL
            client = OpenAI(
                api_key=api_key,
                base_url=ROUTERAI_BASE_URL,
                timeout=float(timeout_sec),
                max_retries=0,
            )
        except Exception as exc:
            logger.debug("RouterAI client init failed in continuity service: %s", exc)
            return None

    def _call_model(model_id: str):
        return client.chat.completions.create(
            model=model_id,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=CONTINUITY_MAX_TOKENS,
            temperature=CONTINUITY_TEMPERATURE,
            timeout=float(timeout_sec),
        )

    try:
        from services.model_resolver import get_model_resolver
        resolver = get_model_resolver()
        resp, used_model = resolver.execute_sync_with_recovery("kasumi", api_key, _call_model)
    except Exception as exc:
        logger.info("Cross-device continuity LLM fallback (timeout/error): %s", exc)
        return None

    try:
        from services.usage_tracker import log_if_reasoning_truncated
        log_if_reasoning_truncated(resp, model_slug=str(used_model or ""), source="chat", slot="kasumi")
    except Exception as exc:
        logger.debug("Reasoning truncation check skipped in continuity service: %s", exc)

    try:
        raw_text = str(resp.choices[0].message.content or "").strip()
    except Exception:
        return None

    if tracker is not None:
        try:
            usage = getattr(resp, "usage", None)
            if usage is not None:
                p_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
                c_tok = int(getattr(usage, "completion_tokens", 0) or 0)
                cost = getattr(usage, "cost", None)
                tracker.record_usage(
                    source="chat",
                    slot="kasumi",
                    model_slug=str(used_model or ""),
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    cost_rub=float(cost) if cost is not None else 0.0,
                )
        except Exception as exc:
            logger.debug("Continuity usage tracking skipped: %s", exc)

    if not raw_text:
        return None

    try:
        from core.nlp.generative.llm_provider import LLMProvider
        cleaned = LLMProvider._trim_to_complete_sentence(raw_text)
    except Exception:
        cleaned = raw_text

    return cleaned.strip() or None
