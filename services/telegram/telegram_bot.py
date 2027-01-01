import asyncio
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import cv2
import psutil
import websockets
from PyQt6.QtCore import QThread, Qt, pyqtSignal

from core.logger import get_logger

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.append(str(ROOT_DIR))

from core.nlp.command_parser import CommandParser
from core.system.actions import SystemActions
from core.system.git_commit_memory import load_git_commits, scan_git_commits_with_diff
from core.utils.config import (
    DEFAULT_REVOCATION_MESSAGE,
    get_api_key,
    get_hub_base_url,
    get_hub_request_headers,
    get_hub_ws_url,
    get_hw_fingerprint,
    get_user_data_path,
    load_config,
    save_config,
    trigger_access_revoked,
)
from core.utils.text_cleaner import clean_chat_display_text
from core.utils.platform_utils import take_screenshot_pil, open_video_capture, subprocess_no_window_kwargs

logger = get_logger("telegram_bot")

if sys.platform == "win32":
    import core.system.platform_win as _platform_power
else:
    import core.system.platform_linux as _platform_power

_INIT_HUB_BASE = get_hub_base_url()
SERVER_HOST = urlparse(_INIT_HUB_BASE).netloc if _INIT_HUB_BASE else ""
_DEFAULT_SERVER_HOST = SERVER_HOST
DEFAULT_PAIRING_PATH = Path(get_user_data_path("telegram", "pairing_session.json"))
PAIRING_PATH = DEFAULT_PAIRING_PATH
DEFAULT_SYNC_STATE_PATH = Path(get_user_data_path("telegram", "telegram_sync_state.json"))
SYNC_STATE_PATH = DEFAULT_SYNC_STATE_PATH

main_window_instance = None
command_parser_instance = None
active_ws_client = None
pending_token_registration = None
outgoing_queue = None
is_cloud_profile_synced = False
_initial_pull_completed = False
_last_snapshot_push_ts = 0.0
_last_acked_cloud_id = 0


def get_device_uuid() -> str:
    cfg = load_config()
    dev_id = cfg.get("device_uuid")
    if not dev_id:
        dev_id = str(uuid.uuid4())
        cfg["device_uuid"] = dev_id
        save_config(cfg)
    return dev_id


def get_command_parser():
    global command_parser_instance, main_window_instance
    if main_window_instance and getattr(main_window_instance, "command_parser", None):
        return main_window_instance.command_parser
    if command_parser_instance is None:
        command_parser_instance = CommandParser()
    return command_parser_instance


