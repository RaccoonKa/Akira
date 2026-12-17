from datetime import datetime
from decimal import Decimal
import copy
import os
import re
import sqlite3
import threading
import time
from typing import Any, Callable

from core.logger import get_logger, get_trace_id
from core.utils.config import get_user_data_path, load_config
from core.utils.platform_utils import get_default_user_data_dir

logger = get_logger("usage_tracker")

DEFAULT_DAILY_BUDGET_LIMIT_RUB = 50.0
DEFAULT_IDE_SESSION_LIMIT_RUB = 25.0
STATS_CACHE_TTL_SECONDS = 3.0

MODEL_FALLBACK_RATES_RUB_PER_1M: tuple[tuple[str, tuple[float, float, float, float]], ...] = (
    ("deepseek-v4.1-flash", (25.0, 6.25, 100.0, 100.0)),
    ("deepseek-chat", (25.0, 6.25, 100.0, 100.0)),
    ("deepseek", (35.0, 8.75, 140.0, 140.0)),
    ("gemini-4-neon", (30.0, 7.5, 120.0, 120.0)),
    ("gemini-2.5-flash-lite", (10.0, 2.5, 40.0, 40.0)),
    ("qwen3-vl-30b", (20.0, 5.0, 80.0, 80.0)),
    ("qwen3-vl", (15.0, 3.75, 60.0, 60.0)),
    ("qwen2.5-vl", (15.0, 3.75, 60.0, 60.0)),
    ("qwen", (20.0, 5.0, 80.0, 80.0)),
    ("gemini", (90.0, 22.5, 360.0, 360.0)),
    ("gpt-5.4-mini", (15.0, 7.5, 60.0, 60.0)),
    ("gpt-4o-mini", (15.0, 7.5, 60.0, 60.0)),
    ("gpt", (180.0, 90.0, 720.0, 720.0)),
    ("claude", (270.0, 27.0, 1350.0, 1350.0)),
)
DEFAULT_FALLBACK_RATES_RUB_PER_1M: tuple[float, float, float, float] = (30.0, 7.5, 120.0, 120.0)


def get_usage_db_path() -> str:
    sql_dir = get_user_data_path("sql")
    try:
        os.makedirs(sql_dir, exist_ok=True)
    except (PermissionError, OSError):
        sql_dir = get_default_user_data_dir("sql")
        os.makedirs(sql_dir, exist_ok=True)
    return os.path.join(sql_dir, "usage_stats.db")


def _safe_int(val: Any) -> int:
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


def _parse_optional_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float, Decimal)):
        return max(0.0, float(val))
    text = str(val).strip()
    if not text:
        return None
    cleaned = re.sub(r"[^\d,.\-+eE]", "", text).replace(",", ".")
    if not cleaned:
        return None
    try:
        return max(0.0, float(cleaned))
    except (TypeError, ValueError):
        return None


def _safe_float(val: Any) -> float:
    parsed = _parse_optional_float(val)
    return 0.0 if parsed is None else parsed


