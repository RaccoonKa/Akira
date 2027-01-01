from collections import Counter
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Iterable
import uuid

from core.logger import get_logger
from core.utils.config import CONFIG_DIR
from services.agent_adapters.platform_helpers import detect_os_platform
from services.desktop_control.models import (
    ConfirmationPlan,
    DesktopActionResult,
    RiskLevel,
    UndoRecord,
    load_desktop_control_config,
    new_plan_id,
)
from services.desktop_control.safety import (
    ALLOWED_TEXT_EXTENSIONS,
    validate_organize_directory,
    validate_readable_file,
)

logger = get_logger("desktop_control.file_manager")

DEFAULT_UNDO_JOURNAL_PATH = Path(CONFIG_DIR) / "desktop_control_undo.json"

SKIP_SEARCH_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".cache",
})

INCOMPLETE_DOWNLOAD_EXTS = frozenset({
    ".part",
    ".crdownload",
    ".tmp",
    ".download",
    ".opdownload",
})

ORGANIZE_CATEGORY_EXTS: dict[str, set[str]] = {
    "Документы": {".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".xls", ".xlsx", ".ods", ".csv", ".ppt", ".pptx", ".odp", ".epub", ".fb2"},
    "Архивы": {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst"},
    "Картинки": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".ico", ".tiff", ".heic"},
    "Видео": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".flv", ".m4v"},
    "Аудио": {".mp3", ".wav", ".flac", ".ogg", ".opus", ".m4a", ".aac", ".wma"},
    "Установщики": {".exe", ".msi", ".deb", ".rpm", ".appimage", ".dmg", ".pkg", ".iso", ".apk"},
    "Код": {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".scss", ".json", ".yaml", ".yml", ".toml", ".xml", ".sql", ".sh", ".bat", ".ps1", ".c", ".cpp", ".h", ".rs", ".go", ".java", ".kt", ".cs"},
}


def default_user_search_roots() -> list[Path]:
    home = Path.home()
    roots = [
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
        home / "Projects",
    ]
    return [r.resolve() for r in roots if r.exists() and r.is_dir()]


def _format_size(num_bytes: int) -> str:
    val = float(max(0, int(num_bytes)))
    if val >= 1024 ** 3:
        return f"{val / (1024 ** 3):.2f} ГБ"
    if val >= 1024 ** 2:
        return f"{val / (1024 ** 2):.1f} МБ"
    if val >= 1024:
        return f"{val / 1024:.1f} КБ"
    return f"{int(val)} Б"


def _categorize_extension(ext: str) -> str:
    low = str(ext or "").lower()
    for category, exts in ORGANIZE_CATEGORY_EXTS.items():
        if low in exts:
            return category
    return "Прочее"


def _resolve_non_colliding_path(dst: Path, reserved: set[Path] | None = None) -> Path:
    used = reserved if reserved is not None else set()
    if not dst.exists() and dst not in used:
        return dst
    stem = dst.stem
    suffix = dst.suffix
    parent = dst.parent
    idx = 1
    while True:
        candidate = parent / f"{stem} ({idx}){suffix}"
        if not candidate.exists() and candidate not in used:
            return candidate
        idx += 1


