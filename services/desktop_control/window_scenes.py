import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable, Mapping

from core.logger import get_logger
from services.agent_adapters.platform_helpers import (
    detect_linux_session_type,
    detect_os_platform,
)
from services.desktop_control.models import (
    DesktopActionResult,
    RiskLevel,
    load_desktop_scenes_config,
)

logger = get_logger("desktop_control.window_scenes")

_XRANDR_MONITOR_RE = re.compile(r"^(\S+)\s+connected(?:\s+primary)?\s+(\d+)x(\d+)\+(\d+)\+(\d+)")
_WMCTRL_WA_RE = re.compile(r"WA:\s*(\d+),(\d+)\s+(\d+)x(\d+)")


@dataclass
class WindowInfo:
    wid: str
    title: str
    pid: int = 0
    desktop: int = 0
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0


@dataclass
class MonitorRect:
    name: str
    x: int
    y: int
    w: int
    h: int
    primary: bool = False


def _wayland_unavailable(action: str) -> DesktopActionResult:
    return DesktopActionResult(
        ok=False,
        action=action,
        risk_level=RiskLevel.YELLOW,
        summary=(
            "На сессии Wayland прямое управление окнами других приложений (фокус, раскладка, "
            "перенос на другой монитор) ограничено политикой композитора."
        ),
        details={"session_type": "wayland"},
        os_platform="linux",
        status="unavailable",
        speak_text="На Wayland композитор не даёт управлять окнами других программ.",
    )


def _match_window_query(windows: list[WindowInfo], queries: list[str]) -> WindowInfo | None:
    norm_queries = [str(q or "").strip().lower() for q in queries if str(q or "").strip()]
    if not norm_queries:
        return None
    for q in norm_queries:
        for win in windows:
            if q in win.title.lower():
                return win
    return None


def _is_kept_window(win: WindowInfo, keep_titles: list[str]) -> bool:
    title_low = win.title.lower()
    for pattern in keep_titles:
        pat = str(pattern or "").strip().lower()
        if pat and pat in title_low:
            return True
    return False


def _run_cmd(
    cmd: list[str],
    run_fn: Callable[..., Any] = subprocess.run,
    timeout: float = 3.5,
) -> tuple[int, str, str]:
    try:
        proc = run_fn(cmd, capture_output=True, text=True, timeout=float(timeout), shell=False)
        return (
            int(getattr(proc, "returncode", 1)),
            str(getattr(proc, "stdout", "") or ""),
            str(getattr(proc, "stderr", "") or ""),
        )
    except Exception as exc:
        logger.debug("Window command failed (%s): %s", cmd, exc)
        return 1, "", str(exc)


