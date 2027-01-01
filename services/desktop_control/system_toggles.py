import atexit
import ctypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Mapping

from core.logger import get_logger
from core.utils.platform_utils import subprocess_no_window_kwargs
from services.agent_adapters.platform_helpers import (
    detect_linux_session_type,
    detect_os_platform,
)
from services.desktop_control.models import (
    DesktopActionResult,
    RiskLevel,
    load_desktop_control_config,
)

logger = get_logger("desktop_control.system_toggles")

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002

_VK_MEDIA_NEXT_TRACK = 0xB0
_VK_MEDIA_PREV_TRACK = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3
_KEYEVENTF_KEYUP = 0x0002

_WPCTL_SINK_RE = re.compile(r"^\s*[│| ]*\s*(\*)?\s*(\d+)\.\s+(.+?)(?:\s+\[vol:.*)?$")


def _run_tool(
    cmd: list[str],
    plat: str,
    run_fn: Callable[..., Any] = subprocess.run,
    timeout: float = 4.0,
) -> tuple[int, str, str]:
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
        return (
            int(getattr(proc, "returncode", 1)),
            str(getattr(proc, "stdout", "") or ""),
            str(getattr(proc, "stderr", "") or ""),
        )
    except Exception as exc:
        return 1, "", str(exc)


def _find_xrandr_primary_output(
    xrandr_bin: str,
    run_fn: Callable[..., Any],
) -> tuple[str, float | None]:
    rc, out, _ = _run_tool([xrandr_bin, "--verbose"], "linux", run_fn=run_fn)
    if rc != 0:
        return "", None
    current_out = ""
    primary_out = ""
    first_connected = ""
    brightness_map: dict[str, float] = {}
    for line in out.splitlines():
        if " connected" in line:
            name = line.split()[0].strip()
            current_out = name
            if not first_connected:
                first_connected = name
            if " primary " in line:
                primary_out = name
        elif current_out and "Brightness:" in line:
            try:
                val = float(line.split("Brightness:", 1)[1].strip())
                brightness_map[current_out] = val
            except ValueError:
                pass
    chosen = primary_out or first_connected
    return chosen, brightness_map.get(chosen)


