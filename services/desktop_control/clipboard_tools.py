import json
import os
import shutil
import subprocess
import threading
from typing import Any, Callable, Mapping

from core.logger import get_logger
from core.utils.platform_utils import subprocess_no_window_kwargs
from services.agent_adapters.platform_helpers import (
    copy_text_to_clipboard,
    detect_linux_session_type,
    detect_os_platform,
)
from services.desktop_control.models import (
    DesktopActionResult,
    RiskLevel,
    load_desktop_control_config,
)
from services.desktop_control.safety import looks_like_secret

logger = get_logger("desktop_control.clipboard_tools")


def _try_read_qt_clipboard() -> tuple[bool, str]:
    try:
        from PyQt6.QtCore import QThread
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None or QThread.currentThread() != app.thread():
            return False, ""
        cb = app.clipboard()
        if cb is None:
            return False, ""
        return True, str(cb.text() or "")
    except Exception:
        return False, ""


def read_text_from_clipboard(
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    qt_read_fn: Callable[[], tuple[bool, str]] | None = None,
) -> tuple[bool, str, str]:
    reader = qt_read_fn if qt_read_fn is not None else _try_read_qt_clipboard
    try:
        ok_qt, text_qt = reader()
        if ok_qt:
            return True, text_qt, "qt_clipboard"
    except Exception:
        pass

    plat = detect_os_platform(os_platform)
    if plat == "win32":
        ps_bin = which_fn("powershell.exe") or which_fn("powershell") or which_fn("pwsh")
        if not ps_bin:
            return False, "", "PowerShell не найден для чтения буфера обмена."
        try:
            proc = run_fn(
                [ps_bin, "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard -Raw"],
                capture_output=True,
                text=True,
                timeout=5.0,
                shell=False,
                **subprocess_no_window_kwargs(),
            )
            if getattr(proc, "returncode", 1) == 0:
                return True, str(getattr(proc, "stdout", "") or ""), "powershell_get_clipboard"
        except Exception as exc:
            return False, "", f"Ошибка чтения буфера через PowerShell: {exc}"
        return False, "", "Не удалось прочитать буфер обмена через PowerShell."

    session = detect_linux_session_type(env=env if env is not None else os.environ)
    candidates: list[tuple[str, list[str]]] = []
    if session == "wayland":
        candidates.append(("wl-paste", ["wl-paste", "--no-newline"]))
    candidates.extend([
        ("xclip", ["xclip", "-selection", "clipboard", "-o"]),
        ("xsel", ["xsel", "--clipboard", "--output"]),
    ])
    if session != "wayland":
        candidates.append(("wl-paste", ["wl-paste", "--no-newline"]))

    for bin_name, cmd in candidates:
        resolved = which_fn(bin_name)
        if not resolved:
            continue
        try:
            proc = run_fn([resolved, *cmd[1:]], capture_output=True, text=True, timeout=4.0, shell=False)
            if getattr(proc, "returncode", 1) == 0:
                return True, str(getattr(proc, "stdout", "") or ""), bin_name
        except Exception:
            continue

    return False, "", "Не найдена утилита чтения буфера обмена (xclip / xsel / wl-paste)."


