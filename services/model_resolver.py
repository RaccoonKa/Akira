import asyncio
import json
import os
import threading
from typing import Any, Awaitable, Callable

import httpx

from core.logger import get_logger
from core.utils.config import get_api_key, get_hub_base_url, get_hub_request_headers, get_user_data_path, load_config

logger = get_logger("model_resolver")

_INIT_HUB_URL = get_hub_base_url()
VPS_MODELS_CONFIG_URL = f"{_INIT_HUB_URL}/api/models-config" if _INIT_HUB_URL else ""
ROUTERAI_MODELS_URL = "https://routerai.ru/api/v1/models"
CACHE_SCHEMA_VERSION = 2
STARTUP_SYNC_TIMEOUT = 3.5
STALE_GINGA_MODEL = "google/gemini-4-neon"
STALE_BACKGROUND_MODELS = frozenset({
    "google/gemini-2.5-flash-lite",
    "google/gemini-2.5-flash",
    "openai/gpt-5.4-mini",
})

DEFAULT_SLOT_MODELS = {
    "kasumi": "deepseek/deepseek-v4.1-flash",
    "ginga": "deepseek/deepseek-v4-pro-0813",
    "uchuu": "google/gemini-4-neon",
    "kaiho": "cognitivecomputations/dolphin-mistral-24b-venice-edition",
    "vision": "qwen/qwen3-vl-30b-a3b-instruct",
    "background": "deepseek/deepseek-v4.1-flash-1214",
}

SLOT_STATIC_FALLBACKS = {
    "vision": [
        "qwen/qwen3-vl-8b-instruct",
        "qwen/qwen2.5-vl-7b-instruct",
    ],
    "background": [
        "deepseek/deepseek-v4-flash-0731",
        "deepseek/deepseek-chat",
    ],
}

SLOT_RECOVERY_KEYWORDS = {
    "kasumi": ["deepseek", "flash"],
    "ginga": ["pro", "deepseek", "neon"],
    "uchuu": ["neon", "gemini", "pro", "carbon"],
    "kaiho": ["dolphin-mistral-24b", "dolphin", "venice", "mistral"],
    "vision": ["qwen3-vl", "qwen2.5-vl", "qwen", "vl"],
    "background": ["deepseek-v4.1-flash", "deepseek-v4-flash", "deepseek-chat", "deepseek", "flash"],
}

MODEL_UNAVAILABLE_MARKERS = (
    "model not found",
    "does not exist",
    "deprecated",
    "invalid model",
    "no endpoints",
    "not a valid model id",
    "unknown model",
    "model_not_found",
)

AUTH_OR_QUOTA_MARKERS = (
    "invalid api key",
    "incorrect api key",
    "unauthorized",
    "authentication",
    "insufficient",
    "quota",
    "credit",
    "balance",
    "rate limit",
)


def is_model_unavailable_error(status_code: int | None = None, detail: Any = None) -> bool:
    code = status_code
    if code is None and detail is not None:
        code = getattr(detail, "status_code", None)
    text = str(detail or "").lower()
    if any(auth_marker in text for auth_marker in AUTH_OR_QUOTA_MARKERS):
        return False
    if any(marker in text for marker in MODEL_UNAVAILABLE_MARKERS):
        return True
    if code in (400, 404):
        return True
    return False


def _extract_slot_candidates(raw_data: Any, slot: str, excluded: set[str]) -> list[str]:
    if not isinstance(raw_data, dict):
        return []
    container = raw_data
    for wrapper_key in ("slots", "models", "data"):
        inner = raw_data.get(wrapper_key)
        if isinstance(inner, dict) and slot in inner:
            container = inner
            break
    entry = container.get(slot)
    ordered: list[str] = []
    if isinstance(entry, str):
        ordered.append(entry.strip())
    elif isinstance(entry, dict):
        primary = entry.get("primary") or entry.get("model") or entry.get("id")
        if isinstance(primary, str) and primary.strip():
            ordered.append(primary.strip())
        fallbacks = entry.get("fallbacks") or []
        if isinstance(fallbacks, list):
            for fb in fallbacks:
                if isinstance(fb, str) and fb.strip():
                    ordered.append(fb.strip())
    elif isinstance(entry, list):
        for item in entry:
            if isinstance(item, str) and item.strip():
                ordered.append(item.strip())
    deduped: list[str] = []
    seen = set(excluded)
    for item in ordered:
        if item and item not in seen:
            seen.add(item)
            deduped.append(item)
    return deduped