def get_brightness(
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    if plat == "win32":
        ps_bin = which_fn("powershell.exe") or which_fn("powershell") or which_fn("pwsh")
        if not ps_bin:
            return DesktopActionResult(
                ok=False,
                action="brightness_get",
                risk_level=RiskLevel.GREEN,
                summary="PowerShell не найден — не могу запросить яркость экрана.",
                os_platform=plat,
                status="unavailable",
            )
        cmd = [
            ps_bin,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness",
        ]
        rc, out, _ = _run_tool(cmd, plat, run_fn=run_fn)
        cleaned = out.strip()
        if rc == 0 and cleaned.isdigit():
            pct = max(0, min(100, int(cleaned)))
            return DesktopActionResult(
                ok=True,
                action="brightness_get",
                risk_level=RiskLevel.GREEN,
                summary=f"Текущая яркость экрана: {pct}%.",
                details={"percent": pct, "backend": "wmi"},
                os_platform=plat,
                status="done",
                speak_text=f"Яркость экрана сейчас {pct} процентов.",
            )
        return DesktopActionResult(
            ok=False,
            action="brightness_get",
            risk_level=RiskLevel.GREEN,
            summary="Этот монитор не поддерживает управление яркостью через WMI (часто бывает на внешних мониторах без DDC/CI).",
            os_platform=plat,
            status="unavailable",
            speak_text="Этот монитор не поддерживает программное управление яркостью.",
        )

    bctl = which_fn("brightnessctl")
    if bctl:
        rc1, cur_out, _ = _run_tool([bctl, "get"], plat, run_fn=run_fn)
        rc2, max_out, _ = _run_tool([bctl, "max"], plat, run_fn=run_fn)
        if rc1 == 0 and rc2 == 0 and cur_out.strip().isdigit() and max_out.strip().isdigit():
            max_v = int(max_out.strip())
            if max_v > 0:
                pct = max(0, min(100, round(int(cur_out.strip()) * 100.0 / max_v)))
                return DesktopActionResult(
                    ok=True,
                    action="brightness_get",
                    risk_level=RiskLevel.GREEN,
                    summary=f"Текущая яркость экрана: {pct}%.",
                    details={"percent": pct, "backend": "brightnessctl"},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Яркость экрана сейчас {pct} процентов.",
                )

    session = detect_linux_session_type(env=env if env is not None else os.environ)
    xrandr_bin = which_fn("xrandr") if session == "x11" else None
    if xrandr_bin:
        out_name, cur_b = _find_xrandr_primary_output(xrandr_bin, run_fn)
        if out_name and cur_b is not None:
            pct = max(20, min(100, round(cur_b * 100.0)))
            return DesktopActionResult(
                ok=True,
                action="brightness_get",
                risk_level=RiskLevel.GREEN,
                summary=f"Текущая программная яркость ({out_name}): {pct}%.",
                details={"percent": pct, "backend": "xrandr", "output": out_name},
                os_platform=plat,
                status="done",
                speak_text=f"Яркость экрана сейчас {pct} процентов.",
            )

    return DesktopActionResult(
        ok=False,
        action="brightness_get",
        risk_level=RiskLevel.GREEN,
        summary="Управление яркостью недоступно (нет brightnessctl или внешний монитор не поддерживает DDC/backlight).",
        os_platform=plat,
        status="unavailable",
        speak_text="На этом экране недоступно управление яркостью.",
    )


def set_brightness(
    percent: int,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    pct = max(10, min(100, int(percent)))

    if plat == "win32":
        ps_bin = which_fn("powershell.exe") or which_fn("powershell") or which_fn("pwsh")
        if not ps_bin:
            return DesktopActionResult(
                ok=False,
                action="brightness_set",
                risk_level=RiskLevel.YELLOW,
                summary="PowerShell не найден — не могу изменить яркость.",
                os_platform=plat,
                status="unavailable",
            )
        cmd = [
            ps_bin,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, {pct})",
        ]
        rc, _, _ = _run_tool(cmd, plat, run_fn=run_fn)
        if rc == 0:
            return DesktopActionResult(
                ok=True,
                action="brightness_set",
                risk_level=RiskLevel.YELLOW,
                summary=f"Установила яркость экрана на {pct}%.",
                details={"percent": pct, "backend": "wmi"},
                os_platform=plat,
                status="done",
                speak_text=f"Поставила яркость экрана на {pct} процентов.",
            )
        return DesktopActionResult(
            ok=False,
            action="brightness_set",
            risk_level=RiskLevel.YELLOW,
            summary="Этот монитор не поддерживает изменение яркости через WMI (внешний дисплей без DDC).",
            os_platform=plat,
            status="unavailable",
            speak_text="Не могу поменять яркость на этом мониторе.",
        )

    bctl = which_fn("brightnessctl")
    if bctl:
        rc, _, _ = _run_tool([bctl, "set", f"{pct}%"], plat, run_fn=run_fn)
        if rc == 0:
            return DesktopActionResult(
                ok=True,
                action="brightness_set",
                risk_level=RiskLevel.YELLOW,
                summary=f"Установила яркость экрана на {pct}%.",
                details={"percent": pct, "backend": "brightnessctl"},
                os_platform=plat,
                status="done",
                speak_text=f"Яркость экрана {pct} процентов.",
            )

    session = detect_linux_session_type(env=env if env is not None else os.environ)
    xrandr_bin = which_fn("xrandr") if session == "x11" else None
    if xrandr_bin:
        out_name, _ = _find_xrandr_primary_output(xrandr_bin, run_fn)
        if out_name:
            ratio = max(0.2, min(1.0, pct / 100.0))
            rc, _, _ = _run_tool([xrandr_bin, "--output", out_name, "--brightness", f"{ratio:.2f}"], plat, run_fn=run_fn)
            if rc == 0:
                return DesktopActionResult(
                    ok=True,
                    action="brightness_set",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Установила программную яркость ({out_name}) на {pct}%.",
                    details={"percent": pct, "backend": "xrandr", "output": out_name},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Яркость экрана {pct} процентов.",
                )

    return DesktopActionResult(
        ok=False,
        action="brightness_set",
        risk_level=RiskLevel.YELLOW,
        summary="Не удалось изменить яркость: установи brightnessctl (или на этом мониторе нет поддержки подсветки).",
        os_platform=plat,
        status="unavailable",
        speak_text="На этом экране недоступно изменение яркости.",
    )


def adjust_brightness(
    delta: int,
    os_platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
) -> DesktopActionResult:
    cur = get_brightness(os_platform=os_platform, env=env, which_fn=which_fn, run_fn=run_fn)
    if not cur.ok:
        return cur
    target = max(10, min(100, int(cur.details.get("percent", 70)) + int(delta)))
    return set_brightness(target, os_platform=os_platform, env=env, which_fn=which_fn, run_fn=run_fn)


def _parse_wpctl_sinks(wpctl_out: str) -> list[dict[str, Any]]:
    sinks: list[dict[str, Any]] = []
    in_sinks = False
    for raw_line in wpctl_out.splitlines():
        low = raw_line.lower()
        if "sinks:" in low and "sources" not in low:
            in_sinks = True
            continue
        if in_sinks:
            if "sources:" in low or "filters:" in low or "streams:" in low or "video" in low:
                break
            match = _WPCTL_SINK_RE.match(raw_line)
            if match:
                sinks.append(
                    {
                        "id": match.group(2),
                        "name": match.group(3).strip(),
                        "default": bool(match.group(1)),
                        "backend": "wpctl",
                    }
                )
    return sinks


def _parse_pactl_sinks(pactl_out: str, default_name: str = "") -> list[dict[str, Any]]:
    sinks: list[dict[str, Any]] = []
    for line in pactl_out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        sid = parts[0].strip()
        sname = parts[1].strip()
        if not sname:
            continue
        sinks.append(
            {
                "id": sid,
                "name": sname,
                "default": bool(default_name and sname == default_name),
                "backend": "pactl",
            }
        )
    return sinks


def list_audio_outputs(
    os_platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    if plat == "win32":
        ps_bin = which_fn("powershell.exe") or which_fn("powershell") or which_fn("pwsh")
        if ps_bin:
            rc, out, _ = _run_tool(
                [ps_bin, "-NoProfile", "-NonInteractive", "-Command", "Get-AudioDevice -List | Where-Object {$_.Type -eq 'Playback'} | ForEach-Object { \"$($_.ID)\t$($_.Name)\t$($_.Default)\" }"],
                plat,
                run_fn=run_fn,
            )
            if rc == 0 and out.strip():
                devices = []
                lines = ["Доступные устройства вывода звука:"]
                for row in out.splitlines():
                    parts = row.split("\t")
                    if len(parts) >= 2:
                        is_def = len(parts) >= 3 and parts[2].strip().lower() == "true"
                        devices.append({"id": parts[0].strip(), "name": parts[1].strip(), "default": is_def, "backend": "audiodevicecmdlets"})
                        mark = " (активно)" if is_def else ""
                        lines.append(f"• {parts[1].strip()}{mark}")
                return DesktopActionResult(
                    ok=True,
                    action="audio_list",
                    risk_level=RiskLevel.GREEN,
                    summary="\n".join(lines),
                    details={"devices": devices},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Нашла устройств вывода: {len(devices)}.",
                )
        return DesktopActionResult(
            ok=False,
            action="audio_list",
            risk_level=RiskLevel.GREEN,
            summary=(
                "На Windows для переключения аудиовыхода установи SoundVolumeView, nircmd "
                "или PowerShell-модуль AudioDeviceCmdlets."
            ),
            os_platform=plat,
            status="unavailable",
            speak_text="На Windows не установлен инструмент для переключения аудиоустройств.",
        )

    wpctl = which_fn("wpctl")
    if wpctl:
        rc, out, _ = _run_tool([wpctl, "status"], plat, run_fn=run_fn)
        if rc == 0:
            sinks = _parse_wpctl_sinks(out)
            if sinks:
                lines = ["Доступные устройства вывода звука (PipeWire):"]
                for s in sinks:
                    mark = " (активно)" if s["default"] else ""
                    lines.append(f"• [{s['id']}] {s['name']}{mark}")
                return DesktopActionResult(
                    ok=True,
                    action="audio_list",
                    risk_level=RiskLevel.GREEN,
                    summary="\n".join(lines),
                    details={"devices": sinks},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Нашла {len(sinks)} устройств вывода звука.",
                )

    pactl = which_fn("pactl")
    if pactl:
        _, def_out, _ = _run_tool([pactl, "get-default-sink"], plat, run_fn=run_fn)
        rc, out, _ = _run_tool([pactl, "list", "short", "sinks"], plat, run_fn=run_fn)
        if rc == 0:
            sinks = _parse_pactl_sinks(out, default_name=def_out.strip())
            if sinks:
                lines = ["Доступные устройства вывода звука (PulseAudio):"]
                for s in sinks:
                    mark = " (активно)" if s["default"] else ""
                    lines.append(f"• [{s['id']}] {s['name']}{mark}")
                return DesktopActionResult(
                    ok=True,
                    action="audio_list",
                    risk_level=RiskLevel.GREEN,
                    summary="\n".join(lines),
                    details={"devices": sinks},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Нашла {len(sinks)} устройств вывода звука.",
                )

    return DesktopActionResult(
        ok=False,
        action="audio_list",
        risk_level=RiskLevel.GREEN,
        summary="Не найдены утилиты wpctl или pactl для управления устройствами вывода.",
        os_platform=plat,
        status="unavailable",
        speak_text="На компьютере не найдены утилиты управления звуком.",
    )


def switch_audio_output(
    target: str,
    config_path: str | Path | None = None,
    os_platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    cfg = load_desktop_control_config(config_path)
    aliases_map = cfg.get("audio_device_aliases") or {}
    target_key = str(target or "").strip().lower()
    patterns = [str(p).lower() for p in (aliases_map.get(target_key) or [target_key]) if str(p).strip()]
    label = "наушники" if target_key == "headphones" else ("колонки" if target_key == "speakers" else target)

    if plat == "win32":
        svv = which_fn("SoundVolumeView.exe") or which_fn("SoundVolumeView")
        if svv:
            for pat in patterns:
                rc, _, _ = _run_tool([svv, "/SetDefault", pat, "all"], plat, run_fn=run_fn)
                if rc == 0:
                    return DesktopActionResult(
                        ok=True,
                        action="audio_switch",
                        risk_level=RiskLevel.YELLOW,
                        summary=f"Переключила вывод звука на {label}.",
                        details={"target": target_key, "backend": "SoundVolumeView"},
                        os_platform=plat,
                        status="done",
                        speak_text=f"Переключила звук на {label}.",
                    )
        nircmd = which_fn("nircmd.exe") or which_fn("nircmd")
        if nircmd:
            for pat in patterns:
                rc, _, _ = _run_tool([nircmd, "setdefaultsounddevice", pat], plat, run_fn=run_fn)
                if rc == 0:
                    return DesktopActionResult(
                        ok=True,
                        action="audio_switch",
                        risk_level=RiskLevel.YELLOW,
                        summary=f"Переключила вывод звука на {label}.",
                        details={"target": target_key, "backend": "nircmd"},
                        os_platform=plat,
                        status="done",
                        speak_text=f"Переключила звук на {label}.",
                    )
        listed = list_audio_outputs(os_platform=plat, which_fn=which_fn, run_fn=run_fn)
        if listed.ok:
            ps_bin = which_fn("powershell.exe") or which_fn("powershell") or which_fn("pwsh")
            for dev in listed.details.get("devices") or []:
                if any(pat in dev["name"].lower() for pat in patterns):
                    rc, _, _ = _run_tool(
                        [ps_bin, "-NoProfile", "-NonInteractive", "-Command", f"Set-AudioDevice -ID '{dev['id']}'"],
                        plat,
                        run_fn=run_fn,
                    )
                    if rc == 0:
                        return DesktopActionResult(
                            ok=True,
                            action="audio_switch",
                            risk_level=RiskLevel.YELLOW,
                            summary=f"Переключила вывод звука на {dev['name']}.",
                            details={"device": dev},
                            os_platform=plat,
                            status="done",
                            speak_text=f"Переключила звук на {label}.",
                        )
        return DesktopActionResult(
            ok=False,
            action="audio_switch",
            risk_level=RiskLevel.YELLOW,
            summary=(
                "На Windows для переключения аудиовыхода установи SoundVolumeView, nircmd "
                "или PowerShell-модуль AudioDeviceCmdlets."
            ),
            os_platform=plat,
            status="unavailable",
            speak_text="На Windows не установлен помощник переключения аудиовыхода.",
        )

    listed = list_audio_outputs(os_platform=plat, which_fn=which_fn, run_fn=run_fn)
    if not listed.ok:
        return DesktopActionResult(
            ok=False,
            action="audio_switch",
            risk_level=RiskLevel.YELLOW,
            summary=listed.summary,
            os_platform=plat,
            status=listed.status,
            speak_text=listed.speak_text,
        )

    devices = listed.details.get("devices") or []
    matched = None
    for dev in devices:
        dev_low = str(dev.get("name", "")).lower()
        if any(pat in dev_low for pat in patterns):
            matched = dev
            break

    if matched is None:
        avail = ", ".join(d["name"] for d in devices[:6])
        return DesktopActionResult(
            ok=False,
            action="audio_switch",
            risk_level=RiskLevel.YELLOW,
            summary=(
                f"Не нашла аудиоустройство для «{label}». Доступны: {avail}. "
                "Подстроки поиска можно настроить в data/desktop_control_config.json."
            ),
            details={"devices": devices, "target": target_key},
            os_platform=plat,
            status="error",
            speak_text=f"Не нашла устройство для {label}.",
        )

    if matched.get("backend") == "wpctl":
        wpctl = which_fn("wpctl")
        rc, _, err = _run_tool([wpctl, "set-default", str(matched["id"])], plat, run_fn=run_fn)
        if rc == 0:
            return DesktopActionResult(
                ok=True,
                action="audio_switch",
                risk_level=RiskLevel.YELLOW,
                summary=f"Переключила звук на {matched['name']}.",
                details={"device": matched},
                os_platform=plat,
                status="done",
                speak_text=f"Переключила звук на {label}.",
            )
        return DesktopActionResult(
            ok=False,
            action="audio_switch",
            risk_level=RiskLevel.YELLOW,
            summary=f"Не удалось переключить устройство через wpctl: {err}",
            os_platform=plat,
            status="error",
        )

    pactl = which_fn("pactl")
    if not pactl:
        return DesktopActionResult(
            ok=False,
            action="audio_switch",
            risk_level=RiskLevel.YELLOW,
            summary="Утилита pactl недоступна.",
            os_platform=plat,
            status="unavailable",
        )

    rc, _, err = _run_tool([pactl, "set-default-sink", str(matched["name"])], plat, run_fn=run_fn)
    if rc != 0:
        return DesktopActionResult(
            ok=False,
            action="audio_switch",
            risk_level=RiskLevel.YELLOW,
            summary=f"Не удалось переключить вывод через pactl: {err}",
            os_platform=plat,
            status="error",
        )

    moved_inputs = 0
    rc_in, in_out, _ = _run_tool([pactl, "list", "short", "sink-inputs"], plat, run_fn=run_fn)
    if rc_in == 0:
        for line in in_out.splitlines():
            parts = line.split("\t")
            if parts and parts[0].strip().isdigit():
                rc_mv, _, _ = _run_tool(
                    [pactl, "move-sink-input", parts[0].strip(), str(matched["name"])],
                    plat,
                    run_fn=run_fn,
                )
                if rc_mv == 0:
                    moved_inputs += 1

    return DesktopActionResult(
        ok=True,
        action="audio_switch",
        risk_level=RiskLevel.YELLOW,
        summary=f"Переключила вывод звука на {matched['name']} (перенесено потоков: {moved_inputs}).",
        details={"device": matched, "moved_inputs": moved_inputs},
        os_platform=plat,
        status="done",
        speak_text=f"Переключила звук на {label}.",
    )


def set_mic_mute(
    muted: bool | None = True,
    os_platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    mode_word = "выключен" if muted is True else ("включён" if muted is False else "переключён")

    if plat == "win32":
        svv = which_fn("SoundVolumeView.exe") or which_fn("SoundVolumeView")
        if svv:
            flag = "/Mute" if muted is True else ("/Unmute" if muted is False else "/Switch")
            rc, _, _ = _run_tool([svv, flag, "DefaultCaptureDevice"], plat, run_fn=run_fn)
            if rc == 0:
                return DesktopActionResult(
                    ok=True,
                    action="mic_mute",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Микрофон {mode_word}.",
                    details={"muted": muted, "backend": "SoundVolumeView"},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Микрофон {mode_word}.",
                )
        nircmd = which_fn("nircmd.exe") or which_fn("nircmd")
        if nircmd:
            val = "1" if muted is True else ("0" if muted is False else "2")
            rc, _, _ = _run_tool([nircmd, "mutesysvolume", val, "default_record"], plat, run_fn=run_fn)
            if rc == 0:
                return DesktopActionResult(
                    ok=True,
                    action="mic_mute",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Микрофон {mode_word}.",
                    details={"muted": muted, "backend": "nircmd"},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Микрофон {mode_word}.",
                )
        return DesktopActionResult(
            ok=False,
            action="mic_mute",
            risk_level=RiskLevel.YELLOW,
            summary="На Windows для управления системным микрофоном установи SoundVolumeView или nircmd.",
            os_platform=plat,
            status="unavailable",
            speak_text="На Windows не установлен инструмент для управления микрофоном.",
        )

    wpctl = which_fn("wpctl")
    if wpctl:
        arg = "1" if muted is True else ("0" if muted is False else "toggle")
        rc, _, _ = _run_tool([wpctl, "set-mute", "@DEFAULT_AUDIO_SOURCE@", arg], plat, run_fn=run_fn)
        if rc == 0:
            return DesktopActionResult(
                ok=True,
                action="mic_mute",
                risk_level=RiskLevel.YELLOW,
                summary=f"Микрофон {mode_word}.",
                details={"muted": muted, "backend": "wpctl"},
                os_platform=plat,
                status="done",
                speak_text=f"Микрофон {mode_word}.",
            )

    pactl = which_fn("pactl")
    if pactl:
        arg = "1" if muted is True else ("0" if muted is False else "toggle")
        rc, _, _ = _run_tool([pactl, "set-source-mute", "@DEFAULT_SOURCE@", arg], plat, run_fn=run_fn)
        if rc == 0:
            return DesktopActionResult(
                ok=True,
                action="mic_mute",
                risk_level=RiskLevel.YELLOW,
                summary=f"Микрофон {mode_word}.",
                details={"muted": muted, "backend": "pactl"},
                os_platform=plat,
                status="done",
                speak_text=f"Микрофон {mode_word}.",
            )

    return DesktopActionResult(
        ok=False,
        action="mic_mute",
        risk_level=RiskLevel.YELLOW,
        summary="Не найдены утилиты wpctl или pactl для управления микрофоном.",
        os_platform=plat,
        status="unavailable",
    )


class _CaffeineController:
    def __init__(self):
        self._lock = threading.Lock()
        self._proc: Any = None
        self._timer: threading.Timer | None = None
        self._active = False
        self._expires_at = 0.0
        self._platform = ""
        self._kernel32_setter: Callable[[int], Any] | None = None

    def start(
        self,
        minutes: int = 120,
        os_platform: str | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        kernel32_setter: Callable[[int], Any] | None = None,
    ) -> DesktopActionResult:
        plat = detect_os_platform(os_platform)
        mins = max(1, min(720, int(minutes)))
        self.stop()

        with self._lock:
            if plat == "win32":
                setter = kernel32_setter
                if setter is None:
                    k32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
                    setter = getattr(k32, "SetThreadExecutionState", None)
                if setter is None:
                    return DesktopActionResult(
                        ok=False,
                        action="caffeine_on",
                        risk_level=RiskLevel.YELLOW,
                        summary="Win32 SetThreadExecutionState недоступен.",
                        os_platform=plat,
                        status="unavailable",
                    )
                res = setter(_ES_CONTINUOUS | _ES_DISPLAY_REQUIRED | _ES_SYSTEM_REQUIRED)
                if res == 0:
                    return DesktopActionResult(
                        ok=False,
                        action="caffeine_on",
                        risk_level=RiskLevel.YELLOW,
                        summary="Не удалось активировать режим кофеина через Win32 API.",
                        os_platform=plat,
                        status="error",
                    )
                self._kernel32_setter = setter
                self._active = True
                self._platform = plat
                self._expires_at = time.time() + mins * 60.0
                self._timer = threading.Timer(mins * 60.0, self.stop)
                self._timer.daemon = True
                self._timer.start()
                return DesktopActionResult(
                    ok=True,
                    action="caffeine_on",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Режим кофеина включён на {mins} мин. — экран не будет гаснуть и ПК не уснёт.",
                    details={"minutes": mins, "backend": "SetThreadExecutionState"},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Включила режим кофеина на {mins} минут.",
                )

            inhibit = which_fn("systemd-inhibit")
            if inhibit:
                cmd = [
                    inhibit,
                    "--what=idle:sleep",
                    "--who=Akira",
                    "--why=Akira caffeine mode",
                    "sleep",
                    str(mins * 60),
                ]
                try:
                    self._proc = popen_fn(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        shell=False,
                    )
                except Exception as exc:
                    return DesktopActionResult(
                        ok=False,
                        action="caffeine_on",
                        risk_level=RiskLevel.YELLOW,
                        summary=f"Не удалось запустить systemd-inhibit: {exc}",
                        os_platform=plat,
                        status="error",
                    )
                self._active = True
                self._platform = plat
                self._expires_at = time.time() + mins * 60.0
                self._timer = threading.Timer(mins * 60.0, self.stop)
                self._timer.daemon = True
                self._timer.start()
                return DesktopActionResult(
                    ok=True,
                    action="caffeine_on",
                    risk_level=RiskLevel.YELLOW,
                    summary=f"Режим кофеина включён на {mins} мин. (systemd-inhibit).",
                    details={"minutes": mins, "backend": "systemd-inhibit"},
                    os_platform=plat,
                    status="done",
                    speak_text=f"Режим кофеина включён на {mins} минут.",
                )

            return DesktopActionResult(
                ok=False,
                action="caffeine_on",
                risk_level=RiskLevel.YELLOW,
                summary="Утилита systemd-inhibit не найдена — режим кофеина недоступен.",
                os_platform=plat,
                status="unavailable",
                speak_text="Режим кофеина недоступен в этой системе.",
            )

    def stop(self) -> DesktopActionResult:
        with self._lock:
            was_active = self._active
            plat = self._platform or detect_os_platform()
            if self._timer is not None:
                try:
                    self._timer.cancel()
                except Exception:
                    pass
                self._timer = None
            if self._proc is not None:
                try:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=1.5)
                    except Exception:
                        self._proc.kill()
                except Exception:
                    pass
                self._proc = None
            if self._kernel32_setter is not None:
                try:
                    self._kernel32_setter(_ES_CONTINUOUS)
                except Exception:
                    pass
                self._kernel32_setter = None
            self._active = False
            self._expires_at = 0.0

        msg = "Режим кофеина выключен — экран снова может гаснуть по расписанию." if was_active else "Режим кофеина уже выключен."
        return DesktopActionResult(
            ok=True,
            action="caffeine_off",
            risk_level=RiskLevel.YELLOW,
            summary=msg,
            details={"was_active": was_active},
            os_platform=plat,
            status="done",
            speak_text=msg,
        )

    def status(self) -> dict[str, Any]:
        with self._lock:
            remaining = max(0, int(self._expires_at - time.time())) if self._active else 0
            return {"active": self._active, "remaining_sec": remaining}


_CAFFEINE = _CaffeineController()
atexit.register(_CAFFEINE.stop)


def start_caffeine(
    minutes: int | None = None,
    config_path: str | Path | None = None,
    os_platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    popen_fn: Callable[..., Any] = subprocess.Popen,
    kernel32_setter: Callable[[int], Any] | None = None,
) -> DesktopActionResult:
    cfg = load_desktop_control_config(config_path)
    mins = int(minutes if minutes is not None else cfg.get("default_caffeine_minutes", 120))
    return _CAFFEINE.start(
        minutes=mins,
        os_platform=os_platform,
        which_fn=which_fn,
        popen_fn=popen_fn,
        kernel32_setter=kernel32_setter,
    )


def stop_caffeine() -> DesktopActionResult:
    return _CAFFEINE.stop()


def get_caffeine_status() -> dict[str, Any]:
    return _CAFFEINE.status()


def media_control(
    command: str,
    os_platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    win_key_sender: Callable[[int], bool] | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    cmd_norm = str(command or "").strip().lower()
    valid_map = {
        "play_pause": ("play-pause", _VK_MEDIA_PLAY_PAUSE, "Переключила паузу/воспроизведение."),
        "next": ("next", _VK_MEDIA_NEXT_TRACK, "Переключила на следующий трек/видео."),
        "previous": ("previous", _VK_MEDIA_PREV_TRACK, "Переключила на предыдущий трек/видео."),
        "status": ("status", 0, ""),
    }
    if cmd_norm not in valid_map:
        return DesktopActionResult(
            ok=False,
            action="media_control",
            risk_level=RiskLevel.YELLOW,
            summary=f"Неизвестная медиа-команда: {command}",
            os_platform=plat,
            status="error",
        )

    pctl_arg, vk_code, done_text = valid_map[cmd_norm]

    if plat == "win32":
        if cmd_norm == "status":
            return DesktopActionResult(
                ok=False,
                action="media_status",
                risk_level=RiskLevel.GREEN,
                summary="Чтение статуса стороннего браузерного медиаплеера на Windows требует активного SMTC-адаптера.",
                os_platform=plat,
                status="unavailable",
            )
        if win_key_sender is not None:
            sent = bool(win_key_sender(vk_code))
        else:
            user32 = getattr(getattr(ctypes, "windll", None), "user32", None)
            if user32 is None:
                sent = False
            else:
                try:
                    user32.keybd_event(vk_code, 0, 0, 0)
                    user32.keybd_event(vk_code, 0, _KEYEVENTF_KEYUP, 0)
                    sent = True
                except Exception:
                    sent = False
        return DesktopActionResult(
            ok=sent,
            action=f"media_{cmd_norm}",
            risk_level=RiskLevel.YELLOW,
            summary=done_text if sent else "Не удалось отправить медиа-клавишу в Windows.",
            details={"vk_code": vk_code},
            os_platform=plat,
            status="done" if sent else "unavailable",
            speak_text=done_text if sent else "Не удалось управлять медиаплеером.",
        )

    pctl = which_fn("playerctl")
    if not pctl:
        return DesktopActionResult(
            ok=False,
            action=f"media_{cmd_norm}",
            risk_level=RiskLevel.YELLOW,
            summary="Утилита playerctl не установлена. Установи её командой: sudo apt install -y playerctl",
            os_platform=plat,
            status="unavailable",
            speak_text="На компьютере не установлен playerctl.",
        )

    if cmd_norm == "status":
        rc_s, st_out, _ = _run_tool([pctl, "status"], plat, run_fn=run_fn)
        if rc_s != 0:
            return DesktopActionResult(
                ok=True,
                action="media_status",
                risk_level=RiskLevel.GREEN,
                summary="Активных медиаплееров сейчас не найдено.",
                os_platform=plat,
                status="done",
                speak_text="Сейчас ничего не воспроизводится.",
            )
        _, meta_out, _ = _run_tool([pctl, "metadata", "--format", "{{artist}} — {{title}}"], plat, run_fn=run_fn)
        status_str = st_out.strip()
        meta_str = meta_out.strip().strip("—").strip()
        msg = f"Плеер ({status_str}): {meta_str}" if meta_str else f"Статус плеера: {status_str}"
        return DesktopActionResult(
            ok=True,
            action="media_status",
            risk_level=RiskLevel.GREEN,
            summary=msg,
            details={"status": status_str, "metadata": meta_str},
            os_platform=plat,
            status="done",
            speak_text=msg,
        )

    rc, _, err = _run_tool([pctl, pctl_arg], plat, run_fn=run_fn)
    if rc == 0:
        return DesktopActionResult(
            ok=True,
            action=f"media_{cmd_norm}",
            risk_level=RiskLevel.YELLOW,
            summary=done_text,
            os_platform=plat,
            status="done",
            speak_text=done_text,
        )
    return DesktopActionResult(
        ok=False,
        action=f"media_{cmd_norm}",
        risk_level=RiskLevel.YELLOW,
        summary=f"Активный медиаплеер не ответил: {err.strip() or 'нет активных плееров'}",
        os_platform=plat,
        status="error",
        speak_text="Активный медиаплеер не найден.",
    )
