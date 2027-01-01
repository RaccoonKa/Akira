from collections import defaultdict
import hashlib
import os
from pathlib import Path
import re
import shutil
import tarfile
from typing import Any, Iterable
import zipfile

from core.logger import get_logger
from services.agent_adapters.platform_helpers import detect_os_platform
from services.desktop_control.file_manager import (
    INCOMPLETE_DOWNLOAD_EXTS,
    SKIP_SEARCH_DIRS,
    _format_size,
    _resolve_non_colliding_path,
)
from services.desktop_control.models import (
    DesktopActionResult,
    RiskLevel,
    load_desktop_control_config,
)
from services.desktop_control.safety import (
    is_blocked_system_path,
    is_sensitive_filename,
)

logger = get_logger("desktop_control.file_tools")

DEFAULT_ALLOWED_FILE_TOOL_DIRS = (
    "~/Downloads",
    "~/Desktop",
    "~/Documents",
    "~/Pictures",
    "~/Projects",
)

SUPPORTED_IMAGE_EXTS = frozenset({".webp", ".png", ".jpg", ".jpeg"})
SUPPORTED_ARCHIVE_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tar", ".zip")

_DIR_ALIASES: dict[str, str] = {
    "downloads": "~/Downloads",
    "загрузки": "~/Downloads",
    "загрузках": "~/Downloads",
    "загрузок": "~/Downloads",
    "desktop": "~/Desktop",
    "рабочий стол": "~/Desktop",
    "рабочем столе": "~/Desktop",
    "рабочего стола": "~/Desktop",
    "documents": "~/Documents",
    "документы": "~/Documents",
    "документах": "~/Documents",
    "pictures": "~/Pictures",
    "картинки": "~/Pictures",
    "картинках": "~/Pictures",
    "изображения": "~/Pictures",
    "изображениях": "~/Pictures",
    "projects": "~/Projects",
    "проекты": "~/Projects",
    "проектах": "~/Projects",
}

_NATURAL_SPLIT_RE = re.compile(r"(\d+)")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _natural_sort_key(path: Path) -> list[Any]:
    parts = _NATURAL_SPLIT_RE.split(path.name.lower())
    key: list[Any] = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part))
    return key


def _get_allowed_roots(
    cfg: dict[str, Any],
    allowed_dirs: Iterable[str | Path] | None = None,
) -> list[Path]:
    raw_list = (
        list(allowed_dirs)
        if allowed_dirs is not None
        else list(cfg.get("allowed_file_tool_dirs") or DEFAULT_ALLOWED_FILE_TOOL_DIRS)
    )
    roots: list[Path] = []
    seen: set[Path] = set()
    for item in raw_list:
        p = Path(os.path.expanduser(str(item))).resolve()
        if p not in seen:
            seen.add(p)
            roots.append(p)
    return roots


def _is_within_allowed_roots(resolved: Path, allowed_roots: list[Path]) -> bool:
    for root in allowed_roots:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _validate_path_inside_allowed(
    raw_path: str | Path,
    allowed_roots: list[Path],
    os_platform: str | None = None,
) -> tuple[bool, Path | None, str]:
    raw = str(raw_path or "").strip()
    if not raw:
        return False, None, "Не указан путь."
    if ".." in Path(raw).parts:
        return False, None, "Выход за пределы директории через '..' запрещён."
    blocked, reason = is_blocked_system_path(raw, os_platform=os_platform)
    if blocked:
        return False, None, reason
    resolved = Path(os.path.expanduser(raw)).resolve()
    blocked_res, reason_res = is_blocked_system_path(resolved, os_platform=os_platform)
    if blocked_res:
        return False, None, reason_res
    if not _is_within_allowed_roots(resolved, allowed_roots):
        return False, None, f"Путь {resolved} находится вне разрешённых пользовательских папок."
    return True, resolved, ""


def resolve_user_target(
    raw_target: str,
    allowed_roots: list[Path],
    os_platform: str | None = None,
    prefer_dirs: bool = False,
    extensions_filter: frozenset[str] | None = None,
) -> tuple[Path | None, list[Path], str]:
    cleaned = str(raw_target or "").strip().strip("\"'«»")
    if not cleaned:
        return None, [], "Не указан файл или папка."

    low = cleaned.lower()
    if low in _DIR_ALIASES:
        cand = Path(os.path.expanduser(_DIR_ALIASES[low])).resolve()
        ok, res, err = _validate_path_inside_allowed(cand, allowed_roots, os_platform=os_platform)
        if not ok or res is None:
            return None, [], err
        if not res.exists():
            return None, [], f"Папка не найдена: {res}"
        return res, [], ""

    looks_like_path = (
        cleaned.startswith("~")
        or cleaned.startswith("/")
        or "\\" in cleaned
        or "/" in cleaned
        or bool(_WIN_DRIVE_RE.match(cleaned))
    )
    if looks_like_path:
        ok, res, err = _validate_path_inside_allowed(cleaned, allowed_roots, os_platform=os_platform)
        if not ok or res is None:
            return None, [], err
        if not res.exists():
            return None, [], f"Файл или папка не найдены: {res}"
        return res, [], ""

    exact_matches: list[Path] = []
    partial_matches: list[Path] = []
    seen: set[Path] = set()

    for root in allowed_roots:
        if not root.exists() or not root.is_dir():
            continue
        root_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            cur = Path(dirpath)
            depth = len(cur.parts) - root_depth
            dirnames[:] = [
                d for d in dirnames
                if d not in SKIP_SEARCH_DIRS and not d.startswith(".") and depth < 2
            ]
            for dname in list(dirnames):
                dpath = (cur / dname).resolve()
                if dpath in seen:
                    continue
                if dname.lower() == low:
                    seen.add(dpath)
                    exact_matches.append(dpath)
                elif prefer_dirs and low in dname.lower():
                    seen.add(dpath)
                    partial_matches.append(dpath)

            for fname in filenames:
                if fname.startswith("."):
                    continue
                fpath = (cur / fname).resolve()
                if fpath in seen:
                    continue
                if extensions_filter is not None and fpath.suffix.lower() not in extensions_filter:
                    continue
                if fname.lower() == low:
                    seen.add(fpath)
                    exact_matches.append(fpath)
                elif low in fname.lower():
                    seen.add(fpath)
                    partial_matches.append(fpath)

    if len(exact_matches) == 1:
        return exact_matches[0], [], ""
    if len(exact_matches) > 1:
        return None, exact_matches[:10], "Найдено несколько точных совпадений — уточни путь."
    if len(partial_matches) == 1:
        return partial_matches[0], [], ""
    if len(partial_matches) > 1:
        return None, partial_matches[:10], "Найдено несколько подходящих вариантов — уточни имя или путь."
    return None, [], f"Не нашла «{cleaned}» в разрешённых пользовательских папках."


