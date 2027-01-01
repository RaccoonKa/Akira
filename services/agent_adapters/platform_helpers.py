import base64
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from core.logger import get_logger
from core.utils.platform_utils import subprocess_no_window_kwargs

logger = get_logger("agent_adapters.platform_helpers")

_JSONC_BLOCK_COMMENT_RE = re.compile(r"(?s)\x2f\*.*?\*\x2f")
_JSONC_LINE_COMMENT_RE = re.compile(r"(?m)(^|[\s,{])(?:\x2f\x2f).*$")
_JSONC_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")
_TRUST_TITLE_MARKERS = (
    "trust the authors",
    "workspace trust",
    "do you trust",
    "доверяете ли вы авторам",
    "доверие к рабочей области",
)


def detect_os_platform(platform_override: str | None = None) -> str:
    raw = str(platform_override or sys.platform).strip().lower()
    if raw.startswith("win"):
        return "win32"
    if raw.startswith("darwin") or raw == "macos":
        return "darwin"
    return "linux"


def detect_linux_session_type(env: Mapping[str, str] | None = None) -> str:
    environ = env if env is not None else os.environ
    session = str(environ.get("XDG_SESSION_TYPE", "") or "").strip().lower()
    if session in ("x11", "wayland"):
        return session
    if environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def find_vscode_command(
    configured_cmd: str = "",
    os_platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    env: Mapping[str, str] | None = None,
    isfile_fn: Callable[[str], bool] = os.path.isfile,
) -> str:
    plat = detect_os_platform(os_platform)
    environ = env if env is not None else os.environ
    explicit = str(configured_cmd or "").strip()
    if explicit:
        expanded = os.path.expanduser(os.path.expandvars(explicit))
        if isfile_fn(expanded):
            return expanded
        found = which_fn(explicit)
        if found:
            return found
        return ""

    if plat == "win32":
        for name in ("code.cmd", "code"):
            found = which_fn(name)
            if found:
                return found
        local_app = str(environ.get("LOCALAPPDATA", "") or "").strip()
        prog_files = str(environ.get("ProgramFiles", "") or "").strip()
        prog_x86 = str(environ.get("ProgramFiles(x86)", "") or "").strip()
        candidates: list[str] = []
        if local_app:
            candidates.append(os.path.join(local_app, "Programs", "Microsoft VS Code", "bin", "code.cmd"))
        if prog_files:
            candidates.append(os.path.join(prog_files, "Microsoft VS Code", "bin", "code.cmd"))
        if prog_x86:
            candidates.append(os.path.join(prog_x86, "Microsoft VS Code", "bin", "code.cmd"))
        for cand in candidates:
            if isfile_fn(cand):
                return cand
        return ""

    found_linux = which_fn("code")
    return found_linux or ""


def build_vscode_launch_command(
    vscode_cmd: str,
    project_dir: Path | str,
    task_file: Path | str | None = None,
    os_platform: str | None = None,
) -> list[str]:
    plat = detect_os_platform(os_platform)
    args = [str(vscode_cmd), "--new-window", str(project_dir)]
    if task_file is not None and str(task_file).strip():
        args.append(str(task_file))
    if plat == "win32" and str(vscode_cmd).lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/c", *args]
    return args


def launch_vscode(
    vscode_cmd: str,
    project_dir: Path | str,
    task_file: Path | str | None = None,
    os_platform: str | None = None,
    popen_fn: Callable[..., Any] = subprocess.Popen,
) -> tuple[bool, str]:
    if not str(vscode_cmd or "").strip():
        return False, "Исполняемый файл VS Code не найден."
    cmd = build_vscode_launch_command(vscode_cmd, project_dir, task_file, os_platform=os_platform)
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "shell": False,
    }
    if detect_os_platform(os_platform) == "win32":
        kwargs.update(subprocess_no_window_kwargs())
    else:
        kwargs["start_new_session"] = True
    try:
        popen_fn(cmd, **kwargs)
        return True, "VS Code запущен."
    except Exception as exc:
        logger.warning("Failed to launch VS Code (%s): %s", cmd, exc)
        return False, f"Не удалось запустить VS Code: {exc}"


