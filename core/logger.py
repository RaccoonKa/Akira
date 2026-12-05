import contextlib
import contextvars
import logging
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from logging.handlers import RotatingFileHandler

LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 3
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s [%(trace_id)s] %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_trace_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("akira_trace_id", default="-")
_config_lock = threading.Lock()
_configured = False
_sensitive_lock = threading.Lock()
_sensitive_values: set[str] = set()

_SECRET_PATTERNS = (
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-:=+/]{6,}", re.IGNORECASE),
    re.compile(r"((?:authorization|x-api-key|api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?)[A-Za-z0-9._\-:=+/]{6,}", re.IGNORECASE),
    re.compile(r"\bsk-(?:or-v\d+-)?[A-Za-z0-9._\-]{8,}\b"),
    re.compile(r"\by0_[A-Za-z0-9._\-]{10,}\b"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b"),
)


def mask_secret(value: str, visible_prefix: int = 4, visible_suffix: int = 3) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= visible_prefix + visible_suffix + 2:
        return "***"
    return f"{text[:visible_prefix]}...{text[-visible_suffix:]}"


def register_sensitive_value(value: str) -> None:
    text = str(value or "").strip()
    if len(text) < 8:
        return
    with _sensitive_lock:
        if len(_sensitive_values) > 256:
            _sensitive_values.clear()
        _sensitive_values.add(text)


def unregister_sensitive_value(value: str) -> None:
    text = str(value or "").strip()
    if not text:
        return
    with _sensitive_lock:
        _sensitive_values.discard(text)


def sanitize_log_text(text: str) -> str:
    if text is None:
        return ""
    result = str(text)
    with _sensitive_lock:
        known = sorted(_sensitive_values, key=len, reverse=True)
    for secret in known:
        if secret and secret in result:
            result = result.replace(secret, mask_secret(secret))
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            result = pattern.sub(r"\1[REDACTED]", result)
        else:
            result = pattern.sub("[REDACTED]", result)
    return result


def generate_trace_id() -> str:
    return uuid.uuid4().hex[:8]


def get_trace_id() -> str:
    return _trace_id_var.get()


def set_trace_id(trace_id: str | None = None) -> tuple[contextvars.Token, str]:
    clean = str(trace_id or "").strip() or generate_trace_id()
    token = _trace_id_var.set(clean)
    return token, clean


def reset_trace_id(token: contextvars.Token) -> None:
    try:
        _trace_id_var.reset(token)
    except (ValueError, LookupError, RuntimeError):
        return


@contextlib.contextmanager
def trace_context(trace_id: str | None = None):
    token, clean = set_trace_id(trace_id)
    try:
        yield clean
    finally:
        reset_trace_id(token)


class TraceIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "trace_id", None) or record.trace_id == "-":
            record.trace_id = get_trace_id()
        return True


class SanitizingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        if not getattr(record, "trace_id", None):
            record.trace_id = get_trace_id()
        formatted = super().format(record)
        return sanitize_log_text(formatted)


def get_default_log_path() -> str:
    root_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    primary = os.path.join(root_dir, "logs", "akira.log")
    try:
        os.makedirs(os.path.dirname(primary), exist_ok=True)
        return primary
    except (PermissionError, OSError):
        fallback = os.path.join(tempfile.gettempdir(), "akira_logs", "akira.log")
        os.makedirs(os.path.dirname(fallback), exist_ok=True)
        return fallback


def configure_logging(
    log_file: str | None = None,
    level: int = logging.INFO,
    max_bytes: int = LOG_MAX_BYTES,
    backup_count: int = LOG_BACKUP_COUNT,
    force: bool = False,
) -> logging.Logger:
    global _configured
    target_logger = logging.getLogger("akira")
    with _config_lock:
        if _configured and not force:
            return target_logger

        target_path = log_file or get_default_log_path()
        os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)

        for existing in list(target_logger.handlers):
            target_logger.removeHandler(existing)
            try:
                existing.close()
            except (OSError, ValueError):
                existing.stream = None

        formatter = SanitizingFormatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
        trace_filter = TraceIdFilter()

        file_handler = RotatingFileHandler(
            target_path,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        file_handler.addFilter(trace_filter)

        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        console_handler.addFilter(trace_filter)

        target_logger.setLevel(level)
        target_logger.propagate = False
        target_logger.addHandler(file_handler)
        target_logger.addHandler(console_handler)

        _configured = True
        return target_logger


def get_logger(name: str = "akira") -> logging.Logger:
    configure_logging()
    clean = str(name or "akira").strip()
    if clean == "akira" or clean.startswith("akira."):
        return logging.getLogger(clean)
    return logging.getLogger(f"akira.{clean}")


class track_stage(contextlib.ContextDecorator):
    def __init__(self, stage: str, logger: logging.Logger | None = None, extra: str = ""):
        self.stage = str(stage or "unknown").strip()
        self.logger = logger
        self.extra = str(extra or "").strip()
        self._start = 0.0
        self._token: contextvars.Token | None = None

    def __enter__(self):
        if get_trace_id() == "-":
            self._token, _ = set_trace_id()
        self._start = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        elapsed_ms = (time.perf_counter() - self._start) * 1000.0
        log = self.logger or get_logger("akira.timing")
        suffix = f" {self.extra}" if self.extra else ""
        if exc_type is not None:
            suffix = f"{suffix} status=error"
        log.info("stage=%s duration_ms=%.2f%s", self.stage, elapsed_ms, suffix)
        if self._token is not None:
            reset_trace_id(self._token)
            self._token = None
        return False