def _format_ambiguous_result(action: str, risk: RiskLevel, query: str, matches: list[Path], plat: str) -> DesktopActionResult:
    lines = [f"По запросу «{query}» найдено несколько вариантов — уточни, какой именно нужен:"]
    for idx, p in enumerate(matches[:8], start=1):
        lines.append(f"{idx}. {p}")
    return DesktopActionResult(
        ok=False,
        action=action,
        risk_level=risk,
        summary="\n".join(lines),
        details={"candidates": [str(p) for p in matches]},
        os_platform=plat,
        status="error",
        speak_text="Нашла несколько подходящих файлов — уточни нужный путь в чате.",
    )


def _strip_archive_stem(path: Path) -> str:
    name = path.name
    low = name.lower()
    for suf in SUPPORTED_ARCHIVE_SUFFIXES:
        if low.endswith(suf):
            stem = name[: len(name) - len(suf)]
            return stem or "extracted"
    return path.stem or "extracted"


def _detect_archive_kind(path: Path) -> str:
    low = path.name.lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith((".tar.gz", ".tgz")):
        return "tar.gz"
    if low.endswith(".tar.bz2"):
        return "tar.bz2"
    if low.endswith(".tar.xz"):
        return "tar.xz"
    if low.endswith(".tar"):
        return "tar"
    return ""


