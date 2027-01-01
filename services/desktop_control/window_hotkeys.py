import ctypes
import os
import re
import shutil
import subprocess
import time
from typing import Any, Callable, Mapping

from core.logger import get_logger
from services.agent_adapters.platform_helpers import (
    detect_linux_session_type,
    detect_os_platform,
)
from services.desktop_control.models import DesktopActionResult, RiskLevel

logger = get_logger("desktop_control.window_hotkeys")

VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_LWIN = 0x5B
VK_T = 0x54
VK_D = 0x44
VK_F11 = 0x7A
VK_OEM_PLUS = 0xBB
VK_OEM_MINUS = 0xBD
VK_0 = 0x30
KEYEVENTF_KEYUP = 0x0002

_HOTKEY_SPECS: dict[str, dict[str, Any]] = {
    "reopen_tab": {
        "x11_key": "ctrl+shift+t",
        "win_vks": (VK_CONTROL, VK_SHIFT, VK_T),
        "label": "Вернула закрытую вкладку",
        "repeatable": False,
    },
    "fullscreen": {
        "x11_key": "F11",
        "win_vks": (VK_F11,),
        "label": "Переключила полноэкранный режим",
        "repeatable": False,
    },
    "zoom_in": {
        "x11_key": "ctrl+equal",
        "win_vks": (VK_CONTROL, VK_OEM_PLUS),
        "label": "Увеличила масштаб",
        "repeatable": True,
    },
    "zoom_out": {
        "x11_key": "ctrl+minus",
        "win_vks": (VK_CONTROL, VK_OEM_MINUS),
        "label": "Уменьшила масштаб",
        "repeatable": True,
    },
    "zoom_reset": {
        "x11_key": "ctrl+0",
        "win_vks": (VK_CONTROL, VK_0),
        "label": "Сбросила масштаб к 100%",
        "repeatable": False,
    },
}

_HEX_WID_RE = re.compile(r"0x[0-9a-fA-F]+")


def send_win32_key_combo(
    vk_codes: tuple[int, ...] | list[int],
    key_event_fn: Callable[[int, int, int, int], Any] | None = None,
) -> bool:
    if not vk_codes:
        return False
    sender = key_event_fn
    if sender is None:
        user32 = getattr(getattr(ctypes, "windll", None), "user32", None)
        if user32 is None:
            return False
        sender = user32.keybd_event

    pressed: list[int] = []
    try:
        for vk in vk_codes:
            sender(int(vk), 0, 0, 0)
            pressed.append(int(vk))
        return True
    except Exception as exc:
        logger.debug("Win32 key combo failed (%s): %s", vk_codes, exc)
        return False
    finally:
        for vk in reversed(pressed):
            try:
                sender(int(vk), 0, KEYEVENTF_KEYUP, 0)
            except Exception:
                pass


def _run_cmd(
    cmd: list[str],
    run_fn: Callable[..., Any] = subprocess.run,
    timeout: float = 3.0,
) -> tuple[int, str, str]:
    try:
        proc = run_fn(cmd, capture_output=True, text=True, timeout=float(timeout), shell=False)
        return (
            int(getattr(proc, "returncode", 1)),
            str(getattr(proc, "stdout", "") or ""),
            str(getattr(proc, "stderr", "") or ""),
        )
    except Exception as exc:
        logger.debug("Hotkey command failed (%s): %s", cmd, exc)
        return 1, "", str(exc)


def _norm_wid_int(wid: str) -> int:
    raw = str(wid or "").strip().lower()
    try:
        return int(raw, 16) if raw.startswith("0x") else int(raw)
    except ValueError:
        return -1


def _x11_find_fallback_window(
    own_pid: int,
    wmctrl_bin: str,
    xdotool_bin: str,
    xprop_bin: str,
    run_fn: Callable[..., Any],
) -> tuple[str, str] | None:
    wm_windows: dict[int, tuple[str, int, str]] = {}
    wm_order: list[int] = []
    if wmctrl_bin:
        rc, out, _ = _run_cmd([wmctrl_bin, "-lGp"], run_fn=run_fn)
        if rc == 0:
            for line in out.splitlines():
                parts = line.split(None, 8)
                if len(parts) < 9:
                    continue
                try:
                    desktop = int(parts[1])
                    pid = int(parts[2])
                except ValueError:
                    continue
                title = parts[8].strip()
                if desktop < 0 or not title:
                    continue
                if pid == own_pid:
                    continue
                wid_int = _norm_wid_int(parts[0])
                if wid_int > 0:
                    wm_windows[wid_int] = (parts[0], pid, title)
                    wm_order.append(wid_int)

    if xprop_bin and wm_windows:
        rc_s, out_s, _ = _run_cmd([xprop_bin, "-root", "_NET_CLIENT_LIST_STACKING"], run_fn=run_fn)
        if rc_s == 0:
            stack_ids = [_norm_wid_int(tok) for tok in _HEX_WID_RE.findall(out_s)]
            for wid_int in reversed(stack_ids):
                if wid_int in wm_windows:
                    wid_str, _pid, title = wm_windows[wid_int]
                    return wid_str, title

    for wid_int in reversed(wm_order):
        wid_str, _pid, title = wm_windows[wid_int]
        return wid_str, title

    if xdotool_bin:
        rc, out, _ = _run_cmd([xdotool_bin, "search", "--onlyvisible", "--name", "."], run_fn=run_fn)
        if rc == 0:
            for raw_id in reversed(out.splitlines()):
                wid = raw_id.strip()
                if not wid:
                    continue
                rc_p, pid_out, _ = _run_cmd([xdotool_bin, "getwindowpid", wid], run_fn=run_fn)
                pid_val = int(pid_out.strip()) if rc_p == 0 and pid_out.strip().isdigit() else 0
                if pid_val == own_pid:
                    continue
                rc_n, name_out, _ = _run_cmd([xdotool_bin, "getwindowname", wid], run_fn=run_fn)
                title = name_out.strip() if rc_n == 0 else ""
                if title:
                    return wid, title
    return None