def list_vscode_extensions(
    vscode_cmd: str,
    os_platform: str | None = None,
    run_fn: Callable[..., Any] = subprocess.run,
    timeout: float = 8.0,
) -> list[str]:
    if not str(vscode_cmd or "").strip():
        return []
    plat = detect_os_platform(os_platform)
    cmd = [str(vscode_cmd), "--list-extensions"]
    if plat == "win32" and str(vscode_cmd).lower().endswith((".cmd", ".bat")):
        cmd = ["cmd.exe", "/c", *cmd]
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": float(timeout),
        "shell": False,
    }
    if plat == "win32":
        kwargs.update(subprocess_no_window_kwargs())
    try:
        proc = run_fn(cmd, **kwargs)
        if getattr(proc, "returncode", 1) != 0:
            return []
        raw = str(getattr(proc, "stdout", "") or "")
        return [line.strip().lower() for line in raw.splitlines() if line.strip()]
    except Exception as exc:
        logger.debug("Listing VS Code extensions skipped: %s", exc)
        return []


def _try_qt_clipboard(text: str) -> bool:
    try:
        from PyQt6.QtCore import QThread
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return False
        if QThread.currentThread() != app.thread():
            return False
        cb = app.clipboard()
        if cb is None:
            return False
        cb.setText(str(text))
        return True
    except Exception as exc:
        logger.debug("Qt clipboard write skipped: %s", exc)
        return False


def _build_windows_clipboard_ps_script() -> str:
    return (
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
        "$text = [Console]::In.ReadToEnd(); "
        "Set-Clipboard -Value $text"
    )