def _validate_archive_member_path(member_name: str, dest_dir: Path) -> tuple[bool, Path | None, str]:
    raw = str(member_name or "")
    if not raw or "\x00" in raw:
        return False, None, "Обнаружен пустой или повреждённый путь внутри архива."
    norm_slash = raw.replace("\\", "/")
    if norm_slash.startswith("/") or bool(_WIN_DRIVE_RE.match(norm_slash)):
        return False, None, f"Заблокирован абсолютный путь в архиве: {raw}"
    parts = [p for p in norm_slash.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return False, None, f"Заблокирован выход за пределы каталога ('..') в архиве: {raw}"
    dest_resolved = dest_dir.resolve()
    target = (dest_resolved / Path(*parts)).resolve() if parts else dest_resolved
    try:
        target.relative_to(dest_resolved)
    except ValueError:
        return False, None, f"Путь в архиве выходит за пределы целевой папки: {raw}"
    return True, target, ""


def pack_archive(
    source: str,
    archive_format: str = "zip",
    output_path: str | None = None,
    config_path: str | Path | None = None,
    allowed_dirs: Iterable[str | Path] | None = None,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    cfg = load_desktop_control_config(config_path)
    roots = _get_allowed_roots(cfg, allowed_dirs=allowed_dirs)
    max_bytes = int(cfg.get("archive_max_bytes", 2 * 1024 * 1024 * 1024))
    max_files = int(cfg.get("archive_max_files", 10000))

    resolved_src, candidates, err = resolve_user_target(source, roots, os_platform=plat, prefer_dirs=True)
    if candidates:
        return _format_ambiguous_result("pack_archive", RiskLevel.YELLOW, source, candidates, plat)
    if resolved_src is None:
        return DesktopActionResult(
            ok=False,
            action="pack_archive",
            risk_level=RiskLevel.YELLOW,
            summary=err,
            os_platform=plat,
            status="error",
            speak_text="Не удалось найти файл или папку для упаковки.",
        )

    fmt_low = str(archive_format or "zip").strip().lower().lstrip(".")
    if fmt_low in ("tar.gz", "tgz", "tar"):
        ext = ".tar.gz" if fmt_low in ("tar.gz", "tgz") else ".tar"
        tar_mode = "w:gz" if ext == ".tar.gz" else "w"
    elif fmt_low == "tar.bz2":
        ext = ".tar.bz2"
        tar_mode = "w:bz2"
    elif fmt_low == "tar.xz":
        ext = ".tar.xz"
        tar_mode = "w:xz"
    else:
        ext = ".zip"
        tar_mode = ""

    if output_path:
        ok_out, out_res, out_err = _validate_path_inside_allowed(output_path, roots, os_platform=plat)
        if not ok_out or out_res is None:
            return DesktopActionResult(
                ok=False,
                action="pack_archive",
                risk_level=RiskLevel.YELLOW,
                summary=out_err,
                os_platform=plat,
                status="error",
            )
        if out_res.is_dir():
            desired_dst = out_res / f"{resolved_src.name}{ext}"
        else:
            desired_dst = out_res
    else:
        desired_dst = resolved_src.parent / f"{resolved_src.name}{ext}"

    dst_archive = _resolve_non_colliding_path(desired_dst)
    dst_archive_resolved = dst_archive.resolve()

    files_to_pack: list[tuple[Path, str]] = []
    skipped_sensitive = 0
    total_bytes = 0

    if resolved_src.is_file():
        is_sens, _ = is_sensitive_filename(resolved_src)
        if is_sens:
            return DesktopActionResult(
                ok=False,
                action="pack_archive",
                risk_level=RiskLevel.YELLOW,
                summary=f"Упаковка чувствительного файла '{resolved_src.name}' заблокирована политикой безопасности.",
                os_platform=plat,
                status="error",
            )
        size_b = resolved_src.stat().st_size
        if size_b > max_bytes:
            return DesktopActionResult(
                ok=False,
                action="pack_archive",
                risk_level=RiskLevel.YELLOW,
                summary=f"Файл превышает лимит упаковки ({_format_size(size_b)} > {_format_size(max_bytes)}).",
                os_platform=plat,
                status="error",
            )
        files_to_pack.append((resolved_src, resolved_src.name))
        total_bytes = size_b
    else:
        base_parent = resolved_src.parent
        for dirpath, dirnames, filenames in os.walk(resolved_src, topdown=True, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in SKIP_SEARCH_DIRS]
            cur = Path(dirpath)
            for fname in sorted(filenames):
                fpath = cur / fname
                if fpath.is_symlink() or not fpath.is_file():
                    continue
                if fpath.resolve() == dst_archive_resolved:
                    continue
                is_sens, _ = is_sensitive_filename(fpath)
                if is_sens:
                    skipped_sensitive += 1
                    continue
                try:
                    fsize = fpath.stat().st_size
                except OSError:
                    continue
                if len(files_to_pack) + 1 > max_files:
                    return DesktopActionResult(
                        ok=False,
                        action="pack_archive",
                        risk_level=RiskLevel.YELLOW,
                        summary=f"Превышен лимит числа файлов для упаковки ({max_files}).",
                        os_platform=plat,
                        status="error",
                    )
                if total_bytes + fsize > max_bytes:
                    return DesktopActionResult(
                        ok=False,
                        action="pack_archive",
                        risk_level=RiskLevel.YELLOW,
                        summary=f"Превышен лимит объёма упаковки ({_format_size(max_bytes)}).",
                        os_platform=plat,
                        status="error",
                    )
                total_bytes += fsize
                arcname = fpath.relative_to(base_parent).as_posix()
                files_to_pack.append((fpath, arcname))

    if not files_to_pack:
        return DesktopActionResult(
            ok=False,
            action="pack_archive",
            risk_level=RiskLevel.YELLOW,
            summary="Нет подходящих безопасных файлов для упаковки.",
            details={"skipped_sensitive": skipped_sensitive},
            os_platform=plat,
            status="error",
        )

    try:
        dst_archive.parent.mkdir(parents=True, exist_ok=True)
        if ext == ".zip":
            with zipfile.ZipFile(dst_archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for fpath, arcname in files_to_pack:
                    zf.write(fpath, arcname=arcname)
        else:
            with tarfile.open(dst_archive, tar_mode) as tf:
                for fpath, arcname in files_to_pack:
                    tf.add(fpath, arcname=arcname, recursive=False)
    except Exception as exc:
        try:
            if dst_archive.exists():
                dst_archive.unlink()
        except OSError:
            pass
        return DesktopActionResult(
            ok=False,
            action="pack_archive",
            risk_level=RiskLevel.YELLOW,
            summary=f"Ошибка создания архива: {exc}",
            os_platform=plat,
            status="error",
        )

    out_size = dst_archive.stat().st_size if dst_archive.exists() else 0
    sens_note = f" Пропущено чувствительных файлов: {skipped_sensitive}." if skipped_sensitive else ""
    summary = (
        f"Архив создан: {dst_archive} ({len(files_to_pack)} файл(ов), {_format_size(out_size)}).{sens_note}"
    )
    return DesktopActionResult(
        ok=True,
        action="pack_archive",
        risk_level=RiskLevel.YELLOW,
        summary=summary,
        details={
            "archive_path": str(dst_archive),
            "files_packed": len(files_to_pack),
            "archive_size_bytes": out_size,
            "skipped_sensitive": skipped_sensitive,
        },
        os_platform=plat,
        status="done",
        speak_text=f"Упаковала {len(files_to_pack)} файлов в архив {dst_archive.name}.",
    )


def unpack_archive(
    archive_source: str,
    config_path: str | Path | None = None,
    allowed_dirs: Iterable[str | Path] | None = None,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    cfg = load_desktop_control_config(config_path)
    roots = _get_allowed_roots(cfg, allowed_dirs=allowed_dirs)
    max_bytes = int(cfg.get("archive_max_bytes", 2 * 1024 * 1024 * 1024))
    max_files = int(cfg.get("archive_max_files", 10000))
    max_ratio = float(cfg.get("archive_max_compression_ratio", 100.0))
    ratio_min_uncompressed = 10 * 1024 * 1024

    archive_exts = frozenset({".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz"})
    resolved_arc, candidates, err = resolve_user_target(
        archive_source,
        roots,
        os_platform=plat,
        extensions_filter=archive_exts,
    )
    if candidates:
        return _format_ambiguous_result("unpack_archive", RiskLevel.YELLOW, archive_source, candidates, plat)
    if resolved_arc is None or not resolved_arc.is_file():
        return DesktopActionResult(
            ok=False,
            action="unpack_archive",
            risk_level=RiskLevel.YELLOW,
            summary=err or "Архив не найден.",
            os_platform=plat,
            status="error",
            speak_text="Не нашла указанный архив.",
        )

    kind = _detect_archive_kind(resolved_arc)
    if not kind:
        return DesktopActionResult(
            ok=False,
            action="unpack_archive",
            risk_level=RiskLevel.YELLOW,
            summary=f"Формат архива '{resolved_arc.name}' не поддерживается (поддерживаются zip, tar, tar.gz/tgz, tar.bz2, tar.xz).",
            os_platform=plat,
            status="error",
        )

    dest_dir = _resolve_non_colliding_path(resolved_arc.parent / _strip_archive_stem(resolved_arc))

    def _cleanup_dest():
        try:
            if dest_dir.exists():
                shutil.rmtree(dest_dir, ignore_errors=True)
        except Exception:
            pass

    extracted_files = 0
    written_bytes = 0

    try:
        dest_dir.mkdir(parents=True, exist_ok=False)
        if kind == "zip":
            with zipfile.ZipFile(resolved_arc, "r") as zf:
                infos = zf.infolist()
                if len(infos) > max_files:
                    _cleanup_dest()
                    return DesktopActionResult(
                        ok=False,
                        action="unpack_archive",
                        risk_level=RiskLevel.YELLOW,
                        summary=f"Архив отклонён (защита от Zip Bomb): слишком много записей ({len(infos)} > {max_files}).",
                        os_platform=plat,
                        status="error",
                    )

                declared_total = 0
                for info in infos:
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == 0o120000:
                        _cleanup_dest()
                        return DesktopActionResult(
                            ok=False,
                            action="unpack_archive",
                            risk_level=RiskLevel.YELLOW,
                            summary=f"Распаковка заблокирована: архив содержит симлинк '{info.filename}'.",
                            os_platform=plat,
                            status="error",
                        )
                    ok_m, _, err_m = _validate_archive_member_path(info.filename, dest_dir)
                    if not ok_m:
                        _cleanup_dest()
                        return DesktopActionResult(
                            ok=False,
                            action="unpack_archive",
                            risk_level=RiskLevel.YELLOW,
                            summary=err_m,
                            os_platform=plat,
                            status="error",
                        )
                    declared_total += max(0, int(info.file_size))
                    if declared_total > max_bytes:
                        _cleanup_dest()
                        return DesktopActionResult(
                            ok=False,
                            action="unpack_archive",
                            risk_level=RiskLevel.YELLOW,
                            summary=f"Архив отклонён (защита от Zip Bomb): распакованный объём превышает {_format_size(max_bytes)}.",
                            os_platform=plat,
                            status="error",
                        )
                    if info.file_size >= ratio_min_uncompressed:
                        comp = max(1, int(info.compress_size))
                        if (float(info.file_size) / float(comp)) > max_ratio:
                            _cleanup_dest()
                            return DesktopActionResult(
                                ok=False,
                                action="unpack_archive",
                                risk_level=RiskLevel.YELLOW,
                                summary=f"Архив отклонён (защита от Zip Bomb): аномальный коэффициент сжатия у '{info.filename}'.",
                                os_platform=plat,
                                status="error",
                            )

                for info in infos:
                    _, target_path, _ = _validate_archive_member_path(info.filename, dest_dir)
                    if target_path is None:
                        continue
                    if info.is_dir():
                        target_path.mkdir(parents=True, exist_ok=True)
                        continue
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    final_target = _resolve_non_colliding_path(target_path)
                    with zf.open(info, "r") as src_fh, open(final_target, "wb") as dst_fh:
                        while True:
                            chunk = src_fh.read(256 * 1024)
                            if not chunk:
                                break
                            written_bytes += len(chunk)
                            if written_bytes > max_bytes:
                                dst_fh.close()
                                _cleanup_dest()
                                return DesktopActionResult(
                                    ok=False,
                                    action="unpack_archive",
                                    risk_level=RiskLevel.YELLOW,
                                    summary=f"Архив отклонён при распаковке: превышен лимит объёма {_format_size(max_bytes)}.",
                                    os_platform=plat,
                                    status="error",
                                )
                            dst_fh.write(chunk)
                    extracted_files += 1
        else:
            with tarfile.open(resolved_arc, "r:*") as tf:
                members = tf.getmembers()
                if len(members) > max_files:
                    _cleanup_dest()
                    return DesktopActionResult(
                        ok=False,
                        action="unpack_archive",
                        risk_level=RiskLevel.YELLOW,
                        summary=f"Архив отклонён: слишком много записей ({len(members)} > {max_files}).",
                        os_platform=plat,
                        status="error",
                    )

                declared_total = 0
                for member in members:
                    if member.issym() or member.islnk() or member.ischr() or member.isblk() or member.isfifo() or member.isdev():
                        _cleanup_dest()
                        return DesktopActionResult(
                            ok=False,
                            action="unpack_archive",
                            risk_level=RiskLevel.YELLOW,
                            summary=f"Распаковка заблокирована (Tar Slip): небезопасный тип записи '{member.name}'.",
                            os_platform=plat,
                            status="error",
                        )
                    ok_m, _, err_m = _validate_archive_member_path(member.name, dest_dir)
                    if not ok_m:
                        _cleanup_dest()
                        return DesktopActionResult(
                            ok=False,
                            action="unpack_archive",
                            risk_level=RiskLevel.YELLOW,
                            summary=err_m,
                            os_platform=plat,
                            status="error",
                        )
                    declared_total += max(0, int(member.size))
                    if declared_total > max_bytes:
                        _cleanup_dest()
                        return DesktopActionResult(
                            ok=False,
                            action="unpack_archive",
                            risk_level=RiskLevel.YELLOW,
                            summary=f"Архив отклонён: распакованный объём превышает {_format_size(max_bytes)}.",
                            os_platform=plat,
                            status="error",
                        )

                for member in members:
                    _, target_path, _ = _validate_archive_member_path(member.name, dest_dir)
                    if target_path is None:
                        continue
                    if member.isdir():
                        target_path.mkdir(parents=True, exist_ok=True)
                        continue
                    if not member.isfile():
                        continue
                    src_fh = tf.extractfile(member)
                    if src_fh is None:
                        continue
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    final_target = _resolve_non_colliding_path(target_path)
                    with src_fh, open(final_target, "wb") as dst_fh:
                        while True:
                            chunk = src_fh.read(256 * 1024)
                            if not chunk:
                                break
                            written_bytes += len(chunk)
                            if written_bytes > max_bytes:
                                dst_fh.close()
                                _cleanup_dest()
                                return DesktopActionResult(
                                    ok=False,
                                    action="unpack_archive",
                                    risk_level=RiskLevel.YELLOW,
                                    summary=f"Архив отклонён при распаковке: превышен лимит объёма {_format_size(max_bytes)}.",
                                    os_platform=plat,
                                    status="error",
                                )
                            dst_fh.write(chunk)
                    extracted_files += 1
    except (zipfile.BadZipFile, tarfile.TarError) as exc:
        _cleanup_dest()
        return DesktopActionResult(
            ok=False,
            action="unpack_archive",
            risk_level=RiskLevel.YELLOW,
            summary=f"Архив повреждён или не распознан: {exc}",
            os_platform=plat,
            status="error",
        )
    except Exception as exc:
        _cleanup_dest()
        return DesktopActionResult(
            ok=False,
            action="unpack_archive",
            risk_level=RiskLevel.YELLOW,
            summary=f"Ошибка распаковки архива: {exc}",
            os_platform=plat,
            status="error",
        )

    return DesktopActionResult(
        ok=True,
        action="unpack_archive",
        risk_level=RiskLevel.YELLOW,
        summary=(
            f"Распаковала «{resolved_arc.name}» в папку {dest_dir} "
            f"({extracted_files} файл(ов), {_format_size(written_bytes)}). Исходный архив сохранён."
        ),
        details={
            "archive_path": str(resolved_arc),
            "dest_dir": str(dest_dir),
            "extracted_files": extracted_files,
            "extracted_bytes": written_bytes,
        },
        os_platform=plat,
        status="done",
        speak_text=f"Распаковала архив в папку {dest_dir.name}.",
    )


def _hash_file_prefix(path: Path, prefix_bytes: int = 65536) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            h.update(fh.read(prefix_bytes))
        return h.hexdigest()
    except OSError:
        return None


def _hash_file_full(path: Path, chunk_size: int = 1024 * 1024) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def find_duplicate_files(
    target: str = "",
    config_path: str | Path | None = None,
    scan_dirs: Iterable[str | Path] | None = None,
    allowed_dirs: Iterable[str | Path] | None = None,
    max_depth: int = 4,
    max_scanned: int = 30000,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    cfg = load_desktop_control_config(config_path)
    roots_allowed = _get_allowed_roots(cfg, allowed_dirs=allowed_dirs)

    target_dirs: list[Path] = []
    if scan_dirs is not None:
        for item in scan_dirs:
            p = Path(os.path.expanduser(str(item))).resolve()
            if p.exists() and p.is_dir():
                target_dirs.append(p)
    elif str(target or "").strip():
        resolved_t, cands, err = resolve_user_target(target, roots_allowed, os_platform=plat, prefer_dirs=True)
        if cands:
            return _format_ambiguous_result("find_duplicates", RiskLevel.GREEN, target, cands, plat)
        if resolved_t is None or not resolved_t.is_dir():
            return DesktopActionResult(
                ok=False,
                action="find_duplicates",
                risk_level=RiskLevel.GREEN,
                summary=err or "Указанная папка для поиска дубликатов не найдена.",
                os_platform=plat,
                status="error",
            )
        target_dirs.append(resolved_t)
    else:
        default_scan = cfg.get("duplicate_scan_dirs") or ["~/Downloads", "~/Desktop"]
        for item in default_scan:
            p = Path(os.path.expanduser(str(item))).resolve()
            if p.exists() and p.is_dir():
                target_dirs.append(p)

    if not target_dirs:
        return DesktopActionResult(
            ok=False,
            action="find_duplicates",
            risk_level=RiskLevel.GREEN,
            summary="Папки для поиска дубликатов не найдены.",
            os_platform=plat,
            status="unavailable",
        )

    size_buckets: dict[int, list[Path]] = defaultdict(list)
    seen_realpaths: set[Path] = set()
    scanned = 0

    for root in target_dirs:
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
                fpath = cur / fname
                if fpath.is_symlink():
                    continue
                if fpath.suffix.lower() in INCOMPLETE_DOWNLOAD_EXTS:
                    continue
                scanned += 1
                if scanned > max_scanned:
                    break
                resolved = fpath.resolve()
                if resolved in seen_realpaths:
                    continue
                seen_realpaths.add(resolved)
                try:
                    st = resolved.stat()
                except OSError:
                    continue
                if st.st_size <= 0:
                    continue
                size_buckets[int(st.st_size)].append(resolved)
            if scanned > max_scanned:
                break

    prefix_buckets: dict[tuple[int, str], list[Path]] = defaultdict(list)
    for fsize, paths in size_buckets.items():
        if len(paths) < 2:
            continue
        for p in paths:
            phash = _hash_file_prefix(p, 65536)
            if phash is not None:
                prefix_buckets[(fsize, phash)].append(p)

    full_buckets: dict[tuple[int, str], list[Path]] = defaultdict(list)
    for (fsize, _phash), paths in prefix_buckets.items():
        if len(paths) < 2:
            continue
        for p in paths:
            fhash = _hash_file_full(p, 1024 * 1024)
            if fhash is not None:
                full_buckets[(fsize, fhash)].append(p)

    groups: list[dict[str, Any]] = []
    total_extra_copies = 0
    total_reclaimable = 0

    for (fsize, digest), paths in full_buckets.items():
        if len(paths) < 2:
            continue
        sorted_paths = sorted(paths, key=lambda x: str(x))
        extra = len(sorted_paths) - 1
        reclaimable = extra * fsize
        total_extra_copies += extra
        total_reclaimable += reclaimable
        groups.append(
            {
                "sha256": digest,
                "size_bytes": fsize,
                "size_human": _format_size(fsize),
                "count": len(sorted_paths),
                "reclaimable_bytes": reclaimable,
                "reclaimable_human": _format_size(reclaimable),
                "paths": [str(p) for p in sorted_paths],
            }
        )

    groups.sort(key=lambda g: g["reclaimable_bytes"], reverse=True)
    scope_str = ", ".join(p.name for p in target_dirs)

    if not groups:
        return DesktopActionResult(
            ok=True,
            action="find_duplicates",
            risk_level=RiskLevel.GREEN,
            summary=f"Точных дубликатов (SHA-256) в «{scope_str}» не найдено (проверено файлов: {scanned}).",
            details={"groups": [], "extra_copies": 0, "reclaimable_bytes": 0, "scanned": scanned},
            os_platform=plat,
            status="done",
            speak_text="Точных дубликатов не нашла.",
        )

    lines = [
        f"Найдены точные дубликаты (SHA-256) в «{scope_str}» (только просмотр, ничего не удалено):",
        f"Групп: {len(groups)} | Лишних копий: {total_extra_copies} | Можно освободить: {_format_size(total_reclaimable)}",
    ]
    for idx, g in enumerate(groups[:8], start=1):
        sample_paths = " | ".join(g["paths"][:3])
        if len(g["paths"]) > 3:
            sample_paths += f" (+ ещё {len(g['paths']) - 3})"
        lines.append(f"{idx}. {g['count']}x по {g['size_human']} (экономия {g['reclaimable_human']}): {sample_paths}")

    return DesktopActionResult(
        ok=True,
        action="find_duplicates",
        risk_level=RiskLevel.GREEN,
        summary="\n".join(lines),
        details={
            "groups": groups,
            "groups_count": len(groups),
            "extra_copies": total_extra_copies,
            "reclaimable_bytes": total_reclaimable,
            "scanned": scanned,
        },
        os_platform=plat,
        status="done",
        speak_text=f"Нашла {len(groups)} групп дубликатов, можно освободить {_format_size(total_reclaimable)}. Список в чате.",
    )


def _load_pillow(pil_image_mod: Any = None, pil_ops_mod: Any = None) -> tuple[Any, Any]:
    if pil_image_mod is not None and pil_ops_mod is not None:
        return pil_image_mod, pil_ops_mod
    try:
        from PIL import Image, ImageOps
        return Image, ImageOps
    except Exception:
        return None, None


def _flatten_to_rgb(img: Any, image_mod: Any) -> Any:
    if img.mode == "RGB":
        return img
    has_alpha = img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in getattr(img, "info", {}))
    if has_alpha:
        rgba = img.convert("RGBA")
        bg = image_mod.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return img.convert("RGB")


def convert_images(
    source: str,
    target_format: str,
    config_path: str | Path | None = None,
    allowed_dirs: Iterable[str | Path] | None = None,
    os_platform: str | None = None,
    pil_image_mod: Any = None,
    pil_ops_mod: Any = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    image_mod, ops_mod = _load_pillow(pil_image_mod, pil_ops_mod)
    if image_mod is None or ops_mod is None:
        return DesktopActionResult(
            ok=False,
            action="convert_images",
            risk_level=RiskLevel.YELLOW,
            summary="Библиотека Pillow не установлена — конвертация картинок недоступна.",
            os_platform=plat,
            status="unavailable",
            speak_text="Библиотека Pillow не установлена.",
        )

    fmt_clean = str(target_format or "").strip().lower().lstrip(".")
    fmt_map = {
        "jpg": ("JPEG", ".jpg"),
        "jpeg": ("JPEG", ".jpg"),
        "png": ("PNG", ".png"),
        "webp": ("WEBP", ".webp"),
    }
    if fmt_clean not in fmt_map:
        return DesktopActionResult(
            ok=False,
            action="convert_images",
            risk_level=RiskLevel.YELLOW,
            summary=f"Формат '{target_format}' не поддерживается (доступны webp, png, jpg).",
            os_platform=plat,
            status="error",
        )
    pil_fmt, out_ext = fmt_map[fmt_clean]

    cfg = load_desktop_control_config(config_path)
    roots = _get_allowed_roots(cfg, allowed_dirs=allowed_dirs)
    max_images = int(cfg.get("pdf_max_images", 200))

    resolved_src, candidates, err = resolve_user_target(
        source,
        roots,
        os_platform=plat,
        prefer_dirs=True,
        extensions_filter=SUPPORTED_IMAGE_EXTS,
    )
    if candidates:
        return _format_ambiguous_result("convert_images", RiskLevel.YELLOW, source, candidates, plat)
    if resolved_src is None:
        return DesktopActionResult(
            ok=False,
            action="convert_images",
            risk_level=RiskLevel.YELLOW,
            summary=err,
            os_platform=plat,
            status="error",
            speak_text="Не нашла картинку или папку для конвертации.",
        )

    src_files: list[Path] = []
    if resolved_src.is_file():
        if resolved_src.suffix.lower() not in SUPPORTED_IMAGE_EXTS:
            return DesktopActionResult(
                ok=False,
                action="convert_images",
                risk_level=RiskLevel.YELLOW,
                summary=f"Файл '{resolved_src.name}' не является поддерживаемым изображением (webp/png/jpg).",
                os_platform=plat,
                status="error",
            )
        src_files = [resolved_src]
    else:
        for entry in sorted(resolved_src.iterdir(), key=_natural_sort_key):
            if entry.is_file() and not entry.name.startswith(".") and entry.suffix.lower() in SUPPORTED_IMAGE_EXTS:
                src_files.append(entry)
        if len(src_files) > max_images:
            return DesktopActionResult(
                ok=False,
                action="convert_images",
                risk_level=RiskLevel.YELLOW,
                summary=f"В папке слишком много картинок ({len(src_files)} > лимита {max_images}).",
                os_platform=plat,
                status="error",
            )

    if not src_files:
        return DesktopActionResult(
            ok=False,
            action="convert_images",
            risk_level=RiskLevel.YELLOW,
            summary=f"В папке {resolved_src} нет изображений webp/png/jpg для конвертации.",
            os_platform=plat,
            status="error",
        )

    converted: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []

    for src_img in src_files:
        dst_img = _resolve_non_colliding_path(src_img.with_suffix(out_ext))
        try:
            with image_mod.open(src_img) as raw_im:
                n_frames = int(getattr(raw_im, "n_frames", 1) or 1)
                if n_frames > 1:
                    warnings.append(f"Анимированный файл {src_img.name} ({n_frames} кадров): взят только первый кадр.")
                    raw_im.seek(0)
                im = ops_mod.exif_transpose(raw_im)
                if pil_fmt == "JPEG":
                    out_im = _flatten_to_rgb(im, image_mod)
                    out_im.save(dst_img, "JPEG", quality=92)
                elif pil_fmt == "WEBP":
                    out_im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "PA") else _flatten_to_rgb(im, image_mod)
                    out_im.save(dst_img, "WEBP", quality=90)
                else:
                    out_im = im if im.mode in ("RGB", "RGBA", "L", "LA") else im.convert("RGBA")
                    out_im.save(dst_img, "PNG")
                converted.append(str(dst_img))
        except Exception as exc:
            errors.append(f"{src_img.name}: {exc}")

    if not converted:
        return DesktopActionResult(
            ok=False,
            action="convert_images",
            risk_level=RiskLevel.YELLOW,
            summary="Не удалось сконвертировать изображения: " + "; ".join(errors[:5]),
            details={"errors": errors},
            os_platform=plat,
            status="error",
        )

    lines = [f"Сконвертировано в {out_ext.lstrip('.').upper()}: {len(converted)} файл(ов). Исходники сохранены."]
    if len(converted) == 1:
        lines.append(f"Результат: {converted[0]}")
    else:
        for p in converted[:5]:
            lines.append(f"• {Path(p).name}")
        if len(converted) > 5:
            lines.append(f"...и ещё {len(converted) - 5}")
    for w in warnings[:3]:
        lines.append(f"Внимание: {w}")

    return DesktopActionResult(
        ok=True,
        action="convert_images",
        risk_level=RiskLevel.YELLOW,
        summary="\n".join(lines),
        details={"converted": converted, "warnings": warnings, "errors": errors, "format": fmt_clean},
        os_platform=plat,
        status="done",
        speak_text=f"Сконвертировала {len(converted)} изображений в {fmt_clean}.",
    )


def merge_images_to_pdf(
    sources: str | list[str],
    output_path: str | None = None,
    config_path: str | Path | None = None,
    allowed_dirs: Iterable[str | Path] | None = None,
    os_platform: str | None = None,
    pil_image_mod: Any = None,
    pil_ops_mod: Any = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    image_mod, ops_mod = _load_pillow(pil_image_mod, pil_ops_mod)
    if image_mod is None or ops_mod is None:
        return DesktopActionResult(
            ok=False,
            action="merge_images_pdf",
            risk_level=RiskLevel.YELLOW,
            summary="Библиотека Pillow не установлена — склейка картинок в PDF недоступна.",
            os_platform=plat,
            status="unavailable",
            speak_text="Библиотека Pillow не установлена.",
        )

    cfg = load_desktop_control_config(config_path)
    roots = _get_allowed_roots(cfg, allowed_dirs=allowed_dirs)
    max_images = int(cfg.get("pdf_max_images", 200))

    img_paths: list[Path] = []
    default_pdf_path: Path | None = None

    if isinstance(sources, str):
        resolved_src, candidates, err = resolve_user_target(
            sources,
            roots,
            os_platform=plat,
            prefer_dirs=True,
            extensions_filter=SUPPORTED_IMAGE_EXTS,
        )
        if candidates:
            return _format_ambiguous_result("merge_images_pdf", RiskLevel.YELLOW, sources, candidates, plat)
        if resolved_src is None:
            return DesktopActionResult(
                ok=False,
                action="merge_images_pdf",
                risk_level=RiskLevel.YELLOW,
                summary=err,
                os_platform=plat,
                status="error",
                speak_text="Не нашла папку с картинками для PDF.",
            )
        if resolved_src.is_dir():
            img_paths = sorted(
                [
                    p for p in resolved_src.iterdir()
                    if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in SUPPORTED_IMAGE_EXTS
                ],
                key=_natural_sort_key,
            )
            default_pdf_path = resolved_src / f"{resolved_src.name}.pdf"
        elif resolved_src.is_file() and resolved_src.suffix.lower() in SUPPORTED_IMAGE_EXTS:
            img_paths = [resolved_src]
            default_pdf_path = resolved_src.with_suffix(".pdf")
    else:
        for item in sources:
            resolved_i, cands, err = resolve_user_target(
                str(item),
                roots,
                os_platform=plat,
                extensions_filter=SUPPORTED_IMAGE_EXTS,
            )
            if cands:
                return _format_ambiguous_result("merge_images_pdf", RiskLevel.YELLOW, str(item), cands, plat)
            if resolved_i is None or not resolved_i.is_file():
                return DesktopActionResult(
                    ok=False,
                    action="merge_images_pdf",
                    risk_level=RiskLevel.YELLOW,
                    summary=err or f"Картинка не найдена: {item}",
                    os_platform=plat,
                    status="error",
                )
            if resolved_i.suffix.lower() not in SUPPORTED_IMAGE_EXTS:
                return DesktopActionResult(
                    ok=False,
                    action="merge_images_pdf",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Файл '{resolved_i.name}' не является webp/png/jpg.",
                    os_platform=plat,
                    status="error",
                )
            img_paths.append(resolved_i)
        img_paths.sort(key=_natural_sort_key)
        if img_paths:
            default_pdf_path = img_paths[0].parent / "merged_images.pdf"

    if not img_paths:
        return DesktopActionResult(
            ok=False,
            action="merge_images_pdf",
            risk_level=RiskLevel.YELLOW,
            summary="Не найдено поддерживаемых картинок (webp/png/jpg) для склейки в PDF.",
            os_platform=plat,
            status="error",
        )

    if len(img_paths) > max_images:
        return DesktopActionResult(
            ok=False,
            action="merge_images_pdf",
            risk_level=RiskLevel.YELLOW,
            summary=f"Превышен лимит страниц PDF ({len(img_paths)} > {max_images}).",
            os_platform=plat,
            status="error",
        )

    if output_path:
        ok_out, out_res, out_err = _validate_path_inside_allowed(output_path, roots, os_platform=plat)
        if not ok_out or out_res is None:
            return DesktopActionResult(
                ok=False,
                action="merge_images_pdf",
                risk_level=RiskLevel.YELLOW,
                summary=out_err,
                os_platform=plat,
                status="error",
            )
        desired_pdf = (out_res / "merged_images.pdf") if out_res.is_dir() else out_res
    else:
        desired_pdf = default_pdf_path or (img_paths[0].parent / "merged_images.pdf")

    dst_pdf = _resolve_non_colliding_path(desired_pdf)
    pages: list[Any] = []
    warnings: list[str] = []

    try:
        for p in img_paths:
            with image_mod.open(p) as raw_im:
                n_frames = int(getattr(raw_im, "n_frames", 1) or 1)
                if n_frames > 1:
                    warnings.append(f"Анимированный файл {p.name} ({n_frames} кадров): взят только первый кадр.")
                    raw_im.seek(0)
                im = ops_mod.exif_transpose(raw_im)
                rgb = _flatten_to_rgb(im, image_mod)
                pages.append(rgb.copy())
        dst_pdf.parent.mkdir(parents=True, exist_ok=True)
        first, rest = pages[0], pages[1:]
        first.save(dst_pdf, "PDF", resolution=150.0, save_all=True, append_images=rest)
    except Exception as exc:
        try:
            if dst_pdf.exists():
                dst_pdf.unlink()
        except OSError:
            pass
        return DesktopActionResult(
            ok=False,
            action="merge_images_pdf",
            risk_level=RiskLevel.YELLOW,
            summary=f"Ошибка создания PDF: {exc}",
            os_platform=plat,
            status="error",
        )
    finally:
        for pg in pages:
            try:
                pg.close()
            except Exception:
                pass

    warn_note = (" Внимание: " + " ".join(warnings[:2])) if warnings else ""
    return DesktopActionResult(
        ok=True,
        action="merge_images_pdf",
        risk_level=RiskLevel.YELLOW,
        summary=f"Склеила {len(img_paths)} картинок в PDF: {dst_pdf}. Исходники сохранены.{warn_note}",
        details={
            "pdf_path": str(dst_pdf),
            "page_count": len(img_paths),
            "source_order": [p.name for p in img_paths],
            "warnings": warnings,
        },
        os_platform=plat,
        status="done",
        speak_text=f"Склеила {len(img_paths)} картинок в файл {dst_pdf.name}.",
    )