class _Win32HotkeyBackend:
    SW_RESTORE = 9

    def __init__(self):
        self._user32 = getattr(getattr(ctypes, "windll", None), "user32", None)

    @property
    def available(self) -> bool:
        return self._user32 is not None

    def get_foreground_pid(self) -> int:
        if not self._user32:
            return 0
        from ctypes import wintypes

        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return 0
        pid_val = wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        return int(pid_val.value)

    def focus_other_top_window(self, own_pid: int) -> tuple[bool, str]:
        if not self._user32:
            return False, ""
        from ctypes import wintypes

        chosen: list[tuple[int, str]] = []
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if chosen:
                return False
            if not self._user32.IsWindowVisible(hwnd):
                return True
            length = self._user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            pid_val = wintypes.DWORD(0)
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            if int(pid_val.value) == own_pid or int(pid_val.value) <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            self._user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title or title.lower() in ("program manager",):
                return True
            chosen.append((int(hwnd), title))
            return False

        try:
            self._user32.EnumWindows(enum_proc_type(_cb), 0)
        except Exception as exc:
            logger.debug("Win32 EnumWindows failed: %s", exc)
            return False, ""

        if not chosen:
            return False, ""
        hwnd, title = chosen[0]
        try:
            self._user32.ShowWindow(hwnd, self.SW_RESTORE)
            ok = bool(self._user32.SetForegroundWindow(hwnd))
            return ok, title
        except Exception:
            return False, ""

    def send_combo(self, vk_codes: tuple[int, ...]) -> bool:
        return send_win32_key_combo(vk_codes)


