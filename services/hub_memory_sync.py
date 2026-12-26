import threading
import time
import httpx

from core.logger import get_logger
from core.utils.config import (
    DEFAULT_REVOCATION_MESSAGE,
    REVOCATION_ERROR_CODES,
    get_hub_base_url,
    get_hub_request_headers,
    get_or_create_device_uuid,
    trigger_access_revoked,
)

logger = get_logger("hub_memory_sync")

DEFAULT_INGEST_TIMEOUT_SEC = 4.0
DEFAULT_CONTEXT_TIMEOUT_SEC = 1.8
DEFAULT_CONTEXT_CACHE_TTL_SEC = 20.0
MAX_INGEST_CONTENT_CHARS = 3000

_cache_lock = threading.Lock()
_cards_cache: dict[tuple[str, str, int], tuple[float, str]] = {}


def clear_memory_cards_cache() -> None:
    with _cache_lock:
        _cards_cache.clear()


def _normalize_query(query: str) -> str:
    return " ".join(str(query or "").strip().split())[:240]


def _check_and_handle_revocation_response(resp) -> bool:
    if getattr(resp, "status_code", None) != 403:
        return False
    try:
        data = resp.json()
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    code = str(data.get("code") or "").strip()
    if code not in REVOCATION_ERROR_CODES:
        return False
    detail = str(data.get("detail") or data.get("message") or "").strip() or DEFAULT_REVOCATION_MESSAGE
    clear_memory_cards_cache()
    trigger_access_revoked(reason=detail, code=code)
    return True


def ingest_desktop_turn_blocking(
    user_text: str,
    assistant_text: str,
    created_at: float | None = None,
    timeout_sec: float = DEFAULT_INGEST_TIMEOUT_SEC,
    cfg: dict | None = None,
) -> bool:
    hub_url = get_hub_base_url(cfg)
    if not hub_url:
        return False
    u_text = str(user_text or "").strip()[:MAX_INGEST_CONTENT_CHARS]
    a_text = str(assistant_text or "").strip()[:MAX_INGEST_CONTENT_CHARS]
    if not u_text and not a_text:
        return False

    dev_uuid = get_or_create_device_uuid(cfg)
    ts = float(created_at) if created_at is not None else time.time()
    messages = []
    if u_text:
        messages.append({
            "role": "user",
            "content": u_text,
            "device_uuid": dev_uuid,
            "created_at": ts,
        })
    if a_text:
        messages.append({
            "role": "assistant",
            "content": a_text,
            "device_uuid": dev_uuid,
            "created_at": ts + 0.001,
        })

    endpoint = f"{hub_url}/api/memory/ingest"
    headers = get_hub_request_headers(cfg, include_client_token=True, include_hw_fingerprint=True)
    payload = {
        "device_uuid": dev_uuid,
        "messages": messages,
    }
    try:
        with httpx.Client(timeout=float(timeout_sec)) as client:
            resp = client.post(endpoint, json=payload, headers=headers)
            if _check_and_handle_revocation_response(resp):
                return False
            return resp.status_code == 200
    except Exception as exc:
        logger.debug("Desktop memory ingest skipped (%s): %s", endpoint, exc)
        return False


def ingest_desktop_turn_async(
    user_text: str,
    assistant_text: str,
    created_at: float | None = None,
    timeout_sec: float = DEFAULT_INGEST_TIMEOUT_SEC,
    cfg: dict | None = None,
) -> bool:
    hub_url = get_hub_base_url(cfg)
    if not hub_url:
        return False
    if not str(user_text or "").strip() and not str(assistant_text or "").strip():
        return False
    ts = float(created_at) if created_at is not None else time.time()
    threading.Thread(
        target=ingest_desktop_turn_blocking,
        args=(user_text, assistant_text, ts, timeout_sec, cfg),
        name="HubMemoryIngest",
        daemon=True,
    ).start()
    return True


def fetch_memory_cards_block(
    query: str = "",
    limit: int = 5,
    timeout_sec: float = DEFAULT_CONTEXT_TIMEOUT_SEC,
    cache_ttl_sec: float = DEFAULT_CONTEXT_CACHE_TTL_SEC,
    cfg: dict | None = None,
) -> str:
    hub_url = get_hub_base_url(cfg)
    if not hub_url:
        return ""
    dev_uuid = get_or_create_device_uuid(cfg)
    norm_q = _normalize_query(query)
    safe_limit = max(1, min(int(limit), 20))
    cache_key = (dev_uuid, norm_q.lower(), safe_limit)
    now_mono = time.monotonic()

    if cache_ttl_sec > 0:
        with _cache_lock:
            cached = _cards_cache.get(cache_key)
            if cached is not None and (now_mono - cached[0]) < cache_ttl_sec:
                return cached[1]

    endpoint = f"{hub_url}/api/memory/context"
    headers = get_hub_request_headers(cfg, include_client_token=True, include_hw_fingerprint=True)
    params = {
        "device_uuid": dev_uuid,
        "query": norm_q,
        "limit": safe_limit,
    }
    cards_block = ""
    try:
        with httpx.Client(timeout=float(timeout_sec)) as client:
            resp = client.get(endpoint, params=params, headers=headers)
            if _check_and_handle_revocation_response(resp):
                return ""
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    cards_block = str(data.get("cards_block") or "").strip()
    except Exception as exc:
        logger.debug("Hub memory cards context fetch skipped (%s): %s", endpoint, exc)
        return ""

    if cache_ttl_sec > 0:
        with _cache_lock:
            if len(_cards_cache) > 64:
                _cards_cache.clear()
            _cards_cache[cache_key] = (now_mono, cards_block)
    return cards_block