def search_files(
    query: str = "",
    extension: str = "",
    days: int | None = None,
    min_size_mb: float | None = None,
    largest: bool = False,
    limit: int = 10,
    search_roots: Iterable[str | Path] | None = None,
    max_depth: int = 4,
    max_scanned: int = 25000,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    roots = (
        [Path(os.path.expanduser(str(r))).resolve() for r in search_roots if Path(os.path.expanduser(str(r))).exists()]
        if search_roots is not None
        else default_user_search_roots()
    )
    if not roots:
        return DesktopActionResult(
            ok=False,
            action="search_files",
            risk_level=RiskLevel.GREEN,
            summary="Пользовательские папки для поиска не найдены.",
            os_platform=plat,
            status="unavailable",
        )

    needle = str(query or "").strip().lower()
    ext_norm = str(extension or "").strip().lower()
    if ext_norm and not ext_norm.startswith("."):
        ext_norm = "." + ext_norm
    min_mtime = (time.time() - float(days) * 86400.0) if days is not None and days > 0 else None
    min_bytes = int(float(min_size_mb) * 1024 * 1024) if min_size_mb is not None and min_size_mb > 0 else None

    matches: list[dict[str, Any]] = []
    scanned = 0
    seen_files: set[str] = set()

    for root in roots:
        root_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            cur = Path(dirpath)
            depth = len(cur.parts) - root_depth
            dirnames[:] = [
                d for d in dirnames
                if d not in SKIP_SEARCH_DIRS and not d.startswith(".") and depth < max_depth
            ]
            for fname in filenames:
                if fname.startswith("."):
                    continue
                scanned += 1
                if scanned > max_scanned:
                    break
                fpath = cur / fname
                key = str(fpath)
                if key in seen_files:
                    continue
                seen_files.add(key)

                if needle and needle not in fname.lower():
                    continue
                if ext_norm and fpath.suffix.lower() != ext_norm:
                    continue
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                if min_mtime is not None and st.st_mtime < min_mtime:
                    continue
                if min_bytes is not None and st.st_size < min_bytes:
                    continue
                matches.append(
                    {
                        "path": str(fpath),
                        "name": fname,
                        "size_bytes": int(st.st_size),
                        "size_human": _format_size(st.st_size),
                        "mtime": float(st.st_mtime),
                    }
                )
            if scanned > max_scanned:
                break

    if largest:
        matches.sort(key=lambda item: item["size_bytes"], reverse=True)
    else:
        matches.sort(key=lambda item: item["mtime"], reverse=True)

    capped = matches[: max(1, int(limit))]
    if not capped:
        return DesktopActionResult(
            ok=True,
            action="search_files",
            risk_level=RiskLevel.GREEN,
            summary="Подходящих файлов в пользовательских папках не найдено.",
            details={"files": [], "scanned": scanned},
            os_platform=plat,
            status="done",
            speak_text="Подходящих файлов не нашла.",
        )

    title = f"Топ-{len(capped)} самых тяжёлых файлов:" if largest else f"Найденные файлы ({len(capped)} из {len(matches)}):"
    lines = [title]
    for idx, item in enumerate(capped, start=1):
        lines.append(f"{idx}. {item['name']} — {item['size_human']} ({item['path']})")

    return DesktopActionResult(
        ok=True,
        action="search_files",
        risk_level=RiskLevel.GREEN,
        summary="\n".join(lines),
        details={"files": capped, "total_matches": len(matches), "scanned": scanned},
        os_platform=plat,
        status="done",
        speak_text=f"Нашла {len(matches)} файлов. Список уже в чате.",
    )


def _locate_readable_candidate(path_str: str, search_roots: Iterable[str | Path] | None = None) -> Path:
    expanded = Path(os.path.expanduser(str(path_str or "").strip()))
    if expanded.is_absolute() or expanded.exists():
        return expanded
    roots = (
        [Path(os.path.expanduser(str(r))) for r in search_roots]
        if search_roots is not None
        else default_user_search_roots()
    )
    for root in roots:
        cand = root / expanded
        if cand.exists():
            return cand
    return expanded


def read_text_file_tail(
    path_str: str,
    lines: int | None = None,
    max_bytes: int = 65536,
    search_roots: Iterable[str | Path] | None = None,
    config_path: str | Path | None = None,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    cfg = load_desktop_control_config(config_path)
    tail_n = max(1, min(400, int(lines if lines is not None else cfg.get("log_tail_lines", 80))))
    candidate = _locate_readable_candidate(path_str, search_roots=search_roots)

    ok, resolved, err = validate_readable_file(
        candidate,
        allowed_extensions=ALLOWED_TEXT_EXTENSIONS,
        max_bytes=max_bytes,
        os_platform=plat,
    )
    if not ok or resolved is None:
        return DesktopActionResult(
            ok=False,
            action="read_file_tail",
            risk_level=RiskLevel.GREEN,
            summary=err or "Чтение файла запрещено.",
            os_platform=plat,
            status="error",
            speak_text="Не могу прочитать этот файл.",
        )

    try:
        file_size = resolved.stat().st_size
        read_len = min(file_size, max(1024, int(max_bytes)))
        with open(resolved, "rb") as fh:
            if file_size > read_len:
                fh.seek(file_size - read_len)
            chunk = fh.read(read_len)
        if b"\x00" in chunk:
            return DesktopActionResult(
                ok=False,
                action="read_file_tail",
                risk_level=RiskLevel.GREEN,
                summary="Файл содержит бинарные данные и не может быть прочитан.",
                os_platform=plat,
                status="error",
            )
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError:
            text = chunk.decode("cp1251", errors="replace")
    except OSError as exc:
        return DesktopActionResult(
            ok=False,
            action="read_file_tail",
            risk_level=RiskLevel.GREEN,
            summary=f"Ошибка чтения файла: {exc}",
            os_platform=plat,
            status="error",
        )

    all_lines = text.splitlines()
    selected = all_lines[-tail_n:] if len(all_lines) > tail_n else all_lines
    body = "\n".join(selected)
    header = f"Хвост файла {resolved.name} (последние {len(selected)} строк из {resolved}):"
    return DesktopActionResult(
        ok=True,
        action="read_file_tail",
        risk_level=RiskLevel.GREEN,
        summary=f"{header}\n```\n{body}\n```",
        details={"path": str(resolved), "lines_count": len(selected), "content": body},
        os_platform=plat,
        status="done",
        speak_text=f"Вывела последние {len(selected)} строк файла {resolved.name} в чат.",
    )


def _resolve_organize_target_alias(target: str) -> Path:
    raw = str(target or "").strip()
    low = raw.lower()
    if not raw or low in ("downloads", "загрузки", "загрузках", "загрузок"):
        return Path.home() / "Downloads"
    if low in ("desktop", "рабочий стол", "рабочем столе", "рабочего стола"):
        return Path.home() / "Desktop"
    return Path(os.path.expanduser(raw))


def plan_organize_directory(
    target: str = "downloads",
    config: dict[str, Any] | None = None,
    ttl_sec: float | None = None,
    os_platform: str | None = None,
) -> ConfirmationPlan | DesktopActionResult:
    plat = detect_os_platform(os_platform)
    cfg = config if config is not None else load_desktop_control_config()
    allowed_dirs = cfg.get("allowed_organize_dirs", ["~/Downloads", "~/Desktop"])
    effective_ttl = float(ttl_sec if ttl_sec is not None else cfg.get("confirmation_ttl_sec", 300))

    target_path = _resolve_organize_target_alias(target)
    ok, resolved, err = validate_organize_directory(target_path, allowed_dirs=allowed_dirs, os_platform=plat)
    if not ok or resolved is None:
        return DesktopActionResult(
            ok=False,
            action="organize_directory",
            risk_level=RiskLevel.YELLOW,
            summary=err or "Папка недоступна для разбора.",
            os_platform=plat,
            status="error",
            speak_text="Эту папку нельзя разбирать автоматически.",
        )

    if not resolved.exists() or not resolved.is_dir():
        return DesktopActionResult(
            ok=False,
            action="organize_directory",
            risk_level=RiskLevel.YELLOW,
            summary=f"Папка не найдена: {resolved}",
            os_platform=plat,
            status="error",
        )

    planned_moves: list[dict[str, str]] = []
    reserved_dsts: set[Path] = set()
    category_counts: Counter[str] = Counter()

    try:
        entries = sorted(resolved.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        return DesktopActionResult(
            ok=False,
            action="organize_directory",
            risk_level=RiskLevel.YELLOW,
            summary=f"Не удалось прочитать содержимое папки {resolved}: {exc}",
            os_platform=plat,
            status="error",
        )

    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_symlink() or not entry.is_file():
            continue
        if entry.suffix.lower() in INCOMPLETE_DOWNLOAD_EXTS:
            continue
        category = _categorize_extension(entry.suffix)
        dst_dir = resolved / category
        dst_path = _resolve_non_colliding_path(dst_dir / entry.name, reserved=reserved_dsts)
        reserved_dsts.add(dst_path)
        planned_moves.append(
            {
                "src": str(entry),
                "dst": str(dst_path),
                "category": category,
            }
        )
        category_counts[category] += 1

    if not planned_moves:
        return DesktopActionResult(
            ok=True,
            action="organize_directory",
            risk_level=RiskLevel.YELLOW,
            summary=f"В папке {resolved} нечего раскладывать — всё уже аккуратно или нет подходящих файлов.",
            details={"target_dir": str(resolved), "planned_count": 0},
            os_platform=plat,
            status="done",
            speak_text="В этой папке уже всё разобрано.",
        )

    preview_lines = [
        f"Папка: {resolved}",
        f"Файлов к переносу: {len(planned_moves)}",
        "Категории: " + ", ".join(f"{cat} ({cnt})" for cat, cnt in category_counts.most_common()),
    ]
    for sample in planned_moves[:5]:
        src_name = Path(sample["src"]).name
        dst_rel = Path(sample["dst"]).relative_to(resolved)
        preview_lines.append(f"{src_name} → {dst_rel.as_posix()}")
    if len(planned_moves) > 5:
        preview_lines.append(f"...и ещё {len(planned_moves) - 5} файл(ов)")

    return ConfirmationPlan(
        plan_id=new_plan_id(),
        action="organize_directory",
        risk_level=RiskLevel.YELLOW,
        title=f"Разобрать папку «{resolved.name}»?",
        preview_lines=preview_lines,
        payload={
            "target_dir": str(resolved),
            "allowed_dirs": [str(d) for d in allowed_dirs],
            "moves": planned_moves,
        },
        expires_at=time.time() + effective_ttl,
    )


def _save_undo_journal_atomic(records: list[UndoRecord], journal_path: Path) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = journal_path.with_suffix(journal_path.suffix + ".tmp")
    payload = {"records": [rec.to_dict() for rec in records[-20:]]}
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, journal_path)


def _load_undo_journal(journal_path: Path) -> list[UndoRecord]:
    if not journal_path.exists():
        return []
    try:
        raw = json.loads(journal_path.read_text(encoding="utf-8"))
        items = raw.get("records") if isinstance(raw, dict) else []
        if not isinstance(items, list):
            return []
        return [UndoRecord.from_dict(item) for item in items if isinstance(item, dict)]
    except Exception as exc:
        logger.warning("Failed to read undo journal %s: %s", journal_path, exc)
        return []


def apply_organize_plan(
    payload: dict[str, Any],
    journal_path: Path | None = None,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    jpath = Path(journal_path) if journal_path is not None else DEFAULT_UNDO_JOURNAL_PATH
    target_dir_raw = str(payload.get("target_dir") or "")
    allowed_dirs = payload.get("allowed_dirs")
    ok, resolved_target, err = validate_organize_directory(target_dir_raw, allowed_dirs=allowed_dirs, os_platform=plat)
    if not ok or resolved_target is None:
        return DesktopActionResult(
            ok=False,
            action="organize_directory",
            risk_level=RiskLevel.YELLOW,
            summary=err or "Недопустимая папка для разбора.",
            os_platform=plat,
            status="error",
        )

    planned = payload.get("moves") or []
    completed: list[dict[str, str]] = []
    skipped = 0

    for item in planned:
        src = Path(str(item.get("src") or ""))
        dst_planned = Path(str(item.get("dst") or ""))
        if not src.exists() or not src.is_file():
            skipped += 1
            continue
        try:
            src.resolve().relative_to(resolved_target)
            dst_planned.parent.mkdir(parents=True, exist_ok=True)
            dst_final = _resolve_non_colliding_path(dst_planned)
            dst_final.resolve().relative_to(resolved_target)
            shutil.move(str(src), str(dst_final))
            completed.append({"src": str(src), "dst": str(dst_final)})
        except Exception as exc:
            logger.warning("Organize move skipped (%s -> %s): %s", src, dst_planned, exc)
            skipped += 1

    if completed:
        records = _load_undo_journal(jpath)
        records.append(
            UndoRecord(
                record_id=uuid.uuid4().hex[:12],
                action="organize_directory",
                created_at=time.time(),
                target_dir=str(resolved_target),
                moves=completed,
            )
        )
        try:
            _save_undo_journal_atomic(records, jpath)
        except Exception as exc:
            logger.warning("Failed to save undo journal: %s", exc)

    extra = f" (пропущено: {skipped})" if skipped else ""
    summary = f"Готово! Разложила {len(completed)} файл(ов) в «{resolved_target.name}»{extra}. Можно откатить при необходимости."
    return DesktopActionResult(
        ok=True,
        action="organize_directory",
        risk_level=RiskLevel.YELLOW,
        summary=summary,
        details={"target_dir": str(resolved_target), "moved": len(completed), "skipped": skipped},
        os_platform=plat,
        status="done",
        undo_available=bool(completed),
        speak_text=f"Разложила {len(completed)} файлов по категориям.",
    )


def undo_last_organize(
    journal_path: Path | None = None,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    jpath = Path(journal_path) if journal_path is not None else DEFAULT_UNDO_JOURNAL_PATH
    records = _load_undo_journal(jpath)
    if not records:
        return DesktopActionResult(
            ok=False,
            action="undo_organize",
            risk_level=RiskLevel.YELLOW,
            summary="Журнал отката пуст — нет сохранённых разборов папок.",
            os_platform=plat,
            status="error",
            speak_text="Нет операций для отката.",
        )

    last = records.pop()
    restored = 0
    skipped = 0
    touched_dirs: set[Path] = set()

    for move in reversed(last.moves):
        src_orig = Path(move["src"])
        dst_curr = Path(move["dst"])
        if not dst_curr.exists():
            skipped += 1
            continue
        try:
            src_orig.parent.mkdir(parents=True, exist_ok=True)
            restore_target = _resolve_non_colliding_path(src_orig)
            touched_dirs.add(dst_curr.parent)
            shutil.move(str(dst_curr), str(restore_target))
            restored += 1
        except Exception as exc:
            logger.warning("Undo move failed (%s -> %s): %s", dst_curr, src_orig, exc)
            skipped += 1

    target_root = Path(last.target_dir) if last.target_dir else None
    for cat_dir in touched_dirs:
        try:
            if target_root is not None and cat_dir.resolve() != target_root.resolve():
                if cat_dir.exists() and cat_dir.is_dir() and not any(cat_dir.iterdir()):
                    cat_dir.rmdir()
        except Exception:
            continue

    try:
        _save_undo_journal_atomic(records, jpath)
    except Exception as exc:
        logger.warning("Failed to update undo journal after rollback: %s", exc)

    extra = f" (пропущено: {skipped})" if skipped else ""
    return DesktopActionResult(
        ok=True,
        action="undo_organize",
        risk_level=RiskLevel.YELLOW,
        summary=f"Откатила последний разбор: возвращено {restored} файл(ов){extra}.",
        details={"restored": restored, "skipped": skipped, "record_id": last.record_id},
        os_platform=plat,
        status="done",
        undo_available=bool(records),
        speak_text=f"Откатила разбор и вернула {restored} файлов на место.",
    )