class _X11WindowBackend:
    def __init__(
        self,
        which_fn: Callable[[str], str | None] = shutil.which,
        run_fn: Callable[..., Any] = subprocess.run,
    ):
        self.which_fn = which_fn
        self.run_fn = run_fn
        self.wmctrl_bin = which_fn("wmctrl") or ""
        self.xdotool_bin = which_fn("xdotool") or ""
        self.xrandr_bin = which_fn("xrandr") or ""

    @property
    def available(self) -> bool:
        return bool(self.wmctrl_bin or self.xdotool_bin)

    def get_monitors(self) -> list[MonitorRect]:
        monitors: list[MonitorRect] = []
        if self.xrandr_bin:
            rc, out, _ = _run_cmd([self.xrandr_bin, "--query"], run_fn=self.run_fn)
            if rc == 0:
                for line in out.splitlines():
                    match = _XRANDR_MONITOR_RE.match(line.strip())
                    if match:
                        monitors.append(
                            MonitorRect(
                                name=match.group(1),
                                w=int(match.group(2)),
                                h=int(match.group(3)),
                                x=int(match.group(4)),
                                y=int(match.group(5)),
                                primary=" primary " in line,
                            )
                        )
        wa = self._get_workarea()
        if not monitors:
            if wa is not None:
                return [wa]
            return [MonitorRect(name="primary", x=0, y=0, w=1920, h=1040, primary=True)]
        if wa is not None and len(monitors) == 1:
            monitors[0] = MonitorRect(
                name=monitors[0].name,
                x=wa.x,
                y=wa.y,
                w=wa.w,
                h=wa.h,
                primary=True,
            )
        elif wa is not None:
            for idx, mon in enumerate(monitors):
                if mon.x <= wa.x < mon.x + mon.w and mon.y <= wa.y < mon.y + mon.h:
                    new_w = min(mon.w, max(320, wa.x + wa.w - mon.x))
                    new_h = min(mon.h, max(240, wa.y + wa.h - mon.y))
                    monitors[idx] = MonitorRect(
                        name=mon.name,
                        x=max(mon.x, wa.x),
                        y=max(mon.y, wa.y),
                        w=new_w,
                        h=new_h,
                        primary=mon.primary,
                    )
                    break
        return monitors

    def _get_workarea(self) -> MonitorRect | None:
        if not self.wmctrl_bin:
            return None
        rc, out, _ = _run_cmd([self.wmctrl_bin, "-d"], run_fn=self.run_fn)
        if rc != 0:
            return None
        for line in out.splitlines():
            if " * " in line or line.strip().startswith("0  *"):
                m = _WMCTRL_WA_RE.search(line)
                if m:
                    return MonitorRect(
                        name="workarea",
                        x=int(m.group(1)),
                        y=int(m.group(2)),
                        w=int(m.group(3)),
                        h=int(m.group(4)),
                        primary=True,
                    )
        return None

    def list_windows(self) -> list[WindowInfo]:
        windows: list[WindowInfo] = []
        if self.wmctrl_bin:
            rc, out, _ = _run_cmd([self.wmctrl_bin, "-lGp"], run_fn=self.run_fn)
            if rc == 0:
                for line in out.splitlines():
                    parts = line.split(None, 8)
                    if len(parts) < 9:
                        continue
                    wid = parts[0]
                    try:
                        desktop = int(parts[1])
                        pid = int(parts[2])
                        x, y, w, h = int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6])
                    except ValueError:
                        continue
                    title = parts[8].strip()
                    if not title or desktop < 0:
                        continue
                    windows.append(WindowInfo(wid=wid, title=title, pid=pid, desktop=desktop, x=x, y=y, w=w, h=h))
                return windows

        if self.xdotool_bin:
            rc, out, _ = _run_cmd([self.xdotool_bin, "search", "--onlyvisible", "--name", "."], run_fn=self.run_fn)
            if rc == 0:
                for raw_id in out.splitlines()[:60]:
                    wid = raw_id.strip()
                    if not wid:
                        continue
                    rc_n, name_out, _ = _run_cmd([self.xdotool_bin, "getwindowname", wid], run_fn=self.run_fn)
                    title = name_out.strip() if rc_n == 0 else ""
                    if title:
                        windows.append(WindowInfo(wid=wid, title=title))
        return windows

    def focus_window(self, win: WindowInfo) -> bool:
        if self.wmctrl_bin:
            rc, _, _ = _run_cmd([self.wmctrl_bin, "-i", "-a", win.wid], run_fn=self.run_fn)
            if rc == 0:
                return True
        if self.xdotool_bin:
            rc, _, _ = _run_cmd([self.xdotool_bin, "windowactivate", "--sync", win.wid], run_fn=self.run_fn)
            return rc == 0
        return False

    def minimize_window(self, win: WindowInfo) -> bool:
        if self.xdotool_bin:
            rc, _, _ = _run_cmd([self.xdotool_bin, "windowminimize", win.wid], run_fn=self.run_fn)
            if rc == 0:
                return True
        if self.wmctrl_bin:
            rc, _, _ = _run_cmd([self.wmctrl_bin, "-i", "-r", win.wid, "-b", "add,hidden"], run_fn=self.run_fn)
            return rc == 0
        return False

    def maximize_window(self, win: WindowInfo) -> bool:
        if self.wmctrl_bin:
            rc, _, _ = _run_cmd(
                [self.wmctrl_bin, "-i", "-r", win.wid, "-b", "add,maximized_vert,maximized_horz"],
                run_fn=self.run_fn,
            )
            if rc == 0:
                return True
        return self.focus_window(win)

    def move_resize_window(self, win: WindowInfo, x: int, y: int, w: int, h: int) -> bool:
        if self.wmctrl_bin:
            _run_cmd(
                [self.wmctrl_bin, "-i", "-r", win.wid, "-b", "remove,maximized_vert,maximized_horz,hidden"],
                run_fn=self.run_fn,
            )
            rc, _, _ = _run_cmd(
                [self.wmctrl_bin, "-i", "-r", win.wid, "-e", f"0,{int(x)},{int(y)},{int(w)},{int(h)}"],
                run_fn=self.run_fn,
            )
            if rc == 0:
                return True
        if self.xdotool_bin:
            rc1, _, _ = _run_cmd([self.xdotool_bin, "windowmove", win.wid, str(int(x)), str(int(y))], run_fn=self.run_fn)
            rc2, _, _ = _run_cmd([self.xdotool_bin, "windowsize", win.wid, str(int(w)), str(int(h))], run_fn=self.run_fn)
            return rc1 == 0 and rc2 == 0
        return False