def _score_candidate_for_slot(model_id: str, slot: str) -> tuple[int, int] | None:
    low = model_id.lower()
    if any(bad in low for bad in ("embed", "tts", "whisper", "audio", "moderation", "image-gen", "txt2img")):
        return None
    if slot == "vision":
        if "qwen" not in low:
            return None
        if "vl" not in low and "vision" not in low:
            return None
    elif "image" in low:
        return None
    keywords = SLOT_RECOVERY_KEYWORDS.get(slot, [])
    hits = 0
    best_pos = len(keywords) + 1
    for idx, kw in enumerate(keywords):
        if kw in low:
            hits += 1
            if idx < best_pos:
                best_pos = idx
    if hits == 0:
        return None
    return (hits, -best_pos)


class ModelResolver:
    def __init__(
        self,
        cache_path: str | None = None,
        vps_url: str | None = None,
        routerai_models_url: str = ROUTERAI_MODELS_URL,
        vps_timeout: float = 3.0,
        startup_sync_timeout: float = STARTUP_SYNC_TIMEOUT,
        auto_sync: bool = True,
    ):
        self._uses_default_cache_path = cache_path is None
        self._cache_path = cache_path or get_user_data_path("cache", "models_cache.json")
        resolved_hub = get_hub_base_url()
        self.vps_url = (f"{resolved_hub}/api/models-config" if resolved_hub else "") if vps_url is None else vps_url
        self.routerai_models_url = routerai_models_url
        self.vps_timeout = float(vps_timeout)
        self.startup_sync_timeout = float(startup_sync_timeout)
        self._lock = threading.RLock()
        self._slots: dict[str, str] = {}
        self._loaded = False
        self._sync_thread: threading.Thread | None = None
        if auto_sync:
            self._start_background_sync()

    def _start_background_sync(self):
        thread = threading.Thread(
            target=self._background_sync_worker,
            name="ModelResolverStartupSync",
            daemon=True,
        )
        self._sync_thread = thread
        thread.start()

    def _background_sync_worker(self):
        self.sync_from_vps_blocking()

    def sync_from_vps_blocking(self) -> bool:
        if not self.vps_url:
            return False
        try:
            with httpx.Client(timeout=self.startup_sync_timeout) as client:
                resp = client.get(self.vps_url, headers=get_hub_request_headers())
                if resp.status_code != 200:
                    return False
                payload = resp.json()
        except Exception as exc:
            logger.debug("VPS models config sync skipped: %s", exc)
            return False

        if not isinstance(payload, dict):
            return False
        raw_slots = payload.get("slots")
        if not isinstance(raw_slots, dict):
            return False

        updates: dict[str, str] = {}
        for key in DEFAULT_SLOT_MODELS:
            entry = raw_slots.get(key)
            if isinstance(entry, dict):
                primary = entry.get("primary")
                if isinstance(primary, str) and primary.strip():
                    updates[key] = primary.strip()

        if not updates:
            return False

        self._ensure_loaded()
        with self._lock:
            changed = False
            for key, model_id in updates.items():
                if self._slots.get(key) != model_id:
                    self._slots[key] = model_id
                    changed = True
            if changed or not os.path.isfile(self._cache_path):
                self._write_cache_unlocked()
        return True

    def _ensure_loaded(self):
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            slots = dict(DEFAULT_SLOT_MODELS)
            cache_exists = os.path.isfile(self._cache_path)
            legacy_path = get_user_data_path("models_cache.json") if self._uses_default_cache_path else ""
            migrated_legacy = False
            needs_rewrite = not cache_exists
            read_path = self._cache_path
            if not cache_exists and legacy_path and os.path.isfile(legacy_path):
                read_path = legacy_path
                migrated_legacy = True
                needs_rewrite = True
            if cache_exists or migrated_legacy:
                try:
                    with open(read_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        raw_schema = data.get("schema_version")
                        schema_version = raw_schema if isinstance(raw_schema, int) else 0
                        source = data.get("slots") if isinstance(data.get("slots"), dict) else data
                        parsed: dict[str, str] = {}
                        for key in DEFAULT_SLOT_MODELS:
                            val = source.get(key)
                            if isinstance(val, str) and val.strip():
                                parsed[key] = val.strip()
                        stale_schema = schema_version < CACHE_SCHEMA_VERSION
                        stale_ginga = parsed.get("ginga") == STALE_GINGA_MODEL
                        if stale_schema or stale_ginga:
                            slots = dict(DEFAULT_SLOT_MODELS)
                            needs_rewrite = True
                        else:
                            for key, val in parsed.items():
                                slots[key] = val
                            if slots.get("background") in STALE_BACKGROUND_MODELS:
                                slots["background"] = DEFAULT_SLOT_MODELS["background"]
                                needs_rewrite = True
                            if any(k not in parsed for k in DEFAULT_SLOT_MODELS):
                                needs_rewrite = True
                    else:
                        needs_rewrite = True
                except Exception as exc:
                    logger.warning("Models cache read failed (%s): %s", read_path, exc)
                    needs_rewrite = True
            self._slots = slots
            self._loaded = True
            if needs_rewrite:
                self._write_cache_unlocked()
            if migrated_legacy and os.path.isfile(self._cache_path):
                try:
                    os.remove(legacy_path)
                except Exception as exc:
                    logger.debug("Legacy models cache removal failed: %s", exc)

    def _write_cache_unlocked(self):
        try:
            parent = os.path.dirname(self._cache_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            payload: dict[str, Any] = {"schema_version": CACHE_SCHEMA_VERSION}
            for key in DEFAULT_SLOT_MODELS:
                val = self._slots.get(key)
                if isinstance(val, str) and val.strip():
                    payload[key] = val.strip()
            with open(self._cache_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            logger.warning("Models cache write failed (%s): %s", self._cache_path, exc)

    def get_model(self, slot: str) -> str:
        self._ensure_loaded()
        key = str(slot or "kasumi").strip().lower()
        with self._lock:
            return self._slots.get(key, self._slots.get("kasumi", DEFAULT_SLOT_MODELS["kasumi"]))

    def get_all_models(self) -> dict[str, str]:
        self._ensure_loaded()
        with self._lock:
            return dict(self._slots)

    def update_slot(self, slot: str, model_id: str):
        clean_id = str(model_id or "").strip()
        if not clean_id:
            return
        key = str(slot or "").strip().lower()
        if key not in DEFAULT_SLOT_MODELS:
            return
        self._ensure_loaded()
        with self._lock:
            if self._slots.get(key) != clean_id:
                self._slots[key] = clean_id
                self._write_cache_unlocked()

    @staticmethod
    def _get_routerai_api_key(explicit_key: str = "") -> str:
        if explicit_key and explicit_key.strip():
            return explicit_key.strip()
        cfg = load_config()
        return (
            get_api_key("routerai", cfg=cfg)
            or get_api_key("openrouter", cfg=cfg)
        )

    async def async_fetch_vps_candidates(self, slot: str, excluded: set[str]) -> list[str]:
        try:
            async with httpx.AsyncClient(timeout=self.vps_timeout) as client:
                resp = await client.get(self.vps_url, headers=get_hub_request_headers())
                if resp.status_code != 200:
                    return []
                data = resp.json()
                return _extract_slot_candidates(data, slot, excluded)
        except Exception as exc:
            logger.debug("Async VPS candidates fetch failed for slot=%s: %s", slot, exc)
            return []

    async def async_fetch_routerai_candidates(
        self,
        slot: str,
        api_key: str,
        excluded: set[str],
    ) -> list[str]:
        resolved_key = self._get_routerai_api_key(api_key)
        if not resolved_key:
            return []
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(
                    self.routerai_models_url,
                    headers={"Authorization": f"Bearer {resolved_key}"},
                )
                if resp.status_code != 200:
                    return []
                payload = resp.json()
        except Exception as exc:
            logger.debug("RouterAI live candidates fetch failed for slot=%s: %s", slot, exc)
            return []

        raw_list = payload.get("data", []) if isinstance(payload, dict) else []
        scored: list[tuple[tuple[int, int], str]] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            if not mid or mid in excluded:
                continue
            score = _score_candidate_for_slot(mid, slot)
            if score is not None:
                scored.append((score, mid))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [mid for _, mid in scored[:4]]

    async def async_execute_with_recovery(
        self,
        slot: str,
        api_key: str,
        attempt_coro_factory: Callable[[str], Awaitable[Any]],
        result_error_inspector: Callable[[Any], tuple[int | None, Any]] | None = None,
    ) -> tuple[Any, str]:
        current_model = self.get_model(slot)
        last_exc: Exception | None = None
        last_result: Any = None
        failed_models: set[str] = set()

        async def _try_one(model_id: str) -> tuple[bool, Any]:
            nonlocal last_exc, last_result
            try:
                res = await attempt_coro_factory(model_id)
                if result_error_inspector is not None:
                    st_code, detail = result_error_inspector(res)
                    if st_code is not None and st_code >= 400:
                        last_result = res
                        if is_model_unavailable_error(st_code, detail):
                            failed_models.add(model_id)
                            return False, res
                        return True, res
                return True, res
            except Exception as exc:
                last_exc = exc
                if is_model_unavailable_error(detail=exc):
                    logger.warning("Async model %s unavailable on slot=%s: %s", model_id, slot, exc)
                    failed_models.add(model_id)
                    return False, None
                raise

        ok, res = await _try_one(current_model)
        if ok:
            return res, current_model

        vps_candidates = await self.async_fetch_vps_candidates(slot, failed_models)
        static_fallbacks = [
            cand for cand in SLOT_STATIC_FALLBACKS.get(slot, [])
            if cand not in failed_models and cand not in vps_candidates
        ]
        for cand in vps_candidates + static_fallbacks:
            ok, res = await _try_one(cand)
            if ok:
                self.update_slot(slot, cand)
                return res, cand

        live_candidates = await self.async_fetch_routerai_candidates(slot, api_key, failed_models)
        for cand in live_candidates:
            ok, res = await _try_one(cand)
            if ok:
                self.update_slot(slot, cand)
                return res, cand

        if last_exc is not None:
            raise last_exc
        return last_result, current_model

    def _run_coro_sync(self, coro):
        try:
            asyncio.get_running_loop()
            running = True
        except RuntimeError:
            running = False

        if not running:
            return asyncio.run(coro)

        holder: dict[str, Any] = {}

        def _worker():
            try:
                holder["result"] = asyncio.run(coro)
            except Exception as exc:
                logger.debug("Sync coroutine bridge error: %s", exc)
                holder["error"] = exc

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join()
        if "error" in holder:
            raise holder["error"]
        return holder.get("result")

    def execute_sync_with_recovery(
        self,
        slot: str,
        api_key: str,
        attempt_fn: Callable[[str], Any],
    ) -> tuple[Any, str]:
        current_model = self.get_model(slot)
        failed_models: set[str] = set()
        try:
            return attempt_fn(current_model), current_model
        except Exception as exc:
            if not is_model_unavailable_error(detail=exc):
                raise
            logger.warning("Sync model %s unavailable on slot=%s, recovering: %s", current_model, slot, exc)
            failed_models.add(current_model)
            last_exc: Exception = exc

        vps_candidates = self._run_coro_sync(self.async_fetch_vps_candidates(slot, failed_models)) or []
        static_fallbacks = [
            cand for cand in SLOT_STATIC_FALLBACKS.get(slot, [])
            if cand not in failed_models and cand not in vps_candidates
        ]
        for cand in list(vps_candidates) + static_fallbacks:
            try:
                res = attempt_fn(cand)
                self.update_slot(slot, cand)
                return res, cand
            except Exception as exc:
                if not is_model_unavailable_error(detail=exc):
                    raise
                logger.warning("VPS fallback candidate %s unavailable on slot=%s: %s", cand, slot, exc)
                failed_models.add(cand)
                last_exc = exc

        live_candidates = self._run_coro_sync(self.async_fetch_routerai_candidates(slot, api_key, failed_models))
        for cand in live_candidates or []:
            try:
                res = attempt_fn(cand)
                self.update_slot(slot, cand)
                return res, cand
            except Exception as exc:
                if not is_model_unavailable_error(detail=exc):
                    raise
                logger.warning("Live fallback candidate %s unavailable on slot=%s: %s", cand, slot, exc)
                failed_models.add(cand)
                last_exc = exc

        raise last_exc


_shared_resolver: ModelResolver | None = None
_shared_lock = threading.Lock()


def get_model_resolver() -> ModelResolver:
    global _shared_resolver
    if _shared_resolver is None:
        with _shared_lock:
            if _shared_resolver is None:
                _shared_resolver = ModelResolver()
    return _shared_resolver