def _extract_field(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    if hasattr(obj, key):
        return getattr(obj, key)
    extra = getattr(obj, "model_extra", None)
    if isinstance(extra, dict) and key in extra:
        return extra[key]
    raw_dict = getattr(obj, "__dict__", None)
    if isinstance(raw_dict, dict) and key in raw_dict:
        return raw_dict[key]
    return default


def _lookup_fallback_rates(model_slug: str) -> tuple[float, float, float, float]:
    low = str(model_slug or "").strip().lower()
    for pattern, rates in MODEL_FALLBACK_RATES_RUB_PER_1M:
        if pattern in low:
            return rates
    return DEFAULT_FALLBACK_RATES_RUB_PER_1M


def estimate_fallback_cost_rub(
    model_slug: str,
    prompt_tokens: int,
    cached_tokens: int,
    completion_tokens: int,
    reasoning_tokens: int = 0,
) -> float:
    in_rate, cache_rate, out_rate, reason_rate = _lookup_fallback_rates(model_slug)
    uncached_prompt = max(0, prompt_tokens - cached_tokens)
    base_completion = completion_tokens
    extra_reasoning = 0
    if reasoning_tokens > 0:
        if base_completion == 0:
            extra_reasoning = reasoning_tokens
        elif reasoning_tokens > base_completion:
            extra_reasoning = reasoning_tokens - base_completion
    total_rub = (
        (uncached_prompt * in_rate)
        + (cached_tokens * cache_rate)
        + (base_completion * out_rate)
        + (extra_reasoning * reason_rate)
    ) / 1_000_000.0
    return round(max(0.0, total_rub), 8)


def _extract_explicit_billing_cost(usage_obj: Any, payload_obj: Any = None) -> float | None:
    candidate_keys = ("cost", "total_cost", "cost_rub", "rub_cost", "price")
    candidates: list[float] = []

    for source_obj in (usage_obj, payload_obj):
        if source_obj is None:
            continue
        for key in candidate_keys:
            parsed = _parse_optional_float(_extract_field(source_obj, key, None))
            if parsed is not None:
                candidates.append(parsed)

        cost_details = _extract_field(source_obj, "cost_details", None)
        if cost_details is not None:
            for d_key in ("upstream_inference_cost", "total_cost", "cost", "cost_rub"):
                parsed = _parse_optional_float(_extract_field(cost_details, d_key, None))
                if parsed is not None:
                    candidates.append(parsed)

    if not candidates:
        return None
    for val in candidates:
        if val > 0.0:
            return val
    return candidates[0]


def extract_usage_metrics(
    usage_obj: Any,
    model_slug: str = "",
    payload_obj: Any = None,
) -> dict[str, Any]:
    if usage_obj is None and payload_obj is None:
        return {
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
            "reasoning_tokens": 0,
            "cost_rub": 0.0,
            "cost_source": "none",
        }
    prompt_tokens = _safe_int(_extract_field(usage_obj, "prompt_tokens", 0))
    completion_tokens = _safe_int(_extract_field(usage_obj, "completion_tokens", 0))

    p_details = _extract_field(usage_obj, "prompt_tokens_details", None)
    cached_tokens = _safe_int(_extract_field(p_details, "cached_tokens", None))
    if cached_tokens == 0:
        cached_tokens = _safe_int(_extract_field(usage_obj, "cached_tokens", 0))
    if cached_tokens > prompt_tokens and prompt_tokens > 0:
        cached_tokens = prompt_tokens

    c_details = _extract_field(usage_obj, "completion_tokens_details", None)
    reasoning_tokens = _safe_int(_extract_field(c_details, "reasoning_tokens", None))
    if reasoning_tokens == 0:
        reasoning_tokens = _safe_int(_extract_field(usage_obj, "reasoning_tokens", 0))

    explicit_cost = _extract_explicit_billing_cost(usage_obj, payload_obj=payload_obj)
    if explicit_cost is not None:
        cost_rub = explicit_cost
        cost_source = "api"
    elif prompt_tokens > 0 or completion_tokens > 0 or reasoning_tokens > 0:
        cost_rub = estimate_fallback_cost_rub(
            model_slug=model_slug,
            prompt_tokens=prompt_tokens,
            cached_tokens=cached_tokens,
            completion_tokens=completion_tokens,
            reasoning_tokens=reasoning_tokens,
        )
        cost_source = "fallback"
    else:
        cost_rub = 0.0
        cost_source = "none"

    return {
        "prompt_tokens": prompt_tokens,
        "cached_tokens": cached_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
        "cost_rub": cost_rub,
        "cost_source": cost_source,
    }


def log_if_reasoning_truncated(
    payload: Any,
    model_slug: str = "",
    source: str = "chat",
    slot: str = "",
) -> bool:
    """Log an explicit WARNING if completion was truncated on reasoning tokens with empty content."""
    if payload is None:
        return False
    choices = _extract_field(payload, "choices", None)
    choice = choices[0] if isinstance(choices, (list, tuple)) and choices else None
    finish_reason = str(_extract_field(choice, "finish_reason", "") or "").strip().lower()
    message = _extract_field(choice, "message", None)
    raw_content = _extract_field(message, "content", None)
    clean_content = str(raw_content or "").strip()

    usage_obj = _extract_field(payload, "usage", None)
    metrics = extract_usage_metrics(usage_obj, model_slug=model_slug, payload_obj=payload)
    comp_tok = metrics["completion_tokens"]
    reason_tok = metrics["reasoning_tokens"]

    is_length_empty = finish_reason == "length" and not clean_content
    is_reasoning_exhausted = (
        reason_tok > 0
        and comp_tok > 0
        and reason_tok >= comp_tok
        and (not clean_content or finish_reason == "length")
    )
    if not (is_length_empty or is_reasoning_exhausted):
        return False

    logger.warning(
        "LLM response truncated on reasoning (model=%s, source=%s, slot=%s, finish_reason=%s, completion_tokens=%d, reasoning_tokens=%d, empty_content=%s)",
        str(model_slug or "unknown"),
        str(source or "chat"),
        str(slot or "-"),
        finish_reason or "-",
        comp_tok,
        reason_tok,
        str(not clean_content),
    )
    return True


def _empty_bucket() -> dict[str, Any]:
    return {
        "requests": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "cost_rub": 0.0,
        "cache_hit_pct": 0.0,
    }


def _row_to_bucket(row: sqlite3.Row | tuple | None) -> dict[str, Any]:
    if not row:
        return _empty_bucket()
    requests = _safe_int(row[0])
    prompt_tokens = _safe_int(row[1])
    cached_tokens = _safe_int(row[2])
    completion_tokens = _safe_int(row[3])
    cost_rub = _safe_float(row[4])
    reasoning_tokens = _safe_int(row[5]) if len(row) > 5 else 0
    total_tokens = prompt_tokens + completion_tokens
    cache_hit_pct = (cached_tokens / prompt_tokens * 100.0) if prompt_tokens > 0 else 0.0
    return {
        "requests": requests,
        "prompt_tokens": prompt_tokens,
        "cached_tokens": cached_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": total_tokens,
        "cost_rub": round(cost_rub, 6),
        "cache_hit_pct": round(cache_hit_pct, 1),
    }


class UsageTracker:
    _instances: dict[str, "UsageTracker"] = {}
    _cls_lock = threading.Lock()

    def __new__(cls, db_path: str | None = None, *args, **kwargs):
        resolved = os.path.abspath(db_path or get_usage_db_path())
        with cls._cls_lock:
            inst = cls._instances.get(resolved)
            if inst is None:
                inst = super().__new__(cls)
                inst._initialized = False
                inst._resolved_path = resolved
                cls._instances[resolved] = inst
            return inst

    def __init__(self, db_path: str | None = None):
        if getattr(self, "_initialized", False):
            return
        self.db_path = os.path.abspath(
            db_path or getattr(self, "_resolved_path", None) or get_usage_db_path()
        )
        self.lock = threading.RLock()
        now = time.time()
        self._session_started_at = now
        self._ide_session_started_at = now
        self._daily_bypass_date = ""
        self._last_budget_alert_reason = ""
        self._alert_callbacks: list[Callable[[str], None]] = []
        self._cache_ttl_sec = STATS_CACHE_TTL_SECONDS
        self._stats_cache_value: dict[str, Any] | None = None
        self._stats_cache_expires_at = 0.0
        self._stats_cache_date = ""
        self._limits_cache_value: tuple[float, float] | None = None
        self._limits_cache_expires_at = 0.0
        self._init_db()
        self._initialized = True

    def _invalidate_cache_locked(self) -> None:
        self._stats_cache_value = None
        self._stats_cache_expires_at = 0.0
        self._stats_cache_date = ""
        self._limits_cache_value = None
        self._limits_cache_expires_at = 0.0

    def invalidate_cache(self) -> None:
        with self.lock:
            self._invalidate_cache_locked()

    @classmethod
    def clear_instances(cls):
        with cls._cls_lock:
            cls._instances.clear()

    def _get_connection(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self.lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS token_usage (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp REAL NOT NULL,
                        source TEXT NOT NULL,
                        slot TEXT NOT NULL,
                        model_slug TEXT NOT NULL,
                        prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        cached_tokens INTEGER NOT NULL DEFAULT 0,
                        completion_tokens INTEGER NOT NULL DEFAULT 0,
                        reasoning_tokens INTEGER NOT NULL DEFAULT 0,
                        cost_rub REAL NOT NULL DEFAULT 0.0,
                        trace_id TEXT NOT NULL DEFAULT ''
                    );
                    """
                )
                cursor.execute("PRAGMA table_info(token_usage);")
                existing_cols = {str(r[1]) for r in cursor.fetchall()}
                if "reasoning_tokens" not in existing_cols:
                    cursor.execute("ALTER TABLE token_usage ADD COLUMN reasoning_tokens INTEGER NOT NULL DEFAULT 0;")
                if "trace_id" not in existing_cols:
                    cursor.execute("ALTER TABLE token_usage ADD COLUMN trace_id TEXT NOT NULL DEFAULT '';")
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_token_usage_ts ON token_usage(timestamp);")
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_token_usage_source_ts ON token_usage(source, timestamp);")
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_token_usage_trace ON token_usage(trace_id);")
                conn.commit()
            finally:
                conn.close()

    def record_usage(
        self,
        source: str,
        slot: str,
        model_slug: str,
        prompt_tokens: int = 0,
        cached_tokens: int = 0,
        completion_tokens: int = 0,
        cost_rub: float = 0.0,
        timestamp: float | None = None,
        reasoning_tokens: int = 0,
        trace_id: str | None = None,
    ) -> int:
        ts = float(time.time() if timestamp is None else timestamp)
        clean_source = str(source or "chat").strip().lower() or "chat"
        clean_slot = str(slot or "kasumi").strip().lower() or "kasumi"
        clean_model = str(model_slug or "").strip()
        p_tok = _safe_int(prompt_tokens)
        c_tok = min(p_tok, _safe_int(cached_tokens)) if p_tok > 0 else _safe_int(cached_tokens)
        comp_tok = _safe_int(completion_tokens)
        r_tok = _safe_int(reasoning_tokens)
        cost = _safe_float(cost_rub)
        raw_trace = get_trace_id() if trace_id is None else str(trace_id)
        clean_trace = "" if not raw_trace or raw_trace == "-" else str(raw_trace).strip()

        with self.lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO token_usage (
                        timestamp, source, slot, model_slug,
                        prompt_tokens, cached_tokens, completion_tokens,
                        reasoning_tokens, cost_rub, trace_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ts, clean_source, clean_slot, clean_model, p_tok, c_tok, comp_tok, r_tok, cost, clean_trace),
                )
                conn.commit()
                self._invalidate_cache_locked()
                return int(cursor.lastrowid or 0)
            finally:
                conn.close()

    def record_from_usage_object(
        self,
        usage_obj: Any,
        source: str,
        slot: str,
        model_slug: str,
        timestamp: float | None = None,
        trace_id: str | None = None,
        payload_obj: Any = None,
    ) -> int:
        metrics = extract_usage_metrics(usage_obj, model_slug=model_slug, payload_obj=payload_obj)
        if (
            metrics["prompt_tokens"] == 0
            and metrics["completion_tokens"] == 0
            and metrics["reasoning_tokens"] == 0
            and metrics["cost_rub"] == 0.0
        ):
            return 0
        return self.record_usage(
            source=source,
            slot=slot,
            model_slug=model_slug,
            prompt_tokens=metrics["prompt_tokens"],
            cached_tokens=metrics["cached_tokens"],
            completion_tokens=metrics["completion_tokens"],
            cost_rub=metrics["cost_rub"],
            timestamp=timestamp,
            reasoning_tokens=metrics["reasoning_tokens"],
            trace_id=trace_id,
        )

    def record_from_response_payload(
        self,
        payload: Any,
        source: str,
        slot: str,
        model_slug: str,
        timestamp: float | None = None,
        trace_id: str | None = None,
    ) -> int:
        usage_obj = _extract_field(payload, "usage", None)
        if usage_obj is None and _extract_explicit_billing_cost(None, payload_obj=payload) is None:
            return 0
        return self.record_from_usage_object(
            usage_obj=usage_obj,
            source=source,
            slot=slot,
            model_slug=model_slug,
            timestamp=timestamp,
            trace_id=trace_id,
            payload_obj=payload,
        )

    def get_cost_by_trace_id(self, trace_id: str) -> dict[str, Any]:
        clean = str(trace_id or "").strip()
        if not clean or clean == "-":
            return _empty_bucket()
        with self.lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(cached_tokens), 0), "
                    "COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(cost_rub), 0.0), "
                    "COALESCE(SUM(reasoning_tokens), 0) "
                    "FROM token_usage WHERE trace_id = ?",
                    (clean,),
                )
                return _row_to_bucket(cursor.fetchone())
            finally:
                conn.close()

    def _query_aggregate_locked(
        self,
        conn: sqlite3.Connection,
        since_ts: float,
        source_filter: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        cursor = conn.cursor()
        if source_filter:
            placeholders = ",".join("?" for _ in source_filter)
            sql = (
                "SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(cached_tokens), 0), "
                "COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(cost_rub), 0.0), "
                "COALESCE(SUM(reasoning_tokens), 0) "
                f"FROM token_usage WHERE timestamp >= ? AND source IN ({placeholders})"
            )
            params: tuple[Any, ...] = (float(since_ts), *source_filter)
        else:
            sql = (
                "SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(cached_tokens), 0), "
                "COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(cost_rub), 0.0), "
                "COALESCE(SUM(reasoning_tokens), 0) "
                "FROM token_usage WHERE timestamp >= ?"
            )
            params = (float(since_ts),)
        cursor.execute(sql, params)
        return _row_to_bucket(cursor.fetchone())

    @staticmethod
    def _local_midnight_timestamp(now_ts: float | None = None) -> float:
        dt = datetime.fromtimestamp(time.time() if now_ts is None else float(now_ts))
        return dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    @staticmethod
    def _local_date_str(now_ts: float | None = None) -> str:
        dt = datetime.fromtimestamp(time.time() if now_ts is None else float(now_ts))
        return dt.strftime("%Y-%m-%d")

    def get_stats(self, now_ts: float | None = None) -> dict[str, Any]:
        use_cache = now_ts is None
        now = float(time.time() if now_ts is None else now_ts)
        today_date = self._local_date_str(now)
        today_start = self._local_midnight_timestamp(now)
        month_start = now - (30.0 * 86400.0)
        akira_sources = ("chat", "studio", "voice", "telegram", "compact", "memory", "vision", "vision_ambient")

        with self.lock:
            now_mono = time.monotonic()
            if (
                use_cache
                and self._stats_cache_value is not None
                and now_mono < self._stats_cache_expires_at
                and self._stats_cache_date == today_date
            ):
                return copy.deepcopy(self._stats_cache_value)

            conn = self._get_connection()
            try:
                session_bucket = self._query_aggregate_locked(conn, self._session_started_at)
                ide_session_bucket = self._query_aggregate_locked(
                    conn, self._ide_session_started_at, ("ide_bridge",)
                )
                today_bucket = self._query_aggregate_locked(conn, today_start)
                month_bucket = self._query_aggregate_locked(conn, month_start)

                today_ide = self._query_aggregate_locked(conn, today_start, ("ide_bridge",))
                today_akira = self._query_aggregate_locked(conn, today_start, akira_sources)
                month_ide = self._query_aggregate_locked(conn, month_start, ("ide_bridge",))
                month_akira = self._query_aggregate_locked(conn, month_start, akira_sources)
            finally:
                conn.close()

            stats_result = {
                "session": session_bucket,
                "ide_session": ide_session_bucket,
                "today": today_bucket,
                "month_30d": month_bucket,
                "by_source_today": {
                    "ide_bridge": today_ide,
                    "akira": today_akira,
                },
                "by_source_30d": {
                    "ide_bridge": month_ide,
                    "akira": month_akira,
                },
                "daily_bypass_active": self._daily_bypass_date == today_date,
                "last_budget_alert": self._last_budget_alert_reason,
            }
            if use_cache:
                self._stats_cache_value = copy.deepcopy(stats_result)
                self._stats_cache_expires_at = time.monotonic() + float(self._cache_ttl_sec)
                self._stats_cache_date = today_date
            return stats_result

    def reset_session_counters(self):
        now = time.time()
        with self.lock:
            self._session_started_at = now
            self._ide_session_started_at = now
            self._last_budget_alert_reason = ""
            self._invalidate_cache_locked()

    def allow_budget_bypass_today(self):
        with self.lock:
            self._daily_bypass_date = self._local_date_str()
            self._last_budget_alert_reason = ""
            self._invalidate_cache_locked()

    def clear_budget_bypass(self):
        with self.lock:
            self._daily_bypass_date = ""
            self._invalidate_cache_locked()

    def register_budget_alert_callback(self, callback: Callable[[str], None]):
        with self.lock:
            if callback not in self._alert_callbacks:
                self._alert_callbacks.append(callback)

    def notify_budget_alert(self, reason: str):
        with self.lock:
            self._last_budget_alert_reason = reason
            callbacks = list(self._alert_callbacks)
        for cb in callbacks:
            try:
                cb(reason)
            except Exception as exc:
                logger.warning("Budget alert callback failed: %s", exc)

    @staticmethod
    def get_budget_limits(cfg: dict | None = None) -> tuple[float, float]:
        data = cfg if isinstance(cfg, dict) else load_config()
        if not isinstance(data, dict):
            return DEFAULT_DAILY_BUDGET_LIMIT_RUB, DEFAULT_IDE_SESSION_LIMIT_RUB
        raw_daily = data.get("daily_budget_limit_rub", DEFAULT_DAILY_BUDGET_LIMIT_RUB)
        raw_ide = data.get("ide_session_limit_rub", DEFAULT_IDE_SESSION_LIMIT_RUB)
        try:
            daily_limit = float(raw_daily)
        except (TypeError, ValueError):
            daily_limit = DEFAULT_DAILY_BUDGET_LIMIT_RUB
        try:
            ide_limit = float(raw_ide)
        except (TypeError, ValueError):
            ide_limit = DEFAULT_IDE_SESSION_LIMIT_RUB
        return max(0.0, daily_limit), max(0.0, ide_limit)

    def _get_cached_budget_limits(self, cfg: dict | None = None) -> tuple[float, float]:
        if cfg is not None:
            return self.get_budget_limits(cfg)
        with self.lock:
            now_mono = time.monotonic()
            if self._limits_cache_value is not None and now_mono < self._limits_cache_expires_at:
                return self._limits_cache_value
            limits = self.get_budget_limits(None)
            self._limits_cache_value = limits
            self._limits_cache_expires_at = time.monotonic() + float(self._cache_ttl_sec)
            return limits

    def check_budget(
        self,
        source: str = "chat",
        cfg: dict | None = None,
        now_ts: float | None = None,
    ) -> tuple[bool, str]:
        daily_limit, ide_limit = self._get_cached_budget_limits(cfg)
        stats = self.get_stats(now_ts=now_ts)
        today_cost = float(stats["today"]["cost_rub"])
        ide_session_cost = float(stats["ide_session"]["cost_rub"])
        bypass_today = bool(stats.get("daily_bypass_active"))

        if daily_limit > 0.0 and not bypass_today and today_cost >= daily_limit:
            reason = (
                f"Превышен дневной лимит расходов на RouterAI: "
                f"{today_cost:.2f} ₽ из {daily_limit:.2f} ₽."
            )
            self.notify_budget_alert(reason)
            return False, reason

        clean_source = str(source or "chat").strip().lower()
        if clean_source == "ide_bridge" and ide_limit > 0.0 and ide_session_cost >= ide_limit:
            reason = (
                f"Превышен лимит непрерывной сессии IDE Bridge: "
                f"{ide_session_cost:.2f} ₽ из {ide_limit:.2f} ₽."
            )
            self.notify_budget_alert(reason)
            return False, reason

        return True, ""


def get_usage_tracker() -> UsageTracker:
    return UsageTracker()