class _Win32WindowBackend:
    SW_RESTORE = 9
    SW_MINIMIZE = 6
    SW_MAXIMIZE = 3

    def __init__(self):
        self._user32 = getattr(getattr(ctypes, "windll", None), "user32", None)

    @property
    def available(self) -> bool:
        return self._user32 is not None

    def get_monitors(self) -> list[MonitorRect]:
        if not self._user32:
            return [MonitorRect(name="primary", x=0, y=0, w=1920, h=1040, primary=True)]
        from ctypes import wintypes

        class _RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", _RECT),
                ("rcWork", _RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        monitors: list[MonitorRect] = []
        enum_proc_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(_RECT), wintypes.LPARAM
        )

        def _cb(hmon, _hdc, _lprc, _data):
            info = _MONITORINFO()
            info.cbSize = ctypes.sizeof(_MONITORINFO)
            if self._user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                work = info.rcWork
                monitors.append(
                    MonitorRect(
                        name=f"monitor-{len(monitors) + 1}",
                        x=int(work.left),
                        y=int(work.top),
                        w=max(320, int(work.right - work.left)),
                        h=max(240, int(work.bottom - work.top)),
                        primary=bool(info.dwFlags & 1),
                    )
                )
            return True

        try:
            self._user32.EnumDisplayMonitors(0, 0, enum_proc_type(_cb), 0)
        except Exception as exc:
            logger.debug("EnumDisplayMonitors failed: %s", exc)
        return monitors or [MonitorRect(name="primary", x=0, y=0, w=1920, h=1040, primary=True)]

    def list_windows(self) -> list[WindowInfo]:
        if not self._user32:
            return []
        from ctypes import wintypes

        windows: list[WindowInfo] = []
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if not self._user32.IsWindowVisible(hwnd):
                return True
            length = self._user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            self._user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True
            pid_val = wintypes.DWORD(0)
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            windows.append(WindowInfo(wid=str(int(hwnd)), title=title, pid=int(pid_val.value)))
            return True

        try:
            self._user32.EnumWindows(enum_proc_type(_cb), 0)
        except Exception as exc:
            logger.debug("EnumWindows failed: %s", exc)
        return windows

    def focus_window(self, win: WindowInfo) -> bool:
        if not self._user32:
            return False
        try:
            hwnd = int(win.wid)
            self._user32.ShowWindow(hwnd, self.SW_RESTORE)
            return bool(self._user32.SetForegroundWindow(hwnd))
        except Exception:
            return False

    def minimize_window(self, win: WindowInfo) -> bool:
        if not self._user32:
            return False
        try:
            return bool(self._user32.ShowWindow(int(win.wid), self.SW_MINIMIZE))
        except Exception:
            return False

    def maximize_window(self, win: WindowInfo) -> bool:
        if not self._user32:
            return False
        try:
            return bool(self._user32.ShowWindow(int(win.wid), self.SW_MAXIMIZE))
        except Exception:
            return False

    def move_resize_window(self, win: WindowInfo, x: int, y: int, w: int, h: int) -> bool:
        if not self._user32:
            return False
        try:
            hwnd = int(win.wid)
            self._user32.ShowWindow(hwnd, self.SW_RESTORE)
            return bool(self._user32.MoveWindow(hwnd, int(x), int(y), int(w), int(h), True))
        except Exception:
            return False


