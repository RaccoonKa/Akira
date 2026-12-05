from datetime import datetime
import os
import sqlite3
import threading
import time
from typing import Any, Callable

from core.utils.config import get_user_data_path, load_config
from core.utils.platform_utils import get_default_user_data_dir

DEFAULT_DAILY_BUDGET_LIMIT_RUB = 50.0
DEFAULT_IDE_SESSION_LIMIT_RUB = 25.0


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


def _safe_float(val: Any) -> float:
    try:
        return max(0.0, float(val or 0.0))
    except (TypeError, ValueError):
        return 0.0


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


def extract_usage_metrics(usage_obj: Any) -> dict[str, Any]:
    if usage_obj is None:
        return {
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
            "cost_rub": 0.0,
        }
    prompt_tokens = _safe_int(_extract_field(usage_obj, "prompt_tokens", 0))
    completion_tokens = _safe_int(_extract_field(usage_obj, "completion_tokens", 0))
    details = _extract_field(usage_obj, "prompt_tokens_details", None)
    cached_tokens = _safe_int(_extract_field(details, "cached_tokens", None))
    if cached_tokens == 0:
        cached_tokens = _safe_int(_extract_field(usage_obj, "cached_tokens", 0))
    if cached_tokens > prompt_tokens and prompt_tokens > 0:
        cached_tokens = prompt_tokens
    cost_val = _extract_field(usage_obj, "cost", None)
    if cost_val is None:
        cost_val = _extract_field(usage_obj, "cost_rub", 0.0)
    cost_rub = _safe_float(cost_val)
    return {
        "prompt_tokens": prompt_tokens,
        "cached_tokens": cached_tokens,
        "completion_tokens": completion_tokens,
        "cost_rub": cost_rub,
    }


def _empty_bucket() -> dict[str, Any]:
    return {
        "requests": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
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
    total_tokens = prompt_tokens + completion_tokens
    cache_hit_pct = (cached_tokens / prompt_tokens * 100.0) if prompt_tokens > 0 else 0.0
    return {
        "requests": requests,
        "prompt_tokens": prompt_tokens,
        "cached_tokens": cached_tokens,
        "completion_tokens": completion_tokens,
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
        self._init_db()
        self._initialized = True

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
                        cost_rub REAL NOT NULL DEFAULT 0.0
                    );
                    """
                )
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_token_usage_ts ON token_usage(timestamp);")
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_token_usage_source_ts ON token_usage(source, timestamp);")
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
    ) -> int:
        ts = float(time.time() if timestamp is None else timestamp)
        clean_source = str(source or "chat").strip().lower() or "chat"
        clean_slot = str(slot or "kasumi").strip().lower() or "kasumi"
        clean_model = str(model_slug or "").strip()
        p_tok = _safe_int(prompt_tokens)
        c_tok = min(p_tok, _safe_int(cached_tokens)) if p_tok > 0 else _safe_int(cached_tokens)
        comp_tok = _safe_int(completion_tokens)
        cost = _safe_float(cost_rub)

        with self.lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO token_usage (
                        timestamp, source, slot, model_slug,
                        prompt_tokens, cached_tokens, completion_tokens, cost_rub
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ts, clean_source, clean_slot, clean_model, p_tok, c_tok, comp_tok, cost),
                )
                conn.commit()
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
    ) -> int:
        metrics = extract_usage_metrics(usage_obj)
        if (
            metrics["prompt_tokens"] == 0
            and metrics["completion_tokens"] == 0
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
        )

    def record_from_response_payload(
        self,
        payload: Any,
        source: str,
        slot: str,
        model_slug: str,
        timestamp: float | None = None,
    ) -> int:
        usage_obj = _extract_field(payload, "usage", None)
        if usage_obj is None:
            return 0
        return self.record_from_usage_object(
            usage_obj=usage_obj,
            source=source,
            slot=slot,
            model_slug=model_slug,
            timestamp=timestamp,
        )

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
                "COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(cost_rub), 0.0) "
                f"FROM token_usage WHERE timestamp >= ? AND source IN ({placeholders})"
            )
            params: tuple[Any, ...] = (float(since_ts), *source_filter)
        else:
            sql = (
                "SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(cached_tokens), 0), "
                "COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(cost_rub), 0.0) "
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
        now = float(time.time() if now_ts is None else now_ts)
        today_start = self._local_midnight_timestamp(now)
        month_start = now - (30.0 * 86400.0)
        akira_sources = ("chat", "studio", "voice", "telegram", "compact")

        with self.lock:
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

            return {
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
                "daily_bypass_active": self._daily_bypass_date == self._local_date_str(now),
                "last_budget_alert": self._last_budget_alert_reason,
            }

    def reset_session_counters(self):
        now = time.time()
        with self.lock:
            self._session_started_at = now
            self._ide_session_started_at = now
            self._last_budget_alert_reason = ""

    def allow_budget_bypass_today(self):
        with self.lock:
            self._daily_bypass_date = self._local_date_str()
            self._last_budget_alert_reason = ""

    def clear_budget_bypass(self):
        with self.lock:
            self._daily_bypass_date = ""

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
            except Exception:
                pass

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

    def check_budget(
        self,
        source: str = "chat",
        cfg: dict | None = None,
        now_ts: float | None = None,
    ) -> tuple[bool, str]:
        daily_limit, ide_limit = self.get_budget_limits(cfg)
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
