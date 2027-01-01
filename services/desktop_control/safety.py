import fnmatch
import math
import os
from pathlib import Path
import re
from typing import Iterable

from services.agent_adapters.platform_helpers import detect_os_platform

BLOCKED_LINUX_PREFIXES = (
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/boot",
    "/sys",
    "/proc",
    "/dev",
    "/lib",
    "/lib64",
    "/root",
    "/var",
)

BLOCKED_WINDOWS_PREFIXES = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
    "c:\\system volume information",
    "c:\\$recycle.bin",
)

SENSITIVE_FILE_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa",
    "id_rsa*",
    "id_ed25519",
    "id_ed25519*",
    "*secret*",
    "*credential*",
    "*.kdbx",
    "*.vscdb",
    "*.p12",
    "*.pfx",
)

ALLOWED_TEXT_EXTENSIONS = frozenset({
    ".log",
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".ini",
})

PROTECTED_PROCESS_NAMES = frozenset({
    "systemd",
    "init",
    "kthreadd",
    "xorg",
    "xwayland",
    "gnome-shell",
    "cinnamon",
    "kwin_x11",
    "kwin_wayland",
    "plasmashell",
    "dbus-daemon",
    "explorer.exe",
    "wininit.exe",
    "csrss.exe",
    "lsass.exe",
    "services.exe",
    "svchost.exe",
    "smss.exe",
    "winlogon.exe",
    "dwm.exe",
    "system",
    "registry",
})

_SECRET_PREFIX_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|"
    r"ghu_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"glpat-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{25,}|ya29\.[0-9A-Za-z._-]{20,}|"
    r"xox[baprs]-[0-9A-Za-z-]{16,}|AKIA[0-9A-Z]{16})"
)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_KV_SECRET_RE = re.compile(
    r"\b(?:password|passwd|pwd|token|api[_-]?key|secret|access[_-]?key|client[_-]?secret)\s*[:=]\s*['\"]?([^\s'\",;]{6,})",
    re.IGNORECASE,
)
_CONTINUOUS_TOKEN_RE = re.compile(r"[A-Za-z0-9_/+=-]{32,}")
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def _normalize_windows_path_str(raw: str) -> str:
    return str(raw or "").strip().replace("/", "\\").rstrip("\\").lower()


def is_blocked_system_path(path: str | Path, os_platform: str | None = None) -> tuple[bool, str]:
    raw = str(path or "").strip()
    if not raw:
        return True, "Пустой путь запрещён."
    plat = detect_os_platform(os_platform)

    win_norm = _normalize_windows_path_str(raw)
    if re.match(r"^[a-z]:$", win_norm):
        return True, f"Корневой диск {raw} защищён от операций."
    for prefix in BLOCKED_WINDOWS_PREFIXES:
        if win_norm == prefix or win_norm.startswith(prefix + "\\"):
            return True, f"Системный путь {raw} защищён от операций."

    if plat == "win32" and not raw.startswith("/"):
        return False, ""

    try:
        resolved = Path(os.path.expanduser(raw)).resolve()
        resolved_str = resolved.as_posix()
    except Exception:
        resolved_str = raw.replace("\\", "/")

    if resolved_str in ("/", ""):
        return True, "Корневая директория '/' защищена от операций."

    for prefix in BLOCKED_LINUX_PREFIXES:
        if resolved_str == prefix or resolved_str.startswith(prefix + "/"):
            return True, f"Системная директория {prefix} защищена от операций."

    return False, ""


def validate_organize_directory(
    path: str | Path,
    allowed_dirs: Iterable[str | Path] | None = None,
    os_platform: str | None = None,
) -> tuple[bool, Path | None, str]:
    raw = str(path or "").strip()
    if not raw:
        return False, None, "Не указана папка для разбора."

    raw_parts = Path(raw).parts
    if ".." in raw_parts:
        return False, None, "Выход за пределы каталога через '..' запрещён."

    blocked, reason = is_blocked_system_path(raw, os_platform=os_platform)
    if blocked:
        return False, None, reason

    resolved = Path(os.path.expanduser(raw)).resolve()
    blocked_res, reason_res = is_blocked_system_path(resolved, os_platform=os_platform)
    if blocked_res:
        return False, None, reason_res

    home = Path.home().resolve()
    if resolved == home:
        return False, None, "Домашняя директория целиком не разбирается — укажи Downloads или Desktop."

    allowed_list = (
        [Path(os.path.expanduser(str(item))).resolve() for item in allowed_dirs]
        if allowed_dirs is not None
        else [home / "Downloads", home / "Desktop"]
    )

    for root in allowed_list:
        try:
            resolved.relative_to(root)
            return True, resolved, ""
        except ValueError:
            continue

    return False, None, f"Папка {resolved} не входит в список разрешённых для авто-разбора."