def _resolve_backend(
    action: str,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win32_backend: Any = None,
) -> tuple[Any, DesktopActionResult | None, str]:
    plat = detect_os_platform(os_platform)
    if plat == "win32":
        backend = win32_backend if win32_backend is not None else _Win32WindowBackend()
        if not getattr(backend, "available", True):
            return None, DesktopActionResult(
                ok=False,
                action=action,
                risk_level=RiskLevel.YELLOW,
                summary="Win32 API управления окнами недоступно в текущем окружении.",
                os_platform=plat,
                status="unavailable",
            ), plat
        return backend, None, plat

    if plat == "linux":
        session = detect_linux_session_type(env=env if env is not None else os.environ)
        if session == "wayland":
            return None, _wayland_unavailable(action), plat
        backend = _X11WindowBackend(which_fn=which_fn, run_fn=run_fn)
        if not backend.available:
            return None, DesktopActionResult(
                ok=False,
                action=action,
                risk_level=RiskLevel.YELLOW,
                summary="Для управления окнами на Linux X11 установи wmctrl или xdotool.",
                os_platform=plat,
                status="unavailable",
                speak_text="На компьютере не установлены утилиты wmctrl и xdotool.",
            ), plat
        return backend, None, plat

    return None, DesktopActionResult(
        ok=False,
        action=action,
        risk_level=RiskLevel.YELLOW,
        summary=f"Управление окнами на платформе {plat} пока не поддерживается.",
        os_platform=plat,
        status="unavailable",
    ), plat


def list_windows(
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win32_backend: Any = None,
) -> DesktopActionResult:
    backend, err_res, plat = _resolve_backend(
        "list_windows", os_platform=os_platform, env=env, which_fn=which_fn, run_fn=run_fn, win32_backend=win32_backend
    )
    if err_res is not None:
        return err_res
    wins = backend.list_windows()
    if not wins:
        return DesktopActionResult(
            ok=True,
            action="list_windows",
            risk_level=RiskLevel.GREEN,
            summary="Открытых окон не найдено.",
            details={"windows": []},
            os_platform=plat,
            status="done",
            speak_text="Открытых окон не нашла.",
        )
    lines = [f"Открытые окна ({len(wins)}):"]
    for idx, w in enumerate(wins[:20], start=1):
        lines.append(f"{idx}. {w.title}")
    return DesktopActionResult(
        ok=True,
        action="list_windows",
        risk_level=RiskLevel.GREEN,
        summary="\n".join(lines),
        details={"windows": [{"wid": w.wid, "title": w.title, "pid": w.pid} for w in wins]},
        os_platform=plat,
        status="done",
        speak_text=f"Открыто окон: {len(wins)}. Список уже в чате.",
    )


def focus_window(
    query: str,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win32_backend: Any = None,
) -> DesktopActionResult:
    backend, err_res, plat = _resolve_backend(
        "focus_window", os_platform=os_platform, env=env, which_fn=which_fn, run_fn=run_fn, win32_backend=win32_backend
    )
    if err_res is not None:
        return err_res
    win = _match_window_query(backend.list_windows(), [query])
    if win is None:
        return DesktopActionResult(
            ok=False,
            action="focus_window",
            risk_level=RiskLevel.YELLOW,
            summary=f"Окно с названием «{query}» не найдено.",
            os_platform=plat,
            status="error",
            speak_text=f"Не нашла окно {query}.",
        )
    ok = backend.focus_window(win)
    return DesktopActionResult(
        ok=ok,
        action="focus_window",
        risk_level=RiskLevel.YELLOW,
        summary=f"Переключилась на окно «{win.title}»." if ok else f"Не удалось активировать окно «{win.title}».",
        details={"wid": win.wid, "title": win.title},
        os_platform=plat,
        status="done" if ok else "error",
        speak_text=f"Переключилась на {win.title}." if ok else "Не удалось переключить окно.",
    )