def get_hardware_status() -> str:
    cpu_usage = psutil.cpu_percent(interval=0.3)
    cpu_count = psutil.cpu_count(logical=True)

    ram = psutil.virtual_memory()
    ram_used = ram.used / (1024 ** 3)
    ram_total = ram.total / (1024 ** 3)
    ram_percent = ram.percent

    disks_info = []
    seen_mounts = set()
    skip_fstypes = {"squashfs", "tmpfs", "devtmpfs", "overlay", "proc", "sysfs", "cgroup", "cgroup2", "fuse.portal", "fuse.gvfsd-fuse", "efivarfs", "autofs"}
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        mount = part.mountpoint
        if sys.platform != "win32":
            if part.fstype.lower() in skip_fstypes:
                continue
            if mount == "/boot/efi" or mount.startswith(("/snap", "/run", "/dev", "/sys", "/proc")):
                continue
        if mount in seen_mounts:
            continue
        seen_mounts.add(mount)
        try:
            usage = psutil.disk_usage(mount)
            if usage.total <= 0:
                continue
            free_gb = usage.free / (1024 ** 3)
            total_gb = usage.total / (1024 ** 3)
            if sys.platform == "win32":
                drive_label = part.device.rstrip("\\").rstrip("/").rstrip(":")
            else:
                drive_label = mount
            disks_info.append(
                f"💾 **Диск {drive_label}:** {free_gb:.1f} ГБ свободно из {total_gb:.1f} ГБ ({usage.percent}%)"
            )
        except (PermissionError, OSError):
            continue

    disks_str = "\n".join(disks_info) if disks_info else "**Диски:** Не удалось определить"

    gpu_info = "Недоступно"
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            cmd = [
                nvidia_smi,
                "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ]
            out = subprocess.check_output(cmd, text=True, **subprocess_no_window_kwargs()).strip()
            if out:
                parts = [p.strip() for p in out.split(",")]
                if len(parts) >= 5:
                    gpu_name, temp, util, mem_used, mem_total = parts[0], parts[1], parts[2], parts[3], parts[4]
                    gpu_info = (
                        f"{gpu_name}\n   Температура: {temp}°C | Нагрузка: {util}%\n"
                        f"   VRAM: {int(mem_used)} МБ / {int(mem_total)} МБ"
                    )
        except Exception as e:
            logger.debug("nvidia-smi status query failed: %s", e)

    return (
        f"📊 **Текущий статус ПК:**\n\n"
        f"**Процессор:** {cpu_usage}% ({cpu_count} потоков)\n"
        f"**Оперативная память:** {ram_used:.1f} ГБ / {ram_total:.1f} ГБ ({ram_percent}%)\n"
        f"**Видеокарта:** {gpu_info}\n"
        f"{disks_str}"
    )


def take_screenshot_base64() -> str:
    try:
        shot = take_screenshot_pil()
        buf = io.BytesIO()
        shot.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception as e:
        logger.error("[Screenshot Error]: %s", e)
        return ""


def take_webcam_base64() -> str:
    global main_window_instance
    frame = None

    if main_window_instance and getattr(main_window_instance, "vision_thread", None):
        if main_window_instance.vision_thread.isRunning():
            frame = main_window_instance.vision_thread.current_frame

    if frame is None:
        cap = open_video_capture(0)
        ret, frame_read = cap.read()
        cap.release()
        if ret and frame_read is not None:
            frame = frame_read

    if frame is not None:
        success, buffer = cv2.imencode(".png", frame)
        if success and buffer is not None:
            return base64.b64encode(buffer.tobytes()).decode("utf-8")
    return ""


def _save_file_to_downloads(filename: str, b64_data: str) -> str:
    downloads_dir = Path.home() / "Downloads" / "AkiraFiles"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    clean_filename = os.path.basename(filename)
    target_path = downloads_dir / clean_filename

    counter = 1
    base_stem = target_path.stem
    base_ext = target_path.suffix
    while target_path.exists():
        target_path = downloads_dir / f"{base_stem}_{counter}{base_ext}"
        counter += 1

    file_bytes = base64.b64decode(b64_data)
    with open(target_path, "wb") as f:
        f.write(file_bytes)

    if main_window_instance and hasattr(main_window_instance, "chat_history"):
        main_window_instance.chat_history.append(
            f"📥 Получен файл из Telegram: {clean_filename} (сохранён в Downloads/AkiraFiles)\n"
        )

    return str(target_path)


def _enqueue_message(payload: dict):
    global active_ws_client, outgoing_queue
    if active_ws_client and active_ws_client.loop and active_ws_client.loop.is_running() and outgoing_queue:
        active_ws_client.loop.call_soon_threadsafe(outgoing_queue.put_nowait, json.dumps(payload))


def register_pairing_token(token: str, expires_at: float):
    global pending_token_registration
    pending_token_registration = {"token": token, "expires_at": expires_at}
    _enqueue_message({"action": "register_token", "token": token, "expires_at": expires_at})


def send_alert_to_server(base64_img: str, caption: str):
    _enqueue_message({"action": "security_alert", "image_base64": base64_img, "caption": caption})
    send_proactive_event("urgent", "desktop_camera_alert", {"text": str(caption or "Тревога камеры")})


_last_activity_ping_mono: float = 0.0
_activity_ping_lock = threading.Lock()


def send_user_activity_ping(now_mono: float | None = None) -> bool:
    global _last_activity_ping_mono
    from services.proactive_director import USER_ACTIVITY_PING_COOLDOWN_SEC
    now_val = float(now_mono if now_mono is not None else time.monotonic())
    with _activity_ping_lock:
        if _last_activity_ping_mono > 0.0 and (now_val - _last_activity_ping_mono) < USER_ACTIVITY_PING_COOLDOWN_SEC:
            return False
        _last_activity_ping_mono = now_val
    _enqueue_message({"action": "user_activity_ping"})
    return True


def send_proactive_event(
    category: str,
    source: str,
    payload: dict | None = None,
    delay_sec: int = 0,
) -> bool:
    from services.proactive_director import PROACTIVE_CATEGORIES
    clean_cat = str(category or "banter").strip().lower()
    if clean_cat not in PROACTIVE_CATEGORIES:
        clean_cat = "banter"
    event_payload = dict(payload) if isinstance(payload, dict) else {}
    msg = {
        "action": "push_proactive_event",
        "category": clean_cat,
        "source": str(source or "desktop_event").strip() or "desktop_event",
        "payload": event_payload,
        "delay_sec": max(0, int(delay_sec or 0)),
    }
    _enqueue_message(msg)
    return True


def send_chattiness_mode(mode: str) -> bool:
    from services.proactive_director import normalize_chattiness_mode
    clean_mode = normalize_chattiness_mode(mode)
    _enqueue_message({"action": "set_chattiness_mode", "mode": clean_mode})
    return True


def build_cloud_profile_payload(cfg: dict | None = None) -> dict:
    data = cfg if isinstance(cfg, dict) else load_config()
    routerai_key = (
        get_api_key("routerai", cfg=data)
        or get_api_key("openrouter", cfg=data)
    )
    return {
        "action": "sync_cloud_profile",
        "routerai_key": routerai_key,
        "user_name": str(data.get("user_name", "друг") or "друг"),
        "user_gender": str(data.get("user_gender", "male") or "male"),
        "is_developer": bool(data.get("is_developer", False)),
        "cloud_enabled": bool(data.get("telegram_cloud_chat_enabled", True)),
    }


def sync_cloud_profile_to_server(cfg: dict | None = None) -> bool:
    global active_ws_client, outgoing_queue
    payload = build_cloud_profile_payload(cfg)
    if active_ws_client and active_ws_client.loop and active_ws_client.loop.is_running() and outgoing_queue:
        _enqueue_message(payload)
        return True
    return False


def _write_pairing_session(session_data: dict):
    os.makedirs(PAIRING_PATH.parent, exist_ok=True)
    with open(PAIRING_PATH, "w", encoding="utf-8") as f:
        json.dump(session_data, f, ensure_ascii=False, indent=4)


def _read_pairing_session() -> dict | None:
    source_path = PAIRING_PATH
    migrated_legacy = False
    legacy_path = Path(get_user_data_path("pairing_session.json"))
    if not source_path.exists() and PAIRING_PATH == DEFAULT_PAIRING_PATH and legacy_path.exists():
        source_path = legacy_path
        migrated_legacy = True
    if not source_path.exists():
        return None
    try:
        with open(source_path, "r", encoding="utf-8") as f:
            sess = json.load(f)
        if not isinstance(sess, dict):
            return None
        if migrated_legacy:
            _write_pairing_session(sess)
            try:
                legacy_path.unlink()
            except Exception as e:
                logger.debug("Legacy pairing session cleanup failed: %s", e)
        return sess
    except Exception as e:
        logger.warning("Failed to read pairing session %s: %s", source_path, e)
        return None


def _load_sync_state() -> dict:
    source_path = SYNC_STATE_PATH
    migrated_legacy = False
    legacy_path = Path(get_user_data_path("telegram_sync_state.json"))
    if not source_path.exists() and SYNC_STATE_PATH == DEFAULT_SYNC_STATE_PATH and legacy_path.exists():
        source_path = legacy_path
        migrated_legacy = True
    if source_path.exists():
        try:
            with open(source_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                val = int(data.get("last_pulled_cloud_id", 0) or 0)
                op_val = int(data.get("last_pulled_portrait_op_id", 0) or 0)
                if migrated_legacy:
                    _save_sync_state(val, op_val)
                    try:
                        legacy_path.unlink()
                    except Exception as e:
                        logger.debug("Legacy sync state cleanup failed: %s", e)
                return {"last_pulled_cloud_id": val, "last_pulled_portrait_op_id": op_val}
        except Exception as e:
            logger.warning("Failed to load sync state %s: %s", source_path, e)
    return {"last_pulled_cloud_id": 0, "last_pulled_portrait_op_id": 0}


def _save_sync_state(last_pulled_cloud_id: int, last_pulled_portrait_op_id: int | None = None):
    try:
        if last_pulled_portrait_op_id is None:
            op_val = int(_load_sync_state().get("last_pulled_portrait_op_id", 0) or 0)
        else:
            op_val = int(last_pulled_portrait_op_id)
        os.makedirs(SYNC_STATE_PATH.parent, exist_ok=True)
        with open(SYNC_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "last_pulled_cloud_id": int(last_pulled_cloud_id),
                    "last_pulled_portrait_op_id": op_val,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
    except Exception as e:
        logger.warning("Failed to save sync state %s: %s", SYNC_STATE_PATH, e)


def _parse_cloud_timestamp(raw_ts) -> float:
    if raw_ts is None:
        return 0.0
    if isinstance(raw_ts, (int, float)):
        return float(raw_ts)
    text = str(raw_ts).strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except (TypeError, ValueError):
        pass
    try:
        from datetime import datetime
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except Exception as e:
        logger.debug("Cloud timestamp parse failed (%r): %s", text, e)
        return 0.0


def _render_pulled_messages_to_ui(messages: list[dict]):
    global main_window_instance
    if main_window_instance is None:
        return
    chat_feed = getattr(main_window_instance, "chat_history", None)
    if chat_feed is None or not hasattr(chat_feed, "append"):
        return
    ordered = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = str(msg.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        created_at = _parse_cloud_timestamp(msg.get("created_at"))
        try:
            mid = int(msg.get("id") or 0)
        except (TypeError, ValueError):
            mid = 0
        ordered.append((created_at, mid, role, content))
    ordered.sort(key=lambda item: (item[0], item[1]))
    if len(ordered) > 20:
        ordered = ordered[-20:]
    formatted_lines = []
    for _, _, role, content in ordered:
        if role == "user":
            prefix = "" if content.startswith("[Telegram]") else "[Telegram] "
            formatted_lines.append(f"Вы: {prefix}{content}")
        else:
            formatted_lines.append(f"Акира: {content}")
    if not formatted_lines:
        return
    if hasattr(chat_feed, "append_batch"):
        chat_feed.append_batch(formatted_lines)
    else:
        for line in formatted_lines:
            chat_feed.append(line)


def _get_existing_parser():
    global command_parser_instance, main_window_instance
    if main_window_instance and getattr(main_window_instance, "command_parser", None):
        return main_window_instance.command_parser
    return command_parser_instance


def build_context_snapshot_payload(parser=None, device_offline_transition: bool = False) -> dict:
    target_parser = parser if parser is not None else _get_existing_parser()
    llm = getattr(target_parser, "llm", None) if target_parser is not None else None
    messages: list[dict] = []
    memory_summary = ""
    if llm is not None:
        if hasattr(llm, "export_compact_snapshot"):
            messages = llm.export_compact_snapshot(max_messages=60, max_chars=1800)
        mem = getattr(llm, "memory", None)
        if mem is not None and hasattr(mem, "get_memory_summary"):
            memory_summary = mem.get_memory_summary(max_chars=2000)
    else:
        from core.nlp.generative.memory import MemoryManager
        memory_summary = MemoryManager().get_memory_summary(max_chars=2000)
    try:
        recent_commits = load_git_commits(limit=50)
    except Exception as exc:
        logger.debug("Loading recent git commits for snapshot failed: %s", exc)
        recent_commits = []
    return {
        "action": "push_context_snapshot",
        "messages": messages,
        "recent_session_messages": messages[-6:],
        "memory_summary": memory_summary,
        "recent_commits": recent_commits,
        "device_offline_transition": bool(device_offline_transition),
        "snapshot_ts": time.time(),
        "continuity_ttl_sec": 14400,
    }


def get_pc_now_playing_state() -> dict:
    empty = {"is_playing": False, "artist": "", "track": "", "service": ""}
    try:
        from core.system import actions as sys_actions
    except Exception as exc:
        logger.debug("Now-playing actions import skipped: %s", exc)
        return empty

    try:
        cfg = load_config()
        prefer_spotify = (
            str(cfg.get("music_service", "") or "").strip().lower() == "spotify"
            or bool(cfg.get("use_spotify", False))
        )
    except Exception:
        prefer_spotify = False

    checks = (
        ("Spotify", getattr(sys_actions, "spotify_manager", None)),
        ("Яндекс Музыка", getattr(sys_actions, "ym_manager", None)),
    )
    if not prefer_spotify:
        checks = (checks[1], checks[0])

    fallback_service = checks[0][0]
    for service_name, mgr in checks:
        if mgr is None or not hasattr(mgr, "get_currently_playing"):
            continue
        try:
            info = mgr.get_currently_playing()
        except Exception as exc:
            logger.debug("Now-playing probe failed for %s: %s", service_name, exc)
            continue
        if not isinstance(info, dict):
            continue
        if bool(info.get("is_playing")):
            track = str(info.get("title") or info.get("track") or "").strip()
            artist = str(info.get("artist") or "").strip()
            if track:
                return {
                    "is_playing": True,
                    "artist": artist,
                    "track": track,
                    "service": service_name,
                }
        elif info.get("title") or info.get("track"):
            fallback_service = service_name

    return {
        "is_playing": False,
        "artist": "",
        "track": "",
        "service": fallback_service,
    }


def build_now_playing_ws_payload(state: dict | None = None) -> dict:
    data = state if isinstance(state, dict) else get_pc_now_playing_state()
    is_playing = bool(data.get("is_playing"))
    track = str(data.get("track") or "").strip() if is_playing else ""
    artist = str(data.get("artist") or "").strip() if is_playing else ""
    service = str(data.get("service") or "").strip()
    active = bool(is_playing and track)
    return {
        "action": "sync_now_playing",
        "is_playing": active,
        "artist": artist if active else "",
        "track": track if active else "",
        "service": service,
    }


def format_now_playing_context_line(state: dict | None) -> str:
    if not isinstance(state, dict) or not state.get("is_playing"):
        return ""
    track = str(state.get("track") or "").strip()
    if not track:
        return ""
    artist = str(state.get("artist") or "").strip()
    service = str(state.get("service") or "плеере").strip()
    if artist:
        return f"Сейчас на ПК играет музыка ({service}): {artist} — {track}."
    return f"Сейчас на ПК играет музыка ({service}): {track}."


def _extract_playlist_name(query: str) -> str | None:
    low = query.strip().lower()
    for prefix in ("плейлист ", "playlist "):
        if low.startswith(prefix):
            return query.strip()[len(prefix):].strip()
    return None


def _format_spotify_play_result(raw_result: object, fallback_label: str = "музыку") -> dict:
    msg = str(raw_result or "").strip()
    if msg.startswith(("Включаю ", "Включила ")):
        if msg.startswith("Включаю "):
            msg = "Включила " + msg[len("Включаю "):]
        if "spotify" not in msg.lower():
            msg = f"{msg} в Spotify"
        return {"text": f"🎵 {msg}"}
    if raw_result is True:
        return {"text": f"🎵 Включила {fallback_label} в Spotify"}
    return {"error": msg or "Не удалось запустить воспроизведение в Spotify."}


def _handle_play_music_command(payload: dict | None = None) -> dict:
    safe_payload = payload if isinstance(payload, dict) else {}
    mode = str(safe_payload.get("mode") or "").strip().lower()
    query = str(safe_payload.get("query") or "").strip()
    play_default = (not query) or (mode == "default")

    cfg = load_config()
    use_spotify = (
        str(cfg.get("music_service", "") or "").strip().lower() == "spotify"
        or bool(cfg.get("use_spotify", False))
    )

    try:
        from core.system import actions as sys_actions

        if use_spotify:
            sp_mgr = sys_actions.spotify_manager
            if play_default:
                res = sp_mgr.play_my_wave()
                return _format_spotify_play_result(res, fallback_label="твою волну")
            playlist_name = _extract_playlist_name(query)
            if playlist_name:
                res = sp_mgr.play_playlist(playlist_name)
                formatted = _format_spotify_play_result(res, fallback_label=f"плейлист «{playlist_name}»")
                if "text" in formatted:
                    return formatted
            res = sp_mgr.play_query(query)
            return _format_spotify_play_result(res, fallback_label=f"«{query}»")

        ym_mgr = sys_actions.ym_manager
        if play_default:
            res = ym_mgr.play_my_wave()
            if res is True:
                return {"text": "🎵 Включила «Мою волну» в Яндекс Музыке"}
            return {"error": str(res or "Не удалось запустить «Мою волну» в Яндекс Музыке.")}

        playlist_name = _extract_playlist_name(query)
        if playlist_name:
            res = ym_mgr.play_playlist(playlist_name)
            if res is True:
                title = getattr(ym_mgr, "_last_playlist_title", None) or playlist_name
                return {"text": f"🎵 Включила плейлист «{title}» в Яндекс Музыке"}
            if res == "EMPTY":
                title = getattr(ym_mgr, "_last_playlist_title", None) or playlist_name
                return {"error": f"В плейлисте «{title}» пока нет треков."}
            if isinstance(res, str) and res.strip():
                return {"error": res.strip()}
            return {"error": f"Не удалось найти плейлист «{playlist_name}» в Яндекс Музыке."}

        res = ym_mgr.play_query(query)
        if res is True or (isinstance(res, str) and res.strip().startswith(("Ищу ", "Включаю ", "Включила "))):
            return {"text": f"🎵 Включила «{query}» в Яндекс Музыке"}
        return {"error": str(res or f"Не удалось включить «{query}» в Яндекс Музыке.")}
    except Exception as exc:
        logger.warning("Remote play_music command failed: %s", exc)
        return {"error": f"Не удалось запустить музыку: {exc}"}


def _dispatch_ws_payload_immediate(payload: dict) -> bool:
    global active_ws_client, outgoing_queue
    if active_ws_client is None or not active_ws_client.loop or not active_ws_client.loop.is_running():
        return False
    raw = json.dumps(payload, ensure_ascii=False)
    if active_ws_client.ws is not None and not getattr(active_ws_client.ws, "closed", False):
        try:
            running_loop = None
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is active_ws_client.loop:
                asyncio.create_task(active_ws_client.ws.send(raw))
                return True
            fut = asyncio.run_coroutine_threadsafe(active_ws_client.ws.send(raw), active_ws_client.loop)
            fut.result(timeout=1.5)
            return True
        except Exception as exc:
            logger.debug("Direct ws push_git_commits failed, queueing outgoing message: %s", exc)
    if outgoing_queue is not None:
        active_ws_client.loop.call_soon_threadsafe(outgoing_queue.put_nowait, raw)
        return True
    return False


def push_git_commits_to_server(commits: list[dict] | None = None, force: bool = True) -> bool:
    commit_list = list(commits) if commits is not None else load_git_commits(limit=50)
    if not commit_list:
        return False
    payload = {
        "action": "push_git_commits",
        "commits": commit_list,
    }
    if not force:
        if active_ws_client is None or not active_ws_client.loop or not active_ws_client.loop.is_running():
            return False
        if outgoing_queue is not None:
            active_ws_client.loop.call_soon_threadsafe(
                outgoing_queue.put_nowait,
                json.dumps(payload, ensure_ascii=False),
            )
            return True
        return False
    return _dispatch_ws_payload_immediate(payload)


def scan_and_push_git_commits(repo_paths: list | None = None, limit: int = 50) -> bool:
    commits, new_commits, changed = scan_git_commits_with_diff(repo_paths=repo_paths, limit=limit)
    if (new_commits or changed) and commits:
        return push_git_commits_to_server(commits, force=True)
    return False


def push_context_snapshot_to_server(force: bool = False, device_offline_transition: bool = False) -> bool:
    global active_ws_client, outgoing_queue, _initial_pull_completed, _last_snapshot_push_ts
    if not _initial_pull_completed:
        return False
    now = time.time()
    if not force and (now - _last_snapshot_push_ts) < 5.0:
        return False
    if active_ws_client is None or not active_ws_client.loop or not active_ws_client.loop.is_running():
        return False

    payload = build_context_snapshot_payload(device_offline_transition=device_offline_transition)
    raw = json.dumps(payload, ensure_ascii=False)
    _last_snapshot_push_ts = now

    if force and active_ws_client.ws is not None and not getattr(active_ws_client.ws, "closed", False):
        try:
            running_loop = None
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is active_ws_client.loop:
                asyncio.create_task(active_ws_client.ws.send(raw))
                return True
            fut = asyncio.run_coroutine_threadsafe(active_ws_client.ws.send(raw), active_ws_client.loop)
            fut.result(timeout=1.2)
            return True
        except Exception as e:
            logger.debug("Direct ws send failed, queueing outgoing message: %s", e)

    if outgoing_queue is not None:
        active_ws_client.loop.call_soon_threadsafe(outgoing_queue.put_nowait, raw)
        return True
    return False


def _extract_ws_close_code(exc) -> int | None:
    code = getattr(exc, "code", None)
    if code is not None:
        try:
            return int(code)
        except (TypeError, ValueError):
            pass
    rcvd = getattr(exc, "rcvd", None)
    if rcvd is not None and getattr(rcvd, "code", None) is not None:
        try:
            return int(rcvd.code)
        except (TypeError, ValueError):
            pass
    return None


def _extract_ws_close_reason(exc) -> str:
    reason = str(getattr(exc, "reason", "") or "").strip()
    if reason:
        return reason
    rcvd = getattr(exc, "rcvd", None)
    if rcvd is not None:
        return str(getattr(rcvd, "reason", "") or "").strip()
    return ""


def _append_hw_fingerprint_param(ws_url: str, include_hw_fingerprint: bool) -> str:
    if not ws_url or not include_hw_fingerprint:
        return ws_url
    hw_fp = get_hw_fingerprint()
    if not hw_fp:
        return ws_url
    sep = "&" if "?" in ws_url else "?"
    return f"{ws_url}{sep}hw_fingerprint={hw_fp}"


def resolve_telegram_ws_url(
    device_id: str,
    cfg: dict | None = None,
    include_hw_fingerprint: bool = False,
) -> str:
    resolved_hub_base = get_hub_base_url(cfg)
    resolved_netloc = urlparse(resolved_hub_base).netloc if resolved_hub_base else ""
    if SERVER_HOST and SERVER_HOST != _DEFAULT_SERVER_HOST and SERVER_HOST != resolved_netloc:
        override = str(SERVER_HOST).strip()
        if "://" in override:
            parsed = urlparse(override)
            ws_scheme = "wss" if parsed.scheme.lower() in ("https", "wss") else "ws"
            base_path = parsed.path.rstrip("/")
            return _append_hw_fingerprint_param(
                urlunparse((ws_scheme, parsed.netloc, f"{base_path}/ws/{device_id}", "", "", "")),
                include_hw_fingerprint,
            )
        ws_scheme = "wss" if resolved_hub_base.lower().startswith(("https:", "wss:")) else "ws"
        return _append_hw_fingerprint_param(
            urlunparse((ws_scheme, override, f"/ws/{device_id}", "", "", "")),
            include_hw_fingerprint,
        )
    return _append_hw_fingerprint_param(
        get_hub_ws_url(device_id, cfg=cfg),
        include_hw_fingerprint,
    )


def send_text_to_server(text: str):
    _enqueue_message({"action": "text_notification", "text": text})


def start_download_watcher_local():
    global active_ws_client
    if active_ws_client and active_ws_client.download_watcher:
        if active_ws_client.loop and active_ws_client.loop.is_running():
            active_ws_client.loop.call_soon_threadsafe(active_ws_client.download_watcher.start)
            _enqueue_message({"action": "watcher_started_local"})


def stop_download_watcher_local():
    global active_ws_client
    if active_ws_client and active_ws_client.download_watcher:
        if active_ws_client.loop and active_ws_client.loop.is_running():
            active_ws_client.loop.call_soon_threadsafe(active_ws_client.download_watcher.stop)
            _enqueue_message({"action": "watcher_stopped_local"})


class DownloadWatcher:
    def __init__(self):
        self.running = False
        self.task = None

    def start(self):
        self.stop()
        self.running = True
        self.task = asyncio.create_task(self._watch_loop())
        logger.info("[DownloadWatcher]: Режим наблюдения за закачками запущен")

    def stop(self):
        self.running = False
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = None

    def cancel_shutdown(self):
        self.stop()
        _platform_power.cancel_shutdown()
        logger.info("[DownloadWatcher]: Автовыключение отменено")

    async def _watch_loop(self):
        try:
            last_net = psutil.net_io_counters().bytes_recv
            d_init = psutil.disk_io_counters()
            last_disk = d_init.write_bytes if d_init else 0

            quiet_seconds = 0
            has_seen_active = False
            notified_active = False

            while self.running:
                await asyncio.sleep(3)
                cur_net = psutil.net_io_counters().bytes_recv
                d_cur = psutil.disk_io_counters()
                cur_disk = d_cur.write_bytes if d_cur else 0

                net_speed = (cur_net - last_net) / 3.0
                disk_speed = (cur_disk - last_disk) / 3.0

                last_net = cur_net
                last_disk = cur_disk

                # Фиксация активного скачивания (>300 КБ/с сети или >2 МБ/с записи диска)
                if net_speed > 300 * 1024 or disk_speed > 2 * 1024 * 1024:
                    has_seen_active = True
                    quiet_seconds = 0
                    if not notified_active:
                        notified_active = True
                        mb_val = max(net_speed / (1024 * 1024), disk_speed / (1024 * 1024))
                        _enqueue_message({
                            "action": "text_notification",
                            "text": f"📥 *Активная загрузка обнаружена!*\nТекущая скорость: ~{mb_val:.1f} МБ/с.\nПродолжаю следить..."
                        })
                elif net_speed < 200 * 1024 and disk_speed < 1.2 * 1024 * 1024:
                    quiet_seconds += 3

                # Условие завершения:
                # Либо мы зафиксировали активную закачку и после неё прошло 25 сек тишины,
                # Либо если скачивание уже закончилось к моменту включения и прошло 45 сек тишины
                should_finish = (has_seen_active and quiet_seconds >= 25) or (
                            not has_seen_active and quiet_seconds >= 45)

                if should_finish:
                    self.running = False
                    _enqueue_message({"action": "download_completed"})
                    send_proactive_event("urgent", "desktop_download_completed", {"text": "Фоновая загрузка завершена"})
                    _platform_power.shutdown_system(delay_seconds=60)
                    logger.info("[DownloadWatcher]: Закачки завершены, запущен таймер на 60с перед выключением")
                    break

        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error("[DownloadWatcher Error]: %s", e)


class TelegramBotThread(QThread):
    portrait_synced = pyqtSignal()
    cloud_history_pulled = pyqtSignal(list)
    care_checkin_requested = pyqtSignal(dict)
    proactive_dispatch_received = pyqtSignal(dict)
    access_revoked = pyqtSignal(str)
    clipboard_copy_requested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        global main_window_instance, active_ws_client
        main_window_instance = parent
        active_ws_client = self
        self.loop = None
        self.ws = None
        self._stop_event = threading.Event()
        self._running = True
        self._revoked = False
        self.download_watcher = DownloadWatcher()
        self.clipboard_copy_requested.connect(
            self._copy_to_qt_clipboard_on_main_thread,
            Qt.ConnectionType.QueuedConnection,
        )

    @staticmethod
    def _copy_to_qt_clipboard_on_main_thread(text: str) -> None:
        clean = str(text or "")
        if not clean:
            return
        try:
            from PyQt6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is None or QThread.currentThread() != app.thread():
                return
            cb = app.clipboard()
            if cb is not None:
                cb.setText(clean)
        except Exception as exc:
            logger.debug("Main-thread Qt clipboard copy skipped: %s", exc)

    def stop_for_revocation(self) -> None:
        self._revoked = True
        self._running = False
        self._stop_event.set()
        if self.loop and not self.loop.is_closed() and self.ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(self.ws.close(), self.loop)
            except Exception as exc:
                logger.debug("Closing Telegram WS on revocation skipped: %s", exc)

    def _handle_access_revoked(self, reason: str = "", code: str = "access_revoked") -> None:
        if self._revoked:
            return
        msg = str(reason or "").strip() or DEFAULT_REVOCATION_MESSAGE
        self._revoked = True
        self._running = False
        self._stop_event.set()
        logger.warning("[TelegramBot]: Доступ отозван (%s): %s", code, msg)
        trigger_access_revoked(reason=msg, code=code)
        self.access_revoked.emit(msg)

    def request_cloud_history_pull(self) -> bool:
        return _dispatch_ws_payload_immediate({"action": "pull_cloud_history"})

    def run(self):
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._client_loop())
        except (asyncio.CancelledError, RuntimeError):
            pass
        finally:
            try:
                # Даём отменённым задачам корректно завершиться
                pending = asyncio.all_tasks(self.loop)
                if pending:
                    for task in pending:
                        task.cancel()
                    self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception as e:
                logger.debug("TelegramBotThread pending task shutdown failed: %s", e)
            finally:
                self.loop.close()

    async def _client_loop(self):
        global pending_token_registration, outgoing_queue, _initial_pull_completed
        device_id = get_device_uuid()
        ws_url = resolve_telegram_ws_url(device_id, include_hw_fingerprint=True)
        if not ws_url:
            logger.info("[TelegramBot]: Адрес хаба (hub_url / AKIRA_HUB_URL) не настроен — подключение отложено.")
            return

        if outgoing_queue is None:
            outgoing_queue = asyncio.Queue()

        while self._running and not self._revoked and not self._stop_event.is_set() and not self.isInterruptionRequested():
            try:
                ws_headers = get_hub_request_headers(include_hw_fingerprint=True)
                ws_kwargs = {
                    "open_timeout": 5,
                    "close_timeout": 5,
                    "ping_interval": 10,
                    "ping_timeout": 5,
                }
                if ws_headers:
                    ws_kwargs["additional_headers"] = ws_headers
                async with websockets.connect(ws_url, **ws_kwargs) as ws:
                    self.ws = ws
                    self._last_now_playing_key = None
                    _initial_pull_completed = False
                    logger.info("[TelegramBot]: Связь с сервером установлена (UUID: %s)", device_id)

                    def _initial_git_scan():
                        try:
                            commits, _, _ = scan_git_commits_with_diff(limit=50)
                            return commits
                        except Exception as scan_exc:
                            logger.debug("Initial Telegram git commit scan skipped: %s", scan_exc)
                            return []

                    asyncio.get_running_loop().run_in_executor(None, _initial_git_scan)

                    cfg_now = load_config()
                    if cfg_now.get("api_keys", {}).get("telegram_admin_id"):
                        try:
                            from services.proactive_director import normalize_chattiness_mode
                            await ws.send(json.dumps(build_cloud_profile_payload(cfg_now)))
                            await ws.send(json.dumps({"action": "set_chattiness_mode", "mode": normalize_chattiness_mode(cfg_now.get("chattiness_mode"))}))
                            await ws.send(json.dumps({"action": "pull_cloud_history"}))
                        except Exception as e:
                            logger.warning("Initial Telegram cloud sync failed: %s", e)

                    if pending_token_registration and time.time() < pending_token_registration.get("expires_at", 0):
                        await ws.send(json.dumps({
                            "action": "register_token",
                            "token": pending_token_registration["token"],
                            "expires_at": pending_token_registration["expires_at"]
                        }))
                    elif (sess := _read_pairing_session()) is not None:
                        try:
                            if sess.get("status") == "pending" and time.time() < sess.get("expires_at", 0):
                                await ws.send(json.dumps({
                                    "action": "register_token",
                                    "token": sess["token"],
                                    "expires_at": sess["expires_at"]
                                }))
                        except Exception as e:
                            logger.warning("Pending pairing token registration failed: %s", e)

                    async def sender_task():
                        while self._running and not self._revoked and not getattr(ws, "closed", False):
                            try:
                                msg = await outgoing_queue.get()
                                await ws.send(msg)
                                outgoing_queue.task_done()
                            except asyncio.CancelledError:
                                break
                            except websockets.ConnectionClosed as close_exc:
                                if _extract_ws_close_code(close_exc) == 4003:
                                    self._handle_access_revoked(_extract_ws_close_reason(close_exc))
                                break
                            except Exception as e:
                                logger.debug("Telegram sender task exited: %s", e)
                                break

                    async def receiver_task():
                        while self._running and not self._revoked and not getattr(ws, "closed", False):
                            try:
                                msg_text = await ws.recv()
                                data = json.loads(msg_text)
                                if data.get("status") == "token_registered":
                                    continue
                                if data.get("action") == "access_revoked":
                                    await self._handle_server_message(data)
                                    break
                                asyncio.create_task(self._handle_server_message(data))
                            except asyncio.CancelledError:
                                break
                            except websockets.ConnectionClosed as close_exc:
                                if _extract_ws_close_code(close_exc) == 4003:
                                    self._handle_access_revoked(_extract_ws_close_reason(close_exc))
                                break
                            except Exception as e:
                                logger.debug("Telegram receiver task exited: %s", e)
                                break

                    async def now_playing_watcher_task():
                        await self._sync_now_playing_if_changed(force=True)
                        while self._running and not self._revoked and not getattr(ws, "closed", False):
                            try:
                                await asyncio.sleep(5.0)
                                if not self._running or self._revoked or getattr(ws, "closed", False):
                                    break
                                await self._sync_now_playing_if_changed(force=False)
                            except asyncio.CancelledError:
                                break
                            except Exception as e:
                                logger.debug("Now-playing watcher tick skipped: %s", e)

                    t_send = asyncio.create_task(sender_task())
                    t_recv = asyncio.create_task(receiver_task())
                    t_now_playing = asyncio.create_task(now_playing_watcher_task())

                    done, pending = await asyncio.wait(
                        [t_send, t_recv],
                        return_when=asyncio.FIRST_COMPLETED
                    )
                    t_now_playing.cancel()
                    for p in pending:
                        p.cancel()
                    for d in done:
                        try:
                            d.result()
                        except Exception as e:
                            logger.debug("Telegram ws subtask finished with error: %s", e)

                    if getattr(ws, "close_code", None) == 4003:
                        self._handle_access_revoked(getattr(ws, "close_reason", "") or "")
                    if self._revoked or not self._running:
                        self.ws = None
                        break

            except (websockets.ConnectionClosed, OSError, asyncio.TimeoutError) as e:
                self.ws = None
                if _extract_ws_close_code(e) == 4003:
                    self._handle_access_revoked(_extract_ws_close_reason(e))
                    break
                if self._revoked or not self._running:
                    break
                logger.debug("Telegram ws disconnected, reconnecting: %s", e)
                await asyncio.sleep(2)
            except Exception as e:
                self.ws = None
                if _extract_ws_close_code(e) == 4003:
                    self._handle_access_revoked(_extract_ws_close_reason(e))
                    break
                if self._revoked or not self._running:
                    break
                logger.warning("Telegram ws loop unexpected error: %s", e)
                await asyncio.sleep(2)

    async def _sync_now_playing_if_changed(self, force: bool = False) -> bool:
        try:
            state = await asyncio.to_thread(get_pc_now_playing_state)
            payload = build_now_playing_ws_payload(state)
            key = (
                bool(payload["is_playing"]),
                str(payload["artist"]),
                str(payload["track"]),
                str(payload["service"]),
            )
            if not force and key == getattr(self, "_last_now_playing_key", None):
                return False
            raw = json.dumps(payload, ensure_ascii=False)
            if self.ws is not None and not getattr(self.ws, "closed", False):
                await self.ws.send(raw)
                self._last_now_playing_key = key
                return True
            if outgoing_queue is not None:
                _enqueue_message(payload)
                self._last_now_playing_key = key
                return True
        except Exception as exc:
            logger.debug("Sync now_playing skipped: %s", exc)
        return False

    async def _handle_server_message(self, data: dict):
        global pending_token_registration, is_cloud_profile_synced, _initial_pull_completed, _last_acked_cloud_id
        action = data.get("action")
        req_id = data.get("req_id")
        payload = data.get("payload", {})

        if action == "access_revoked":
            rev_reason = (
                data.get("reason")
                or data.get("detail")
                or (payload.get("reason") if isinstance(payload, dict) else "")
                or DEFAULT_REVOCATION_MESSAGE
            )
            self._handle_access_revoked(str(rev_reason))
            if self.ws is not None and not getattr(self.ws, "closed", False):
                try:
                    await self.ws.close()
                except Exception as exc:
                    logger.debug("WS close after access_revoked skipped: %s", exc)
            return

        if action == "pairing_pending":
            user_id = data.get("user_id")
            user_name = data.get("user_name", "")
            session_data = {
                "status": "approval_pending",
                "user_id": user_id,
                "user_name": user_name,
            }
            _write_pairing_session(session_data)
            return

        if action == "pairing_rejected":
            user_id = data.get("user_id")
            pending_token_registration = None
            session_data = {
                "status": "rejected",
                "user_id": user_id,
            }
            _write_pairing_session(session_data)
            return

        if action == "pairing_success":
            user_id = data.get("user_id")
            user_name = data.get("user_name", "")
            pending_token_registration = None
            cfg = load_config()
            if "api_keys" not in cfg:
                cfg["api_keys"] = {}
            cfg["api_keys"]["telegram_admin_id"] = user_id
            save_config(cfg)

            session_data = {"status": "paired", "user_id": user_id, "user_name": user_name}
            _write_pairing_session(session_data)
            logger.info("[TelegramBot]: ПК успешно привязан к %s (%s)!", user_name, user_id)

            sync_payload = build_cloud_profile_payload(cfg)
            if self.ws is not None and not getattr(self.ws, "closed", False):
                try:
                    await self.ws.send(json.dumps(sync_payload))
                except Exception as e:
                    logger.debug("Immediate cloud profile sync failed, queued: %s", e)
                    _enqueue_message(sync_payload)
            else:
                _enqueue_message(sync_payload)
            return

        if action == "cloud_profile_synced":
            is_cloud_profile_synced = True
            return

        if action == "proactive_dispatch":
            try:
                self.proactive_dispatch_received.emit(dict(data))
            except Exception as exc:
                logger.debug("Proactive dispatch signal skipped: %s", exc)
            return

        if action == "care_state_sync":
            care_payload = data.get("care_state")
            if isinstance(care_payload, dict):
                from services.care_state import get_care_state_manager
                get_care_state_manager().sync_from_payload(care_payload)
            return

        if action == "care_checkin_prompt":
            care_payload = data.get("care_state")
            if isinstance(care_payload, dict):
                from services.care_state import get_care_state_manager
                get_care_state_manager().sync_from_payload(care_payload)
            try:
                self.care_checkin_requested.emit(dict(care_payload or {}))
            except Exception as exc:
                logger.debug("Care check-in signal skipped: %s", exc)
            return

        if action == "cloud_history_pulled":
            care_payload = data.get("care_state")
            if isinstance(care_payload, dict):
                from services.care_state import get_care_state_manager
                get_care_state_manager().sync_from_payload(care_payload)
            incoming = data.get("messages") or []
            incoming_ops = data.get("portrait_ops") or []
            state = _load_sync_state()
            last_id = int(state.get("last_pulled_cloud_id", 0) or 0)
            last_op_id = int(state.get("last_pulled_portrait_op_id", 0) or 0)

            fresh = []
            max_id = last_id
            for m in incoming:
                if not isinstance(m, dict):
                    continue
                try:
                    mid = int(m.get("id", 0) or 0)
                except (TypeError, ValueError):
                    mid = 0
                if mid > last_id:
                    fresh.append(m)
                    if mid > max_id:
                        max_id = mid

            fresh_ops = []
            max_portrait_op_id = last_op_id
            if isinstance(incoming_ops, list):
                for op in incoming_ops:
                    if not isinstance(op, dict):
                        continue
                    raw_op_id = op.get("id")
                    if raw_op_id is None:
                        if op.get("op") or op.get("action"):
                            fresh_ops.append(op)
                        continue
                    try:
                        op_id = int(raw_op_id or 0)
                    except (TypeError, ValueError):
                        op_id = 0
                    if op_id > last_op_id:
                        fresh_ops.append(op)
                        if op_id > max_portrait_op_id:
                            max_portrait_op_id = op_id

            parser = get_command_parser() if (fresh or fresh_ops) else None
            llm = getattr(parser, "llm", None) if parser is not None else None
            mem = getattr(llm, "memory", None) if llm is not None else None
            if fresh_ops and mem is None:
                from core.nlp.generative.memory import MemoryManager
                mem = MemoryManager()

            ops_applied_ok = True
            applied_ops_count = 0
            if fresh_ops:
                apply_fn = getattr(mem, "apply_remote_portrait_ops", None)
                if callable(apply_fn):
                    try:
                        applied_ops_count = int(apply_fn(fresh_ops) or 0)
                    except Exception as e:
                        ops_applied_ok = False
                        max_portrait_op_id = last_op_id
                        logger.warning("Applying remote portrait_ops failed: %s", e)

            if applied_ops_count > 0:
                try:
                    self.portrait_synced.emit()
                except Exception as e:
                    logger.debug("Portrait UI sync signal skipped: %s", e)

            if fresh:
                if llm is not None and hasattr(llm, "merge_cloud_history"):
                    has_server_ops = bool(fresh_ops) and ops_applied_ok
                    try:
                        llm.merge_cloud_history(fresh, max_turns=60, extract_facts=not has_server_ops)
                    except TypeError:
                        llm.merge_cloud_history(fresh)
                _render_pulled_messages_to_ui(fresh)

            should_ack = bool(fresh) or (bool(fresh_ops) and ops_applied_ok)
            if should_ack:
                _save_sync_state(max_id, max_portrait_op_id)
                _last_acked_cloud_id = max_id
                ack_payload = {
                    "action": "ack_cloud_history",
                    "max_id": max_id,
                    "max_portrait_op_id": max_portrait_op_id,
                }
                ack_msg = json.dumps(ack_payload)
                if self.ws is not None and not getattr(self.ws, "closed", False):
                    try:
                        await self.ws.send(ack_msg)
                    except Exception as e:
                        logger.debug("Immediate cloud history ack failed, queued: %s", e)
                        _enqueue_message(ack_payload)
                else:
                    _enqueue_message(ack_payload)

            _initial_pull_completed = True
            push_context_snapshot_to_server(force=True)
            try:
                self.cloud_history_pulled.emit(list(incoming))
            except Exception as exc:
                logger.debug("Cloud history continuity signal skipped: %s", exc)
            return

        if action == "replace_synced_context":
            incoming = data.get("messages") or []
            parser = get_command_parser() if incoming else None
            llm = getattr(parser, "llm", None) if parser is not None else None
            if llm is not None and hasattr(llm, "replace_synced_context"):
                try:
                    llm.replace_synced_context(incoming, max_turns=60)
                except Exception as exc:
                    logger.debug("replace_synced_context skipped: %s", exc)
            return

        if action == "cloud_history_acked":
            acked = int(data.get("max_id", 0) or 0)
            if acked > _last_acked_cloud_id:
                _last_acked_cloud_id = acked
            return

        if action == "context_snapshot_synced":
            care_payload = data.get("care_state")
            if isinstance(care_payload, dict):
                from services.care_state import get_care_state_manager
                get_care_state_manager().sync_from_payload(care_payload)
            return

        resp_payload = {}

        if action == "save_incoming_file":
            filename = payload.get("filename", "file.bin")
            b64_data = payload.get("file_base64", "")
            try:
                saved_path = await self.loop.run_in_executor(None, _save_file_to_downloads, filename, b64_data)
                resp_payload = {"saved_path": saved_path}
            except Exception as e:
                logger.warning("Incoming Telegram file save failed (%s): %s", filename, e)
                resp_payload = {"error": str(e)}

        elif action == "screenshot":
            base64_img = await self.loop.run_in_executor(None, take_screenshot_base64)
            resp_payload = {"image_base64": base64_img}
        elif action == "webcam":
            base64_img = await self.loop.run_in_executor(None, take_webcam_base64)
            resp_payload = {"image_base64": base64_img}
        elif action == "status":
            st = await self.loop.run_in_executor(None, get_hardware_status)
            resp_payload = {"text": st}
        elif action == "lock":
            if main_window_instance and getattr(main_window_instance, "presence_manager", None):
                main_window_instance.presence_manager.set_manual_absence(grace_period=10)
            SystemActions.lock_screen()
            resp_payload = {"text": "Заблокировала твой ПК 🔒"}
        elif action == "restart":
            push_context_snapshot_to_server(force=True, device_offline_transition=True)
            _platform_power.restart_system(delay_seconds=5)
            resp_payload = {"text": "Перезагружаю компьютер... 🔄"}
        elif action == "shutdown":
            push_context_snapshot_to_server(force=True, device_offline_transition=True)
            _platform_power.shutdown_system(delay_seconds=5)
            resp_payload = {"text": "Выключаю ПК. До связи! 👋"}
        elif action == "shutdown_now":
            push_context_snapshot_to_server(force=True, device_offline_transition=True)
            self.download_watcher.stop()
            _platform_power.shutdown_system(delay_seconds=0)
            resp_payload = {"text": "Выключаю прямо сейчас"}
        elif action == "start_download_watcher":
            self.download_watcher.start()
            resp_payload = {"text": "Слежение запущено"}
        elif action == "stop_download_watcher":
            self.download_watcher.stop()
            resp_payload = {"text": "Слежение остановлено"}
        elif action == "cancel_shutdown":
            self.download_watcher.cancel_shutdown()
            resp_payload = {"text": "Выключение отменено"}
        elif action == "play_music":
            resp_payload = await asyncio.to_thread(_handle_play_music_command, payload)
            if isinstance(resp_payload, dict) and "text" in resp_payload:
                await self._sync_now_playing_if_changed(force=False)
        elif action == "dispatch_project":
            pl = payload if isinstance(payload, dict) else {}
            idea = str(pl.get("idea") or "").strip()
            if not idea:
                resp_payload = {"ok": False, "error": "Пустая идея проекта"}
            else:
                notes = str(pl.get("notes") or "")
                raw_agent = pl.get("agent")
                agent = str(raw_agent).strip() if raw_agent is not None and str(raw_agent).strip() else None
                raw_auto_submit = pl.get("auto_submit")
                auto_submit = None if raw_auto_submit is None else bool(raw_auto_submit)
                raw_slug = pl.get("slug_override")
                slug_override = str(raw_slug).strip() if raw_slug is not None and str(raw_slug).strip() else None
                dry_run = bool(pl.get("dry_run", False))
                allow_suffix = bool(pl.get("allow_suffix_on_conflict", True))

                def _run_dispatch_project():
                    from services.project_dispatcher import dispatch_project_task

                    return dispatch_project_task(
                        idea=idea,
                        notes=notes,
                        agent=agent,
                        auto_submit=auto_submit,
                        slug_override=slug_override,
                        dry_run=dry_run,
                        allow_overwrite=False,
                        allow_suffix_on_conflict=allow_suffix,
                    )

                try:
                    dispatch_res = await asyncio.to_thread(_run_dispatch_project)
                    res_dict = dispatch_res.to_dict() if hasattr(dispatch_res, "to_dict") else dict(dispatch_res)
                    res_status = str(res_dict.get("status") or "")
                    res_prompt = str(res_dict.get("prompt") or "")
                    if not dry_run and res_prompt and res_status in ("opened", "clipboard_ready", "needs_trust"):
                        try:
                            self.clipboard_copy_requested.emit(res_prompt)
                        except Exception as clip_exc:
                            logger.debug("Queued clipboard copy emit skipped: %s", clip_exc)
                    if res_status == "error":
                        resp_payload = {
                            "ok": False,
                            **res_dict,
                            "error": str(res_dict.get("detail") or "Ошибка диспетчера проектов"),
                        }
                    else:
                        resp_payload = {"ok": True, **res_dict}
                except Exception as exc:
                    logger.warning("Remote dispatch_project failed: %s", exc)
                    resp_payload = {"ok": False, "status": "error", "error": str(exc)}
        elif action == "chat":
            text = payload.get("text", "")
            parser = get_command_parser()
            now_playing_state = await asyncio.to_thread(get_pc_now_playing_state)
            music_ctx_line = format_now_playing_context_line(now_playing_state)

            def _run_chat_command():
                llm = getattr(parser, "llm", None) if parser is not None else None
                if music_ctx_line and llm is not None and hasattr(llm, "temporary_extra_context"):
                    with llm.temporary_extra_context(music_ctx_line):
                        return parser.process_command(text, None, False, None, source="telegram")
                return parser.process_command(text, None, False, None, source="telegram")

            result = await asyncio.to_thread(_run_chat_command)
            push_context_snapshot_to_server()
            if isinstance(result, dict):
                if result.get("action") == "download_torrserver_and_play":
                    movie_payload = result.get("movie_payload") or {}
                    def _bg_torr():
                        from services.torrent.torrserver_manager import torr_manager
                        from services.torrent.vlc_player import vlc_player
                        ok, info = torr_manager.download_linux_binary()
                        if not ok:
                            send_text_to_server(f"⚠️ Не удалось скачать TorrServer: {info}")
                            return
                        if torr_manager.start_server():
                            s_url = torr_manager.get_stream_url(
                                movie_payload.get("magnet", ""),
                                is_series=bool(movie_payload.get("is_series", False)),
                            )
                            if s_url:
                                vlc_player.play(s_url, movie_payload.get("title", ""))
                                send_text_to_server(f"🍿 TorrServer готов! Запускаю «{movie_payload.get('title', 'фильм')}» в VLC.")
                                return
                        send_text_to_server("⚠️ TorrServer загружен, но не удалось запустить видеопоток.")
                    threading.Thread(target=_bg_torr, daemon=True).start()
                raw_reply = result.get("chat", "") or result.get("voice", "") or "Команда принята"
            else:
                raw_reply = str(result)
            reply_text = clean_chat_display_text(raw_reply) or raw_reply
            resp_payload = {"text": reply_text}

        if req_id:
            answer = {"req_id": req_id, "payload": resp_payload}
            _enqueue_message(answer)

    def stop(self):
        self._running = False
        self._stop_event.set()
        self.requestInterruption()
        if hasattr(self, 'download_watcher'):
            self.download_watcher.stop()
        if self.loop and self.loop.is_running():
            def _cancel_all():
                for task in asyncio.all_tasks(self.loop):
                    task.cancel()
            try:
                self.loop.call_soon_threadsafe(_cancel_all)
            except Exception as e:
                logger.debug("TelegramBotThread stop cancel dispatch failed: %s", e)
        if self.isRunning():
            self.wait(1800)

    async def push_git_commits(self, commits: list[dict] | None = None) -> bool:
        commit_list = list(commits) if commits is not None else load_git_commits(limit=50)
        if not commit_list:
            return False
        payload = {
            "action": "push_git_commits",
            "commits": commit_list,
        }
        raw = json.dumps(payload, ensure_ascii=False)
        if self.ws is not None and not getattr(self.ws, "closed", False):
            try:
                await self.ws.send(raw)
                return True
            except Exception as exc:
                logger.debug("Async push_git_commits send failed: %s", exc)
        _enqueue_message(payload)
        return outgoing_queue is not None