def is_sensitive_filename(path: str | Path) -> tuple[bool, str]:
    target = Path(path)
    name_low = target.name.lower()
    for pattern in SENSITIVE_FILE_PATTERNS:
        if fnmatch.fnmatch(name_low, pattern):
            return True, f"Чтение чувствительного файла '{target.name}' заблокировано политикой безопасности."
    parts_low = [p.lower() for p in target.parts]
    if ".ssh" in parts_low or ".gnupg" in parts_low or ".aws" in parts_low:
        return True, f"Чтение файлов из защищённой директории '{target.parent.name}' заблокировано."
    return False, ""


def validate_readable_file(
    path: str | Path,
    allowed_extensions: Iterable[str] | None = None,
    max_bytes: int = 2 * 1024 * 1024,
    os_platform: str | None = None,
) -> tuple[bool, Path | None, str]:
    raw = str(path or "").strip()
    if not raw:
        return False, None, "Не указан файл для чтения."

    blocked, reason = is_blocked_system_path(raw, os_platform=os_platform)
    if blocked:
        return False, None, reason

    resolved = Path(os.path.expanduser(raw)).resolve()
    blocked_res, reason_res = is_blocked_system_path(resolved, os_platform=os_platform)
    if blocked_res:
        return False, None, reason_res

    sensitive, sens_reason = is_sensitive_filename(resolved)
    if sensitive:
        return False, None, sens_reason

    if not resolved.exists():
        return False, None, f"Файл не найден: {resolved}"
    if not resolved.is_file():
        return False, None, f"Путь не является обычным файлом: {resolved}"

    ext = resolved.suffix.lower()
    allowed_set = (
        {str(e).lower() for e in allowed_extensions}
        if allowed_extensions is not None
        else set(ALLOWED_TEXT_EXTENSIONS)
    )
    if ext not in allowed_set:
        return False, None, f"Расширение '{ext or 'без расширения'}' не входит в список разрешённых текстовых файлов."

    try:
        with open(resolved, "rb") as fh:
            sample = fh.read(min(4096, max(512, int(max_bytes))))
        if b"\x00" in sample:
            return False, None, "Файл выглядит бинарным и не может быть безопасно прочитан как текст."
    except OSError as exc:
        return False, None, f"Не удалось открыть файл: {exc}"

    return True, resolved, ""


def _shannon_entropy(token: str) -> float:
    if not token:
        return 0.0
    counts: dict[str, int] = {}
    for ch in token:
        counts[ch] = counts.get(ch, 0) + 1
    length = float(len(token))
    ent = 0.0
    for cnt in counts.values():
        p = cnt / length
        ent -= p * math.log2(p)
    return ent


def _has_mixed_char_classes(token: str) -> bool:
    classes = 0
    if any("a" <= c <= "z" for c in token):
        classes += 1
    if any("A" <= c <= "Z" for c in token):
        classes += 1
    if any("0" <= c <= "9" for c in token):
        classes += 1
    return classes >= 3 or (classes >= 2 and len(token) >= 40)


def looks_like_secret(text: str) -> tuple[bool, str]:
    raw = str(text or "")
    if not raw.strip():
        return False, ""
    if _PRIVATE_KEY_RE.search(raw):
        return True, "private_key"
    if _JWT_RE.search(raw):
        return True, "jwt"
    if _BEARER_RE.search(raw):
        return True, "bearer_token"
    if _SECRET_PREFIX_RE.search(raw):
        return True, "api_key"
    if _KV_SECRET_RE.search(raw):
        return True, "secret_assignment"

    for chunk in raw.split():
        cleaned = chunk.strip("\"'()[]{}<>,.;:")
        if len(cleaned) < 32:
            continue
        if _URL_SCHEME_RE.match(cleaned):
            continue
        if cleaned.startswith("/") or "\\" in cleaned:
            continue
        match = _CONTINUOUS_TOKEN_RE.search(cleaned)
        if not match:
            continue
        cand = match.group(0)
        if _has_mixed_char_classes(cand) and _shannon_entropy(cand) >= 3.85:
            return True, "high_entropy_token"
    return False, ""


def is_protected_process(
    pid: int,
    name: str = "",
    own_pid: int | None = None,
    parent_pid: int | None = None,
) -> tuple[bool, str]:
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return True, "Некорректный PID процесса."

    if pid_int <= 1:
        return True, f"Системный процесс с PID {pid_int} защищён от завершения."

    my_pid = os.getpid() if own_pid is None else int(own_pid)
    if pid_int == my_pid:
        return True, "Нельзя завершить собственный процесс Акиры."

    my_ppid = os.getppid() if parent_pid is None else int(parent_pid)
    if my_ppid > 0 and pid_int == my_ppid:
        return True, "Нельзя завершить родительский процесс Акиры."

    norm_name = str(name or "").strip().lower()
    if norm_name in PROTECTED_PROCESS_NAMES:
        return True, f"Критичный системный процесс '{name}' защищён от завершения."

    return False, ""