def minimize_others(
    keep_titles: list[str] | None = None,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win32_backend: Any = None,
) -> DesktopActionResult:
    backend, err_res, plat = _resolve_backend(
        "minimize_others", os_platform=os_platform, env=env, which_fn=which_fn, run_fn=run_fn, win32_backend=win32_backend
    )
    if err_res is not None:
        return err_res
    keeps = list(keep_titles) if keep_titles is not None else ["Akira", "Акира"]
    minimized = 0
    for win in backend.list_windows():
        if _is_kept_window(win, keeps):
            continue
        if backend.minimize_window(win):
            minimized += 1
    return DesktopActionResult(
        ok=True,
        action="minimize_others",
        risk_level=RiskLevel.YELLOW,
        summary=f"Свернула лишние окна ({minimized}).",
        details={"minimized": minimized, "keep_titles": keeps},
        os_platform=plat,
        status="done",
        speak_text=f"Свернула лишние окна: {minimized}.",
    )


def tile_two_windows(
    left_queries: list[str],
    right_queries: list[str],
    monitor_index: int = 0,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win32_backend: Any = None,
) -> DesktopActionResult:
    backend, err_res, plat = _resolve_backend(
        "tile_windows", os_platform=os_platform, env=env, which_fn=which_fn, run_fn=run_fn, win32_backend=win32_backend
    )
    if err_res is not None:
        return err_res
    windows = backend.list_windows()
    monitors = backend.get_monitors()
    mon = monitors[monitor_index] if 0 <= monitor_index < len(monitors) else monitors[0]
    half_w = int(mon.w / 2)

    left_win = _match_window_query(windows, left_queries)
    right_win = _match_window_query([w for w in windows if left_win is None or w.wid != left_win.wid], right_queries)

    placed: list[str] = []
    if left_win is not None:
        backend.focus_window(left_win)
        if backend.move_resize_window(left_win, mon.x, mon.y, half_w, mon.h):
            placed.append(f"слева: {left_win.title}")
    if right_win is not None:
        backend.focus_window(right_win)
        if backend.move_resize_window(right_win, mon.x + half_w, mon.y, mon.w - half_w, mon.h):
            placed.append(f"справа: {right_win.title}")

    if not placed:
        return DesktopActionResult(
            ok=False,
            action="tile_windows",
            risk_level=RiskLevel.YELLOW,
            summary="Не нашла подходящих открытых окон для раскладки слева и справа.",
            os_platform=plat,
            status="error",
            speak_text="Не нашла нужные окна для раскладки.",
        )

    return DesktopActionResult(
        ok=True,
        action="tile_windows",
        risk_level=RiskLevel.YELLOW,
        summary="Разложила окна — " + "; ".join(placed) + ".",
        details={"placed": placed, "monitor": mon.name},
        os_platform=plat,
        status="done",
        speak_text="Разложила окна по сторонам экрана.",
    )


def move_window_to_monitor(
    query: str,
    monitor_index: int = 1,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win32_backend: Any = None,
) -> DesktopActionResult:
    backend, err_res, plat = _resolve_backend(
        "move_window_monitor", os_platform=os_platform, env=env, which_fn=which_fn, run_fn=run_fn, win32_backend=win32_backend
    )
    if err_res is not None:
        return err_res
    monitors = backend.get_monitors()
    if len(monitors) < 2:
        return DesktopActionResult(
            ok=False,
            action="move_window_monitor",
            risk_level=RiskLevel.YELLOW,
            summary="Второй монитор не обнаружен — сейчас активен только один экран.",
            os_platform=plat,
            status="unavailable",
            speak_text="Второй монитор сейчас не подключён.",
        )
    idx = max(0, min(len(monitors) - 1, int(monitor_index)))
    target_mon = monitors[idx]
    win = _match_window_query(backend.list_windows(), [query])
    if win is None:
        return DesktopActionResult(
            ok=False,
            action="move_window_monitor",
            risk_level=RiskLevel.YELLOW,
            summary=f"Окно «{query}» не найдено.",
            os_platform=plat,
            status="error",
        )
    w = min(target_mon.w, max(640, win.w if win.w > 0 else int(target_mon.w * 0.85)))
    h = min(target_mon.h, max(480, win.h if win.h > 0 else int(target_mon.h * 0.85)))
    ok = backend.move_resize_window(win, target_mon.x, target_mon.y, w, h)
    return DesktopActionResult(
        ok=ok,
        action="move_window_monitor",
        risk_level=RiskLevel.YELLOW,
        summary=f"Перенесла окно «{win.title}» на монитор {idx + 1} ({target_mon.name})." if ok else "Не удалось перенести окно.",
        details={"title": win.title, "monitor_index": idx, "monitor_name": target_mon.name},
        os_platform=plat,
        status="done" if ok else "error",
        speak_text=f"Перенесла {win.title} на монитор {idx + 1}." if ok else "Не удалось перенести окно.",
    )


