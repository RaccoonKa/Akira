import os
import re
from pathlib import Path

_CYRILLIC_MAP = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "h",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "sch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}

WINDOWS_RESERVED_NAMES = frozenset({
    "con",
    "prn",
    "aux",
    "nul",
    "com1",
    "com2",
    "com3",
    "com4",
    "com5",
    "com6",
    "com7",
    "com8",
    "com9",
    "lpt1",
    "lpt2",
    "lpt3",
    "lpt4",
    "lpt5",
    "lpt6",
    "lpt7",
    "lpt8",
    "lpt9",
})

_WINDOWS_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_NON_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_MULTI_DASH_RE = re.compile(r"-{2,}")
_MAX_SLUG_LEN = 60


class ProjectPathError(ValueError):
    pass


class ProjectConflictError(FileExistsError):
    pass


def _transliterate(text: str) -> str:
    out: list[str] = []
    for ch in str(text or "").lower():
        if ch in _CYRILLIC_MAP:
            out.append(_CYRILLIC_MAP[ch])
        else:
            out.append(ch)
    return "".join(out)


def _has_traversal_syntax(raw: str) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    if ".." in text or "/" in text or "\\" in text:
        return True
    if text.startswith("~"):
        return True
    if len(text) >= 2 and text[1] == ":":
        return True
    return False


def sanitize_project_slug(
    raw: str,
    fallback: str = "akira-project",
    strict_traversal: bool = False,
) -> str:
    raw_text = str(raw or "").strip()
    if strict_traversal and _has_traversal_syntax(raw_text):
        raise ProjectPathError(f"Небезопасное имя папки проекта: {raw_text!r}")

    trans = _transliterate(raw_text)
    cleaned = _WINDOWS_FORBIDDEN_RE.sub("-", trans)
    cleaned = _NON_SLUG_RE.sub("-", cleaned)
    cleaned = _MULTI_DASH_RE.sub("-", cleaned)
    cleaned = cleaned.strip("- .")

    if len(cleaned) > _MAX_SLUG_LEN:
        cleaned = cleaned[:_MAX_SLUG_LEN].rstrip("- .")

    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback

    raw_stem = _NON_SLUG_RE.sub("", trans.strip().split(".", 1)[0]).lower()
    stem = cleaned.split(".", 1)[0].lower()
    if (
        raw_stem in WINDOWS_RESERVED_NAMES
        or stem in WINDOWS_RESERVED_NAMES
        or cleaned.lower() in WINDOWS_RESERVED_NAMES
    ):
        cleaned = f"proj-{cleaned}"

    cleaned = cleaned.rstrip(". ")
    if not cleaned:
        cleaned = fallback
    return cleaned


def derive_slug_from_idea(idea: str, fallback: str = "akira-project") -> str:
    words = re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9]+", str(idea or ""))
    if not words:
        return sanitize_project_slug(fallback, fallback="akira-project")
    selected = " ".join(words[:6])
    return sanitize_project_slug(selected, fallback=fallback, strict_traversal=False)


def normalize_projects_root(projects_root: str | Path) -> Path:
    raw = str(projects_root or "").strip()
    if not raw:
        raw = str(Path.home() / "Projects" / "akira-auto")
    expanded = os.path.expanduser(os.path.expandvars(raw))
    return Path(expanded).resolve()


def resolve_project_dir(
    projects_root: str | Path,
    slug: str,
    strict_slug: bool = True,
) -> Path:
    root = normalize_projects_root(projects_root)
    if strict_slug and _has_traversal_syntax(slug):
        raise ProjectPathError(f"Запрещённый выход за пределы projects_root: {slug!r}")

    safe_slug = sanitize_project_slug(slug, strict_traversal=strict_slug)
    candidate = (root / safe_slug).resolve()

    try:
        is_inside = candidate.is_relative_to(root)
    except AttributeError:
        is_inside = os.path.commonpath([str(root), str(candidate)]) == str(root)

    if not is_inside or candidate == root or candidate.parent != root:
        raise ProjectPathError(f"Итоговый путь выходит за пределы projects_root: {candidate}")

    return candidate


def is_dir_non_empty(path: Path) -> bool:
    if not path.exists():
        return False
    if not path.is_dir():
        return True
    try:
        next(path.iterdir())
        return True
    except StopIteration:
        return False


def ensure_clean_project_target(
    projects_root: str | Path,
    slug: str,
    allow_overwrite: bool = False,
    allow_suffix_on_conflict: bool = False,
    strict_slug: bool = True,
) -> Path:
    base_dir = resolve_project_dir(projects_root, slug, strict_slug=strict_slug)
    if not is_dir_non_empty(base_dir):
        return base_dir

    if allow_overwrite:
        return base_dir

    if allow_suffix_on_conflict:
        base_name = base_dir.name
        for idx in range(2, 100):
            candidate_slug = f"{base_name[:54].rstrip('-')}-{idx}"
            candidate = resolve_project_dir(projects_root, candidate_slug, strict_slug=True)
            if not is_dir_non_empty(candidate):
                return candidate
        raise ProjectConflictError(f"Не удалось подобрать свободную папку для {base_name}")

    raise ProjectConflictError(f"Папка проекта уже существует и не пуста: {base_dir}")