class InMemoryClipboardHistory:
    def __init__(self, max_items: int = 15, max_chars: int = 50000):
        self._lock = threading.Lock()
        self._items: list[str] = []
        self._max_items = max(1, int(max_items))
        self._max_chars = max(256, int(max_chars))
        self._qt_clipboard: Any = None
        self._connected = False
        self._suppress_next: str | None = None

    def configure(self, max_items: int | None = None, max_chars: int | None = None) -> None:
        with self._lock:
            if max_items is not None:
                self._max_items = max(1, int(max_items))
                self._items = self._items[: self._max_items]
            if max_chars is not None:
                self._max_chars = max(256, int(max_chars))

    def record(self, text: str) -> tuple[bool, str]:
        raw = str(text or "")
        if not raw.strip():
            return False, "empty"
        if len(raw) > self._max_chars:
            return False, "too_long"
        is_secret, reason = looks_like_secret(raw)
        if is_secret:
            return False, f"secret:{reason}"

        with self._lock:
            if self._suppress_next is not None and raw == self._suppress_next:
                self._suppress_next = None
                return False, "self_write"
            if self._items and self._items[0] == raw:
                return False, "duplicate"
            self._items.insert(0, raw)
            if len(self._items) > self._max_items:
                self._items = self._items[: self._max_items]
        return True, "recorded"

    def items(self) -> list[str]:
        with self._lock:
            return list(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._suppress_next = None

    def _on_qt_data_changed(self) -> None:
        if self._qt_clipboard is None:
            return
        try:
            text = str(self._qt_clipboard.text() or "")
        except Exception:
            return
        self.record(text)

    def attach_qt_clipboard(self, app: Any = None) -> bool:
        try:
            from PyQt6.QtCore import QThread
            from PyQt6.QtWidgets import QApplication

            target_app = app if app is not None else QApplication.instance()
            if target_app is None or QThread.currentThread() != target_app.thread():
                return False
            cb = target_app.clipboard()
            if cb is None:
                return False
            if self._connected and self._qt_clipboard is cb:
                return True
            self.detach_qt_clipboard()
            cb.dataChanged.connect(self._on_qt_data_changed)
            self._qt_clipboard = cb
            self._connected = True
            return True
        except Exception as exc:
            logger.debug("Qt clipboard attach skipped: %s", exc)
            return False

    def detach_qt_clipboard(self) -> None:
        if self._connected and self._qt_clipboard is not None:
            try:
                self._qt_clipboard.dataChanged.disconnect(self._on_qt_data_changed)
            except Exception:
                pass
        self._qt_clipboard = None
        self._connected = False

    def write_text(
        self,
        text: str,
        os_platform: str | None = None,
        env: Mapping[str, str] | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        run_fn: Callable[..., Any] = subprocess.run,
        qt_clipboard_fn: Callable[[str], bool] | None = None,
    ) -> tuple[bool, str]:
        with self._lock:
            self._suppress_next = str(text)
        ok, detail = copy_text_to_clipboard(
            text,
            os_platform=os_platform,
            env=env,
            which_fn=which_fn,
            run_fn=run_fn,
            qt_clipboard_fn=qt_clipboard_fn,
        )
        if not ok:
            with self._lock:
                self._suppress_next = None
        return ok, detail

    def list_history_result(self, os_platform: str | None = None) -> DesktopActionResult:
        plat = detect_os_platform(os_platform)
        entries = self.items()
        if not entries:
            return DesktopActionResult(
                ok=True,
                action="clipboard_history",
                risk_level=RiskLevel.GREEN,
                summary="История буфера обмена (в оперативной памяти) пока пуста.",
                details={"items": []},
                os_platform=plat,
                status="done",
                speak_text="История буфера обмена пока пуста.",
            )
        lines = [f"История буфера обмена (последние {len(entries)}, только в RAM):"]
        previews: list[str] = []
        for idx, item in enumerate(entries, start=1):
            flat = " ".join(item.splitlines()).strip()
            short = flat if len(flat) <= 80 else flat[:77] + "..."
            previews.append(short)
            lines.append(f"{idx}. {short}")
        return DesktopActionResult(
            ok=True,
            action="clipboard_history",
            risk_level=RiskLevel.GREEN,
            summary="\n".join(lines),
            details={"items": previews, "count": len(entries)},
            os_platform=plat,
            status="done",
            speak_text=f"В памяти сохранено записей буфера: {len(entries)}. Список в чате.",
        )

    def restore_item_result(
        self,
        index_1based: int,
        os_platform: str | None = None,
        env: Mapping[str, str] | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        run_fn: Callable[..., Any] = subprocess.run,
        qt_clipboard_fn: Callable[[str], bool] | None = None,
    ) -> DesktopActionResult:
        plat = detect_os_platform(os_platform)
        entries = self.items()
        idx = int(index_1based)
        if idx < 1 or idx > len(entries):
            return DesktopActionResult(
                ok=False,
                action="clipboard_restore",
                risk_level=RiskLevel.YELLOW,
                summary=f"В истории буфера нет записи №{idx} (сейчас сохранено {len(entries)}).",
                os_platform=plat,
                status="error",
                speak_text="Такой записи нет в истории буфера.",
            )
        chosen = entries[idx - 1]
        ok, detail = self.write_text(
            chosen,
            os_platform=plat,
            env=env,
            which_fn=which_fn,
            run_fn=run_fn,
            qt_clipboard_fn=qt_clipboard_fn,
        )
        if not ok:
            return DesktopActionResult(
                ok=False,
                action="clipboard_restore",
                risk_level=RiskLevel.YELLOW,
                summary=f"Не удалось вернуть запись в буфер обмена: {detail}",
                os_platform=plat,
                status="unavailable",
            )
        flat = " ".join(chosen.splitlines()).strip()
        preview = flat if len(flat) <= 80 else flat[:77] + "..."
        return DesktopActionResult(
            ok=True,
            action="clipboard_restore",
            risk_level=RiskLevel.YELLOW,
            summary=f"Вернула запись №{idx} в буфер обмена: «{preview}».",
            details={"index": idx, "preview": preview, "backend": detail},
            os_platform=plat,
            status="done",
            speak_text=f"Вернула запись номер {idx} в буфер обмена.",
        )

    def format_json_result(
        self,
        current_text: str | None = None,
        os_platform: str | None = None,
        env: Mapping[str, str] | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        run_fn: Callable[..., Any] = subprocess.run,
        qt_read_fn: Callable[[], tuple[bool, str]] | None = None,
        qt_clipboard_fn: Callable[[str], bool] | None = None,
    ) -> DesktopActionResult:
        plat = detect_os_platform(os_platform)
        if current_text is None:
            ok_read, text_val, err_or_backend = read_text_from_clipboard(
                os_platform=plat,
                env=env,
                which_fn=which_fn,
                run_fn=run_fn,
                qt_read_fn=qt_read_fn,
            )
            if not ok_read:
                return DesktopActionResult(
                    ok=False,
                    action="clipboard_format_json",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Не удалось прочитать буфер обмена: {err_or_backend}",
                    os_platform=plat,
                    status="unavailable",
                )
            raw_text = text_val
        else:
            raw_text = str(current_text)

        if not raw_text.strip():
            return DesktopActionResult(
                ok=False,
                action="clipboard_format_json",
                risk_level=RiskLevel.YELLOW,
                summary="Буфер обмена пуст — нечего форматировать.",
                os_platform=plat,
                status="error",
            )

        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            return DesktopActionResult(
                ok=False,
                action="clipboard_format_json",
                risk_level=RiskLevel.YELLOW,
                summary=f"В буфере обмена невалидный JSON (строка {exc.lineno}, столбец {exc.colno}: {exc.msg}).",
                details={"line": exc.lineno, "col": exc.colno, "msg": exc.msg},
                os_platform=plat,
                status="error",
                speak_text="В буфере обмена невалидный JSON.",
            )

        formatted = json.dumps(parsed, ensure_ascii=False, indent=2)
        ok_write, detail = self.write_text(
            formatted,
            os_platform=plat,
            env=env,
            which_fn=which_fn,
            run_fn=run_fn,
            qt_clipboard_fn=qt_clipboard_fn,
        )
        if not ok_write:
            return DesktopActionResult(
                ok=False,
                action="clipboard_format_json",
                risk_level=RiskLevel.YELLOW,
                summary=f"JSON отформатирован, но не удалось записать в буфер: {detail}",
                os_platform=plat,
                status="unavailable",
            )
        return DesktopActionResult(
            ok=True,
            action="clipboard_format_json",
            risk_level=RiskLevel.YELLOW,
            summary=f"Отформатировала JSON ({len(formatted.splitlines())} строк) и положила обратно в буфер обмена.",
            details={"lines": len(formatted.splitlines()), "formatted": formatted},
            os_platform=plat,
            status="done",
            speak_text="Отформатировала JSON и обновила буфер обмена.",
        )


def _create_default_clipboard_history() -> InMemoryClipboardHistory:
    cfg = load_desktop_control_config()
    return InMemoryClipboardHistory(
        max_items=int(cfg.get("clipboard_history_limit", 15)),
        max_chars=int(cfg.get("clipboard_max_chars", 50000)),
    )


desktop_clipboard = _create_default_clipboard_history()