def apply_scene(
    scene_name: str,
    scenes_path: str | Path | None = None,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win32_backend: Any = None,
) -> DesktopActionResult:
    cfg = load_desktop_scenes_config(scenes_path)
    scenes = cfg.get("scenes") if isinstance(cfg, dict) else {}
    key = str(scene_name or "").strip().lower()
    scene = scenes.get(key) if isinstance(scenes, dict) else None
    if not isinstance(scene, dict):
        return DesktopActionResult(
            ok=False,
            action="apply_scene",
            risk_level=RiskLevel.YELLOW,
            summary=f"Сцена «{scene_name}» не найдена в data/desktop_scenes.json.",
            os_platform=detect_os_platform(os_platform),
            status="error",
        )

    backend, err_res, plat = _resolve_backend(
        f"scene_{key}", os_platform=os_platform, env=env, which_fn=which_fn, run_fn=run_fn, win32_backend=win32_backend
    )
    if err_res is not None:
        return err_res

    label = str(scene.get("label") or key)
    windows = backend.list_windows()
    monitors = backend.get_monitors()
    mon = monitors[0]
    half_w = int(mon.w / 2)

    keep_titles = [str(t) for t in (scene.get("keep_titles") or ["Akira", "Акира"])]
    left_queries = [str(t) for t in (scene.get("left") or [])]
    right_queries = [str(t) for t in (scene.get("right") or [])]

    left_win = _match_window_query(windows, left_queries) if left_queries else None
    right_win = (
        _match_window_query([w for w in windows if left_win is None or w.wid != left_win.wid], right_queries)
        if right_queries
        else None
    )

    keep_wids: set[str] = set()
    placed_notes: list[str] = []
    if left_win is not None:
        keep_wids.add(left_win.wid)
    if right_win is not None:
        keep_wids.add(right_win.wid)

    minimized_count = 0
    if scene.get("minimize_others", False):
        for win in windows:
            if win.wid in keep_wids or _is_kept_window(win, keep_titles):
                continue
            if backend.minimize_window(win):
                minimized_count += 1

    if left_win is not None:
        backend.focus_window(left_win)
        if backend.move_resize_window(left_win, mon.x, mon.y, half_w, mon.h):
            placed_notes.append(f"слева: {left_win.title}")
    if right_win is not None:
        backend.focus_window(right_win)
        if backend.move_resize_window(right_win, mon.x + half_w, mon.y, mon.w - half_w, mon.h):
            placed_notes.append(f"справа: {right_win.title}")

    mic_note = ""
    if scene.get("mute_mic", False):
        from services.desktop_control.system_toggles import set_mic_mute

        mic_res = set_mic_mute(True, os_platform=plat, which_fn=which_fn, run_fn=run_fn)
        if mic_res.ok:
            mic_note = " Микрофон приглушён."

    parts = [f"Сцена «{label}» применена."]
    if placed_notes:
        parts.append("Разложены: " + "; ".join(placed_notes) + ".")
    if minimized_count > 0:
        parts.append(f"Свёрнуто лишних окон: {minimized_count}.")
    if mic_note:
        parts.append(mic_note.strip())

    return DesktopActionResult(
        ok=True,
        action=f"scene_{key}",
        risk_level=RiskLevel.YELLOW,
        summary=" ".join(parts),
        details={"scene": key, "placed": placed_notes, "minimized": minimized_count},
        os_platform=plat,
        status="done",
        speak_text=f"Включила сцену {label}.",
    )