def send_active_window_hotkey(
    hotkey_action: str,
    steps: int = 1,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    own_pid: int | None = None,
    focus_delay_sec: float = 0.10,
    win32_backend: Any = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    act_key = str(hotkey_action or "").strip().lower()
    spec = _HOTKEY_SPECS.get(act_key)
    if spec is None:
        return DesktopActionResult(
            ok=False,
            action="active_hotkey",
            risk_level=RiskLevel.YELLOW,
            summary=f"Неизвестный хоткей: {hotkey_action}",
            os_platform=plat,
            status="error",
        )

    repeat_n = max(1, min(5, int(steps))) if spec["repeatable"] else 1
    my_pid = os.getpid() if own_pid is None else int(own_pid)

    if plat == "win32":
        backend = win32_backend if win32_backend is not None else _Win32HotkeyBackend()
        if not getattr(backend, "available", True):
            return DesktopActionResult(
                ok=False,
                action=f"hotkey_{act_key}",
                risk_level=RiskLevel.YELLOW,
                summary="Win32 API для отправки хоткеев недоступно.",
                os_platform=plat,
                status="unavailable",
            )
        switched_title = ""
        fg_pid = int(backend.get_foreground_pid() or 0)
        if fg_pid == my_pid:
            ok_focus, title = backend.focus_other_top_window(my_pid)
            if not ok_focus:
                return DesktopActionResult(
                    ok=False,
                    action=f"hotkey_{act_key}",
                    risk_level=RiskLevel.YELLOW,
                    summary="Сейчас активно только окно Акиры — нет другого видимого окна для отправки команды.",
                    os_platform=plat,
                    status="error",
                    speak_text="Не нашла другого открытого окна для этой команды.",
                )
            switched_title = title
            if focus_delay_sec > 0:
                time.sleep(float(focus_delay_sec))

        sent_ok = True
        for _ in range(repeat_n):
            if not backend.send_combo(spec["win_vks"]):
                sent_ok = False
                break
        if not sent_ok:
            return DesktopActionResult(
                ok=False,
                action=f"hotkey_{act_key}",
                risk_level=RiskLevel.YELLOW,
                summary="Не удалось отправить комбинацию клавиш в активное окно.",
                os_platform=plat,
                status="error",
            )
        step_note = f" ({repeat_n}x)" if repeat_n > 1 else ""
        msg = f"{spec['label']}{step_note}."
        return DesktopActionResult(
            ok=True,
            action=f"hotkey_{act_key}",
            risk_level=RiskLevel.YELLOW,
            summary=msg,
            details={"hotkey": act_key, "steps": repeat_n, "switched_window": switched_title},
            os_platform=plat,
            status="done",
            speak_text=f"{spec['label']}.",
        )

    if plat == "linux":
        session = detect_linux_session_type(env=env if env is not None else os.environ)
        if session == "wayland":
            return DesktopActionResult(
                ok=False,
                action=f"hotkey_{act_key}",
                risk_level=RiskLevel.YELLOW,
                summary=(
                    "На Wayland отправка синтетических хоткеев в чужое окно ограничена "
                    "политикой безопасности композитора."
                ),
                details={"session_type": "wayland"},
                os_platform=plat,
                status="unavailable",
                speak_text="На Wayland композитор запрещает отправку хоткеев в другие окна.",
            )

        xdotool_bin = which_fn("xdotool")
        if not xdotool_bin:
            return DesktopActionResult(
                ok=False,
                action=f"hotkey_{act_key}",
                risk_level=RiskLevel.YELLOW,
                summary="Для быстрых хоткеев на Linux X11 установи xdotool (sudo apt install -y xdotool).",
                os_platform=plat,
                status="unavailable",
                speak_text="На компьютере не установлен xdotool.",
            )

        wmctrl_bin = which_fn("wmctrl") or ""
        xprop_bin = which_fn("xprop") or ""
        switched_title = ""

        rc_a, act_wid_out, _ = _run_cmd([xdotool_bin, "getactivewindow"], run_fn=run_fn)
        active_pid = 0
        if rc_a == 0 and act_wid_out.strip():
            rc_p, pid_out, _ = _run_cmd([xdotool_bin, "getwindowpid", act_wid_out.strip()], run_fn=run_fn)
            if rc_p == 0 and pid_out.strip().isdigit():
                active_pid = int(pid_out.strip())

        if active_pid == my_pid:
            other = _x11_find_fallback_window(my_pid, wmctrl_bin, xdotool_bin, xprop_bin, run_fn)
            if other is None:
                return DesktopActionResult(
                    ok=False,
                    action=f"hotkey_{act_key}",
                    risk_level=RiskLevel.YELLOW,
                    summary="Сейчас активно только окно Акиры — нет другого видимого окна для отправки хоткея.",
                    os_platform=plat,
                    status="error",
                    speak_text="Не нашла другого открытого окна для этой команды.",
                )
            target_wid, switched_title = other
            activated = False
            if wmctrl_bin:
                rc_f, _, _ = _run_cmd([wmctrl_bin, "-i", "-a", target_wid], run_fn=run_fn)
                activated = rc_f == 0
            if not activated:
                rc_f, _, _ = _run_cmd([xdotool_bin, "windowactivate", "--sync", target_wid], run_fn=run_fn)
                activated = rc_f == 0
            if not activated:
                return DesktopActionResult(
                    ok=False,
                    action=f"hotkey_{act_key}",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Не удалось переключить фокус на окно «{switched_title}».",
                    os_platform=plat,
                    status="error",
                )
            if focus_delay_sec > 0:
                time.sleep(float(focus_delay_sec))

        for _ in range(repeat_n):
            rc_k, _, err_k = _run_cmd([xdotool_bin, "key", "--clearmodifiers", spec["x11_key"]], run_fn=run_fn)
            if rc_k != 0:
                return DesktopActionResult(
                    ok=False,
                    action=f"hotkey_{act_key}",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Ошибка отправки хоткея {spec['x11_key']}: {err_k or 'xdotool вернул ошибку'}",
                    os_platform=plat,
                    status="error",
                )

        step_note = f" ({repeat_n}x)" if repeat_n > 1 else ""
        msg = f"{spec['label']}{step_note}."
        return DesktopActionResult(
            ok=True,
            action=f"hotkey_{act_key}",
            risk_level=RiskLevel.YELLOW,
            summary=msg,
            details={"hotkey": act_key, "x11_key": spec["x11_key"], "steps": repeat_n, "switched_window": switched_title},
            os_platform=plat,
            status="done",
            speak_text=f"{spec['label']}.",
        )

    return DesktopActionResult(
        ok=False,
        action=f"hotkey_{act_key}",
        risk_level=RiskLevel.YELLOW,
        summary=f"Быстрые хоткеи на платформе {plat} пока не поддерживаются.",
        os_platform=plat,
        status="unavailable",
    )