def copy_text_to_clipboard(
    text: str,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    qt_clipboard_fn: Callable[[str], bool] | None = None,
) -> tuple[bool, str]:
    payload = str(text or "")
    qt_fn = qt_clipboard_fn if qt_clipboard_fn is not None else _try_qt_clipboard
    try:
        if qt_fn(payload):
            return True, "qt_clipboard"
    except Exception as exc:
        logger.debug("Qt clipboard callback failed: %s", exc)

    plat = detect_os_platform(os_platform)
    if plat == "win32":
        ps_bin = which_fn("powershell.exe") or which_fn("powershell") or which_fn("pwsh")
        if not ps_bin:
            return False, "PowerShell для копирования в буфер обмена не найден."
        script = _build_windows_clipboard_ps_script()
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        cmd = [ps_bin, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        try:
            proc = run_fn(
                cmd,
                input=payload.encode("utf-8"),
                capture_output=True,
                timeout=6.0,
                shell=False,
                **subprocess_no_window_kwargs(),
            )
            if getattr(proc, "returncode", 1) == 0:
                return True, "powershell_set_clipboard"
            return False, f"PowerShell Set-Clipboard вернул код {getattr(proc, 'returncode', 1)}."
        except Exception as exc:
            return False, f"Ошибка копирования через PowerShell: {exc}"

    session_type = detect_linux_session_type(env=env)
    candidates: list[tuple[str, list[str]]] = []
    if session_type == "wayland":
        candidates.append(("wl-copy", ["wl-copy"]))
    candidates.extend([
        ("xclip", ["xclip", "-selection", "clipboard"]),
        ("xsel", ["xsel", "--clipboard", "--input"]),
    ])
    if session_type != "wayland":
        candidates.append(("wl-copy", ["wl-copy"]))

    for bin_name, base_cmd in candidates:
        resolved = which_fn(bin_name)
        if not resolved:
            continue
        cmd = [resolved, *base_cmd[1:]]
        try:
            proc = run_fn(
                cmd,
                input=payload.encode("utf-8"),
                capture_output=True,
                timeout=4.0,
                shell=False,
            )
            if getattr(proc, "returncode", 1) == 0:
                return True, bin_name
        except Exception as exc:
            logger.debug("Clipboard tool %s failed: %s", bin_name, exc)

    return False, "Не найдена доступная утилита буфера обмена (Qt / wl-copy / xclip / xsel)."


def get_vscode_user_dir(
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home_dir: Path | None = None,
) -> Path:
    plat = detect_os_platform(os_platform)
    environ = env if env is not None else os.environ
    home = home_dir if home_dir is not None else Path.home()
    if plat == "win32":
        appdata = str(environ.get("APPDATA", "") or "").strip()
        if appdata:
            return Path(appdata) / "Code" / "User"
        return home / "AppData" / "Roaming" / "Code" / "User"
    if plat == "darwin":
        return home / "Library" / "Application Support" / "Code" / "User"
    return home / ".config" / "Code" / "User"


def _parse_jsonc_safe(raw_text: str) -> dict[str, Any]:
    cleaned = _JSONC_BLOCK_COMMENT_RE.sub("", str(raw_text or ""))
    cleaned = _JSONC_LINE_COMMENT_RE.sub(r"\1", cleaned)
    cleaned = _JSONC_TRAILING_COMMA_RE.sub(r"\1", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _uri_matches_path_or_parent(raw_uri: str, target_path: Path) -> bool:
    val = str(raw_uri or "").strip()
    if not val:
        return False
    low = val.lower()
    if low.startswith("file:///"):
        norm_uri = val[7:]
        if len(norm_uri) >= 3 and norm_uri[0] == "/" and norm_uri[2] == ":":
            norm_uri = norm_uri[1:]
    else:
        norm_uri = val
    norm_uri = norm_uri.replace("\\", "/").rstrip("/").lower()
    target_norm = str(target_path).replace("\\", "/").rstrip("/").lower()
    if not norm_uri or not target_norm:
        return False
    return target_norm == norm_uri or target_norm.startswith(f"{norm_uri}/")


def inspect_vscode_workspace_trust(
    projects_root: Path | str,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    root_path = Path(os.path.expanduser(str(projects_root))).resolve()
    user_dir = get_vscode_user_dir(os_platform=os_platform, env=env, home_dir=home_dir)
    result: dict[str, Any] = {
        "user_dir": str(user_dir),
        "user_dir_exists": user_dir.is_dir(),
        "trust_enabled": True,
        "parent_folder_trusted": False,
        "needs_manual_parent_trust": True,
        "projects_root": str(root_path),
        "detail": "",
    }
    if not user_dir.is_dir():
        result["detail"] = "Каталог настроек VS Code не найден; при первом открытии может потребоваться Workspace Trust."
        return result

    settings_path = user_dir / "settings.json"
    if settings_path.is_file():
        try:
            settings_data = _parse_jsonc_safe(settings_path.read_text(encoding="utf-8", errors="ignore"))
            if "security.workspace.trust.enabled" in settings_data:
                result["trust_enabled"] = bool(settings_data.get("security.workspace.trust.enabled"))
        except Exception as exc:
            logger.debug("Read-only settings.json trust inspection failed: %s", exc)

    if not result["trust_enabled"]:
        result["parent_folder_trusted"] = True
        result["needs_manual_parent_trust"] = False
        result["detail"] = "В VS Code глобально отключён security.workspace.trust.enabled."
        return result

    trusted_uris: list[str] = []
    storage_json = user_dir / "globalStorage" / "storage.json"
    if storage_json.is_file():
        try:
            raw_storage = storage_json.read_text(encoding="utf-8", errors="ignore")
            data = json.loads(raw_storage)
            if isinstance(data, dict):
                wt = data.get("workspaceTrust") or data.get("content.workspaceTrust")
                if isinstance(wt, dict):
                    for item in wt.get("uriTrustInfo", []) or []:
                        if isinstance(item, dict) and item.get("trusted") and item.get("uri"):
                            trusted_uris.append(str(item["uri"]))
        except Exception as exc:
            logger.debug("Read-only storage.json trust inspection failed: %s", exc)

    vscdb = user_dir / "globalStorage" / "state.vscdb"
    if vscdb.is_file():
        conn = None
        try:
            conn = sqlite3.connect(f"file:{vscdb}?mode=ro", uri=True)
            rows = conn.execute(
                "SELECT key, value FROM ItemTable WHERE lower(key) LIKE '%workspacetrust%'"
            ).fetchall()
            for _, val in rows:
                try:
                    parsed = json.loads(val) if isinstance(val, (str, bytes)) else None
                except Exception:
                    parsed = None
                if isinstance(parsed, dict):
                    for item in parsed.get("uriTrustInfo", []) or []:
                        if isinstance(item, dict) and item.get("trusted") and item.get("uri"):
                            trusted_uris.append(str(item["uri"]))
        except Exception as exc:
            logger.debug("Read-only state.vscdb trust inspection failed: %s", exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    matched = any(_uri_matches_path_or_parent(uri, root_path) for uri in trusted_uris)
    result["parent_folder_trusted"] = matched
    result["needs_manual_parent_trust"] = not matched
    if matched:
        result["detail"] = f"Родительская папка {root_path} уже найдена среди доверенных папок VS Code."
    else:
        result["detail"] = (
            f"Добавь {root_path} один раз в VS Code (Workspaces: Manage Workspace Trust -> Add Folder), "
            "чтобы новые проекты открывались без диалога доверия."
        )
    return result


def _title_looks_like_trust_dialog(title: str) -> bool:
    low = str(title or "").lower()
    return any(marker in low for marker in _TRUST_TITLE_MARKERS)


def _format_sendkeys_hotkey(hotkey: str) -> str:
    raw = str(hotkey or "").strip().lower()
    if not raw:
        return ""
    tokens = [t.strip() for t in raw.split("+") if t.strip()]
    if not tokens:
        return ""
    prefix = ""
    key = ""
    for tok in tokens:
        if tok in ("ctrl", "control"):
            prefix += "^"
        elif tok == "shift":
            prefix += "+"
        elif tok == "alt":
            prefix += "%"
        else:
            key = tok
    if not key:
        return ""
    special = {
        "enter": "{ENTER}",
        "return": "{ENTER}",
        "tab": "{TAB}",
        "esc": "{ESC}",
        "escape": "{ESC}",
        "space": " ",
    }
    mapped = special.get(key, f"{{{key.upper()}}}" if len(key) > 1 else key)
    return f"{prefix}{mapped}"


def automate_vscode_paste(
    project_name: str,
    focus_hotkey: str = "",
    auto_submit: bool = False,
    auto_accept_trust: bool = False,
    trust_wait_sec: float = 1.5,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[str, str]:
    plat = detect_os_platform(os_platform)
    clean_hotkey = str(focus_hotkey or "").strip()

    if plat == "linux":
        session_type = detect_linux_session_type(env=env)
        if session_type == "wayland":
            return "clipboard_ready", "Wayland-сессия: авто-вставка xdotool пропущена, команда скопирована в буфер обмена."
        xdotool_bin = which_fn("xdotool")
        if not xdotool_bin:
            return "clipboard_ready", "Утилита xdotool не найдена, команда скопирована в буфер обмена."

        try:
            search_proc = run_fn(
                [xdotool_bin, "search", "--name", str(project_name)],
                capture_output=True,
                text=True,
                timeout=4.0,
                shell=False,
            )
            wids = [w.strip() for w in str(getattr(search_proc, "stdout", "") or "").splitlines() if w.strip()]
            if not wids:
                return "clipboard_ready", "Окно VS Code с папкой проекта не найдено для авто-вставки; команда в буфере обмена."

            wid = wids[-1]
            title_proc = run_fn(
                [xdotool_bin, "getwindowname", wid],
                capture_output=True,
                text=True,
                timeout=3.0,
                shell=False,
            )
            win_title = str(getattr(title_proc, "stdout", "") or "").strip()
            if _title_looks_like_trust_dialog(win_title):
                if not auto_accept_trust:
                    return "needs_trust", "Обнаружен диалог Workspace Trust в VS Code; подтверди доверие к папке и вставь команду из буфера."
                run_fn([xdotool_bin, "windowactivate", "--sync", wid], capture_output=True, timeout=3.0, shell=False)
                run_fn([xdotool_bin, "key", "--clearmodifiers", "Return"], capture_output=True, timeout=3.0, shell=False)
                sleep_fn(max(0.1, float(trust_wait_sec)))

            if not clean_hotkey:
                return "clipboard_ready", "Окно VS Code открыто, команда в буфере обмена (для авто-вставки задай antigravity_focus_hotkey)."

            run_fn([xdotool_bin, "windowactivate", "--sync", wid], capture_output=True, timeout=3.0, shell=False)
            sleep_fn(0.25)
            run_fn([xdotool_bin, "key", "--clearmodifiers", clean_hotkey], capture_output=True, timeout=3.0, shell=False)
            sleep_fn(0.3)
            run_fn([xdotool_bin, "key", "--clearmodifiers", "ctrl+v"], capture_output=True, timeout=3.0, shell=False)
            if auto_submit:
                sleep_fn(0.15)
                run_fn([xdotool_bin, "key", "--clearmodifiers", "Return"], capture_output=True, timeout=3.0, shell=False)
                return "submitted", "Команда вставлена и отправлена в панель агента через X11/xdotool."
            return "clipboard_ready", "Команда вставлена в VS Code (auto_submit выключен, ждёт ручной отправки)."
        except Exception as exc:
            logger.debug("X11 automation fallback to clipboard_ready: %s", exc)
            return "clipboard_ready", f"Авто-вставка не удалась ({exc}); команда осталась в буфере обмена."

    if plat == "win32":
        if not clean_hotkey:
            return "clipboard_ready", "VS Code открыт, команда в буфере обмена (задай antigravity_focus_hotkey для авто-вставки)."
        ps_bin = which_fn("powershell.exe") or which_fn("powershell") or which_fn("pwsh")
        if not ps_bin:
            return "clipboard_ready", "PowerShell не найден для авто-вставки; команда в буфере обмена."
        sk_hotkey = _format_sendkeys_hotkey(clean_hotkey)
        if not sk_hotkey:
            return "clipboard_ready", "Некорректный формат antigravity_focus_hotkey; команда в буфере обмена."

        safe_title = str(project_name).replace("'", "''")
        submit_line = "$ws.SendKeys('{ENTER}'); Write-Output 'SUBMITTED'" if auto_submit else "Write-Output 'PASTED'"
        ps_script = (
            "$ws = New-Object -ComObject WScript.Shell; "
            f"$ok = $ws.AppActivate('{safe_title}'); "
            "if (-not $ok) { Write-Output 'NOT_FOCUSED'; exit 0 }; "
            "Start-Sleep -Milliseconds 250; "
            f"$ws.SendKeys('{sk_hotkey}'); "
            "Start-Sleep -Milliseconds 300; "
            "$ws.SendKeys('^v'); "
            "Start-Sleep -Milliseconds 150; "
            f"{submit_line}"
        )
        encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
        try:
            proc = run_fn(
                [ps_bin, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                capture_output=True,
                text=True,
                timeout=8.0,
                shell=False,
                **subprocess_no_window_kwargs(),
            )
            out = str(getattr(proc, "stdout", "") or "").strip().upper()
            if "SUBMITTED" in out and auto_submit:
                return "submitted", "Команда вставлена и отправлена в окно VS Code (Windows)."
            if "PASTED" in out:
                return "clipboard_ready", "Команда вставлена в VS Code (auto_submit выключен)."
            return "clipboard_ready", "Не удалось надёжно подтвердить фокус окна VS Code; команда в буфере обмена."
        except Exception as exc:
            logger.debug("Windows automation fallback to clipboard_ready: %s", exc)
            return "clipboard_ready", f"Авто-вставка Windows пропущена ({exc}); команда в буфере обмена."

    return "clipboard_ready", "VS Code открыт, команда скопирована в буфер обмена."