MAX_WORKSPACES = 12


def _parse_wmctrl_desktops(output: str) -> list[dict[str, Any]]:
    desktops: list[dict[str, Any]] = []
    for line in str(output or "").splitlines():
        parts = line.split()
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        idx = int(parts[0])
        is_current = parts[1] == "*"
        desktops.append({"index": idx, "current": is_current, "raw": line.strip()})
    desktops.sort(key=lambda d: d["index"])
    return desktops


def _parse_wmctrl_window_desktops(output: str) -> set[int]:
    occupied: set[int] = set()
    for line in str(output or "").splitlines():
        parts = line.split(None, 3)
        if len(parts) < 2:
            continue
        try:
            desk = int(parts[1])
        except ValueError:
            continue
        if desk >= 0:
            occupied.add(desk)
    return occupied


def _is_dynamic_workspaces_gnome(
    env: Mapping[str, str],
    which_fn: Callable[[str], str | None],
    run_fn: Callable[..., Any],
) -> bool:
    gsettings = which_fn("gsettings")
    if not gsettings:
        return False
    desktop_hint = " ".join([
        str(env.get("XDG_CURRENT_DESKTOP", "") or ""),
        str(env.get("DESKTOP_SESSION", "") or ""),
    ]).lower()
    if "cinnamon" in desktop_hint or "xfce" in desktop_hint or "kde" in desktop_hint or "plasma" in desktop_hint:
        return False
    rc, out, _ = _run_cmd([gsettings, "get", "org.gnome.mutter", "dynamic-workspaces"], run_fn=run_fn, timeout=2.0)
    return rc == 0 and out.strip().lower() == "true"


def create_new_workspace(
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win_key_event_fn: Callable[[int, int, int, int], Any] | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    environ = env if env is not None else os.environ

    if plat == "win32":
        from services.desktop_control.window_hotkeys import (
            VK_CONTROL,
            VK_D,
            VK_LWIN,
            send_win32_key_combo,
        )

        ok = send_win32_key_combo((VK_CONTROL, VK_LWIN, VK_D), key_event_fn=win_key_event_fn)
        if not ok:
            return DesktopActionResult(
                ok=False,
                action="new_workspace",
                risk_level=RiskLevel.YELLOW,
                summary="Не удалось создать новый виртуальный рабочий стол через Ctrl+Win+D.",
                os_platform=plat,
                status="error",
            )
        return DesktopActionResult(
            ok=True,
            action="new_workspace",
            risk_level=RiskLevel.YELLOW,
            summary="Создала новый рабочий стол и переключилась на него.",
            details={"method": "win32_ctrl_win_d"},
            os_platform=plat,
            status="done",
            speak_text="Создала новый рабочий стол и переключилась на него.",
        )

    if plat == "linux":
        session = detect_linux_session_type(env=environ)
        if session == "wayland":
            return _wayland_unavailable("new_workspace")

        wmctrl_bin = which_fn("wmctrl")
        if not wmctrl_bin:
            return DesktopActionResult(
                ok=False,
                action="new_workspace",
                risk_level=RiskLevel.YELLOW,
                summary="Для создания рабочего стола на Linux X11 установи wmctrl (sudo apt install -y wmctrl).",
                os_platform=plat,
                status="unavailable",
                speak_text="На компьютере не установлен wmctrl.",
            )

        rc_d, out_d, err_d = _run_cmd([wmctrl_bin, "-d"], run_fn=run_fn)
        desktops = _parse_wmctrl_desktops(out_d) if rc_d == 0 else []
        if not desktops:
            return DesktopActionResult(
                ok=False,
                action="new_workspace",
                risk_level=RiskLevel.YELLOW,
                summary=f"Не удалось получить список рабочих столов через wmctrl: {err_d or 'пустой ответ'}",
                os_platform=plat,
                status="error",
            )

        rc_l, out_l, _ = _run_cmd([wmctrl_bin, "-l"], run_fn=run_fn)
        occupied = _parse_wmctrl_window_desktops(out_l) if rc_l == 0 else set()
        dynamic_mode = _is_dynamic_workspaces_gnome(environ, which_fn, run_fn)

        if dynamic_mode:
            last_idx = desktops[-1]["index"]
            if last_idx not in occupied:
                rc_s, _, err_s = _run_cmd([wmctrl_bin, "-s", str(last_idx)], run_fn=run_fn)
                if rc_s == 0:
                    return DesktopActionResult(
                        ok=True,
                        action="new_workspace",
                        risk_level=RiskLevel.YELLOW,
                        summary="Создала новый рабочий стол и переключилась на него.",
                        details={
                            "workspace_index": last_idx,
                            "workspace_count": len(desktops),
                            "dynamic": True,
                            "reused_empty_tail": True,
                        },
                        os_platform=plat,
                        status="done",
                        speak_text="Создала новый рабочий стол и переключилась на него.",
                    )
                return DesktopActionResult(
                    ok=False,
                    action="new_workspace",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Не удалось переключиться на рабочий стол №{last_idx + 1}: {err_s}",
                    os_platform=plat,
                    status="error",
                )

        if len(desktops) >= MAX_WORKSPACES:
            return DesktopActionResult(
                ok=False,
                action="new_workspace",
                risk_level=RiskLevel.YELLOW,
                summary=f"Достигнут лимит рабочих столов ({MAX_WORKSPACES}).",
                details={"workspace_count": len(desktops), "limit": MAX_WORKSPACES},
                os_platform=plat,
                status="error",
                speak_text=f"Уже открыто максимум рабочих столов — {MAX_WORKSPACES}.",
            )

        target_count = len(desktops) + 1
        _run_cmd([wmctrl_bin, "-n", str(target_count)], run_fn=run_fn)
        rc_after, out_after, _ = _run_cmd([wmctrl_bin, "-d"], run_fn=run_fn)
        after_desktops = _parse_wmctrl_desktops(out_after) if rc_after == 0 else []

        if len(after_desktops) <= len(desktops):
            hint = (
                "Оконный менеджер GNOME/Mutter в динамическом режиме отклонил ручное добавление стола."
                if dynamic_mode
                else "Оконный менеджер не увеличил число рабочих столов по запросу wmctrl."
            )
            return DesktopActionResult(
                ok=False,
                action="new_workspace",
                risk_level=RiskLevel.YELLOW,
                summary=hint,
                details={"before_count": len(desktops), "after_count": len(after_desktops), "dynamic": dynamic_mode},
                os_platform=plat,
                status="unavailable" if dynamic_mode else "error",
                speak_text="Оконный менеджер не позволил добавить новый рабочий стол.",
            )

        new_idx = after_desktops[-1]["index"]
        rc_sw, _, err_sw = _run_cmd([wmctrl_bin, "-s", str(new_idx)], run_fn=run_fn)
        if rc_sw != 0:
            return DesktopActionResult(
                ok=False,
                action="new_workspace",
                risk_level=RiskLevel.YELLOW,
                summary=f"Рабочий стол №{new_idx + 1} создан, но переключиться на него не удалось: {err_sw}",
                details={"workspace_index": new_idx, "workspace_count": len(after_desktops)},
                os_platform=plat,
                status="error",
            )

        return DesktopActionResult(
            ok=True,
            action="new_workspace",
            risk_level=RiskLevel.YELLOW,
            summary="Создала новый рабочий стол и переключилась на него.",
            details={
                "workspace_index": new_idx,
                "workspace_count": len(after_desktops),
                "dynamic": dynamic_mode,
            },
            os_platform=plat,
            status="done",
            speak_text="Создала новый рабочий стол и переключилась на него.",
        )

    return DesktopActionResult(
        ok=False,
        action="new_workspace",
        risk_level=RiskLevel.YELLOW,
        summary=f"Создание виртуальных рабочих столов на платформе {plat} не поддерживается.",
        os_platform=plat,
        status="unavailable",
    )
