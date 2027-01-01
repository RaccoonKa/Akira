import difflib
import os
import random
import re
import shutil
import subprocess
import sys
import time
import spotipy
from spotipy.cache_handler import CacheFileHandler
from spotipy.oauth2 import SpotifyPKCE
from core.logger import get_logger
from core.utils.config import load_config, get_user_data_path
from core.utils.platform_utils import open_path

logger = get_logger("spotify_manager")

SPOTIFY_REDIRECT_URI = "http://127.0.0.1:8888/callback"
SPOTIFY_DASHBOARD_URL = "https://developer.spotify.com/dashboard"
SPOTIFY_SCOPES = (
    "user-read-playback-state "
    "user-modify-playback-state "
    "user-read-currently-playing "
    "user-library-read "
    "user-library-modify "
    "playlist-read-private "
    "playlist-read-collaborative "
    "user-top-read"
)

_DEVICE_TYPE_ALIASES = {
    "телефон": "smartphone",
    "смартфон": "smartphone",
    "мобил": "smartphone",
    "айфон": "smartphone",
    "iphone": "smartphone",
    "android": "smartphone",
    "комп": "computer",
    "пк": "computer",
    "ноут": "computer",
    "pc": "computer",
    "desktop": "computer",
    "колонк": "speaker",
    "динамик": "speaker",
    "speaker": "speaker",
    "телик": "tv",
    "телевизор": "tv",
    "tv": "tv",
    "планшет": "tablet",
    "ipad": "tablet",
    "tablet": "tablet",
}


def _format_ms(ms: int | None) -> str:
    total_sec = max(0, int((ms or 0) / 1000))
    mins, secs = divmod(total_sec, 60)
    return f"{mins}:{secs:02d}"


class SpotifyManager:
    def __init__(self):
        self.sp = None
        self.scope = SPOTIFY_SCOPES
        self.redirect_uri = SPOTIFY_REDIRECT_URI
        self.device_id = None
        self._cached_profile_name = ""

    @staticmethod
    def validate_client_id(client_id: str) -> tuple[bool, str]:
        cid = str(client_id or "").strip()
        if not cid:
            return False, "Введи Spotify Client ID из developer.spotify.com."
        if any(ch.isspace() for ch in cid):
            return False, "В Client ID не должно быть пробелов."
        if not re.fullmatch(r"[A-Fa-f0-9]{32}", cid):
            return False, "Client ID должен состоять из 32 hex-символов (буквы a-f и цифры 0-9)."
        return True, ""

    @staticmethod
    def format_auth_error(err) -> str:
        msg = str(err or "").strip()
        low = msg.lower()
        if "redirect_uri" in low or "redirect uri" in low:
            return f"Не совпадает Redirect URI. Добавь в Spotify Dashboard точно: {SPOTIFY_REDIRECT_URI}"
        if "invalid_client" in low or "invalid client" in low:
            return "Неверный Client ID. Проверь ID в Spotify Developer Dashboard."
        if "access_denied" in low:
            return "Доступ отклонён в браузере. Попробуй войти ещё раз и нажми «Разрешить»."
        if "403" in low or "not registered" in low or "whitelist" in low:
            return "Аккаунт не допущен к этому Spotify-приложению (ограничение Dev Mode). Используй свой Client ID."
        if "address already in use" in low or "8888" in low:
            return "Порт 8888 занят другим приложением. Освободи порт и повтори вход."
        if "connection" in low or "timeout" in low or "timed out" in low:
            return "Не удалось связаться со Spotify. Проверь интернет или VPN."
        return f"Ошибка авторизации Spotify: {msg[:140]}" if msg else "Ошибка авторизации Spotify."

    @staticmethod
    def _format_api_error(exc) -> str:
        status = getattr(exc, "http_status", None)
        msg = str(exc or "")
        low = msg.lower()
        if status == 403 and ("premium" in low or "restriction" in low):
            return "Для управления воспроизведением через Spotify API нужна подписка Spotify Premium."
        if status == 401 or "invalid_grant" in low or "token" in low and "expired" in low:
            return "Сессия Spotify истекла. Перепривяжи Spotify в настройках Акиры."
        if status == 404 and ("no active device" in low or "device not found" in low):
            return "Не нашла активное устройство Spotify. Открой Spotify на ПК, телефоне или в браузере."
        if status == 429:
            return "Spotify временно ограничил запросы. Попробуй через пару секунд."
        if "connection" in low or "timeout" in low or "timed out" in low:
            return "Не удалось достучаться до серверов Spotify. Проверь интернет или VPN."
        return "Не удалось выполнить команду в Spotify. Проверь, что плеер активен."

    def _load_client_id(self) -> str:
        cfg = load_config()
        cid = str(cfg.get("api_keys", {}).get("spotify_client_id", "") or "").strip()
        if cid:
            return cid
        return str(os.environ.get("AKIRA_SPOTIFY_CLIENT_ID", "") or "").strip()

    def _get_cache_path(self) -> str:
        cache_dir = get_user_data_path("cache")
        os.makedirs(cache_dir, exist_ok=True)
        new_path = os.path.join(cache_dir, ".spotify_cache")
        old_path = get_user_data_path(".spotify_cache")

        if os.path.exists(old_path) and not os.path.exists(new_path):
            try:
                shutil.move(old_path, new_path)
            except Exception as e:
                logger.warning("Spotify cache migration failed: %s", e)
        return new_path

    def is_authenticated(self) -> bool:
        cache_path = self._get_cache_path()
        if not os.path.exists(cache_path):
            return False
        client_id = self._load_client_id()
        if not client_id:
            return False
        try:
            auth_manager = SpotifyPKCE(
                client_id=client_id,
                redirect_uri=self.redirect_uri,
                scope=self.scope,
                cache_handler=CacheFileHandler(cache_path=cache_path),
                open_browser=False,
            )
            cached = auth_manager.cache_handler.get_cached_token()
            if not isinstance(cached, dict):
                return False
            return bool(cached.get("access_token") or cached.get("refresh_token"))
        except Exception as e:
            logger.debug("Spotify cached token check failed: %s", e)
            return False

    def disconnect(self) -> bool:
        removed = False
        for path in (self._get_cache_path(), get_user_data_path(".spotify_cache")):
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                    removed = True
                except Exception as e:
                    logger.warning("Spotify cache remove failed (%s): %s", path, e)
        self.sp = None
        self.device_id = None
        self._cached_profile_name = ""
        return removed or True

    def get_profile_display_name(self, allow_network: bool = False) -> str:
        if self._cached_profile_name:
            return self._cached_profile_name
        if not allow_network:
            return ""
        if not self._init_client():
            return ""
        try:
            profile = self.sp.current_user() or {}
            name = str(profile.get("display_name") or profile.get("id") or "").strip()
            self._cached_profile_name = name
            return name
        except Exception as e:
            logger.debug("Spotify profile fetch failed: %s", e)
            return ""

    def _init_client(self) -> bool:
        if self.sp is not None:
            return True

        client_id = self._load_client_id()
        if not client_id:
            return False

        cache_path = self._get_cache_path()
        if not os.path.exists(cache_path):
            return False

        try:
            auth_manager = SpotifyPKCE(
                client_id=client_id,
                redirect_uri=self.redirect_uri,
                scope=self.scope,
                cache_handler=CacheFileHandler(cache_path=cache_path),
                open_browser=False,
            )
            cached = auth_manager.cache_handler.get_cached_token()
            if not cached:
                return False
            token = auth_manager.get_access_token()
            if token:
                self.sp = spotipy.Spotify(
                    auth_manager=auth_manager,
                    requests_timeout=4,
                    retries=0,
                    status_retries=0,
                )
                return True
            return False
        except Exception as e:
            logger.error("[Spotify Init Error]: %s", e)
            return False

    def _is_spotify_installed(self):
        if sys.platform != "win32":
            which_sp = shutil.which("spotify")
            if which_sp:
                return which_sp

            for cand in (
                "/snap/bin/spotify",
                "/usr/bin/spotify",
                "/usr/local/bin/spotify",
                "/usr/share/spotify/spotify",
            ):
                if os.path.isfile(cand) and os.access(cand, os.X_OK):
                    return cand

            flatpak = shutil.which("flatpak")
            if flatpak:
                try:
                    res = subprocess.run([flatpak, "info", "com.spotify.Client"], capture_output=True, timeout=2.5)
                    if res.returncode == 0:
                        return "flatpak:com.spotify.Client"
                except Exception as e:
                    logger.debug("Flatpak Spotify check failed: %s", e)
            return None

        import winreg
        try:
            key = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"spotify\shell\open\command")
            val, _ = winreg.QueryValueEx(key, "")
            winreg.CloseKey(key)
            if val:
                match = re.search(r'"([^"]+Spotify\.exe)"', val, re.IGNORECASE)
                if match and os.path.exists(match.group(1)):
                    return match.group(1)
                exe_cand = val.split('"')[1] if '"' in val else val.split()[0]
                if os.path.exists(exe_cand):
                    return exe_cand
        except Exception as e:
            logger.debug("Windows registry spotify URI probe failed: %s", e)

        user_roaming = os.environ.get("APPDATA", "")
        user_local = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", "C:\\Program Files")
        prog_files_x86 = os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")

        candidate_paths = [
            os.path.join(user_roaming, "Spotify", "Spotify.exe"),
            os.path.join(user_local, "Microsoft", "WindowsApps", "Spotify.exe"),
            os.path.join(prog_files, "Spotify", "Spotify.exe"),
            os.path.join(prog_files_x86, "Spotify", "Spotify.exe"),
        ]

        windows_apps = os.path.join(user_local, "Microsoft", "WindowsApps")
        if os.path.exists(windows_apps):
            try:
                for entry in os.listdir(windows_apps):
                    if "spotify" in entry.lower():
                        full_p = os.path.join(windows_apps, entry, "Spotify.exe")
                        if os.path.exists(full_p):
                            candidate_paths.append(full_p)
            except Exception as e:
                logger.debug("WindowsApps Spotify scan failed: %s", e)

        for p in candidate_paths:
            if p and os.path.exists(p):
                return p

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                key = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Spotify.exe")
                val, _ = winreg.QueryValueEx(key, "")
                winreg.CloseKey(key)
                if val and os.path.exists(val):
                    return val
            except Exception as e:
                logger.debug("Windows Spotify App Paths probe failed: %s", e)

        return None

    def _launch_app(self) -> bool:
        installed_path = self._is_spotify_installed()
        if not installed_path:
            if sys.platform != "win32":
                return open_path("spotify:")
            return False

        if sys.platform != "win32":
            try:
                if installed_path == "flatpak:com.spotify.Client":
                    flatpak = shutil.which("flatpak") or "flatpak"
                    subprocess.Popen([flatpak, "run", "com.spotify.Client"], start_new_session=True)
                else:
                    subprocess.Popen([installed_path], start_new_session=True)
                return True
            except Exception as e:
                logger.debug("Linux Spotify exec launch failed (%s), trying URI: %s", installed_path, e)
                return open_path("spotify:")

        try:
            subprocess.Popen([installed_path])
            return True
        except Exception as e:
            logger.debug("Windows Spotify exe launch failed (%s): %s", installed_path, e)

        try:
            subprocess.Popen(["cmd", "/c", "start", "spotify:"], shell=True)
            return True
        except Exception as e:
            logger.warning("Spotify URI launch failed: %s", e)
            return False

    def _local_media_control(self, command: str) -> bool:
        cmd_map = {
            "play": ("play", "Play", "playpause"),
            "play_pause": ("play-pause", "PlayPause", "playpause"),
            "pause": ("pause", "Pause", "playpause"),
            "next": ("next", "Next", "nexttrack"),
            "previous": ("previous", "Previous", "prevtrack"),
        }
        entry = cmd_map.get(command)
        if not entry:
            return False
        pctl_cmd, dbus_method, win_key = entry

        if sys.platform != "win32":
            playerctl = shutil.which("playerctl")
            if playerctl:
                try:
                    res = subprocess.run(
                        [playerctl, "-p", "spotify", pctl_cmd],
                        capture_output=True,
                        timeout=2.0,
                    )
                    if res.returncode == 0:
                        return True
                except Exception as e:
                    logger.debug("playerctl spotify %s failed: %s", pctl_cmd, e)
            dbus_send = shutil.which("dbus-send")
            if dbus_send:
                try:
                    res = subprocess.run(
                        [
                            dbus_send,
                            "--print-reply",
                            "--dest=org.mpris.MediaPlayer2.spotify",
                            "/org/mpris/MediaPlayer2",
                            f"org.mpris.MediaPlayer2.Player.{dbus_method}",
                        ],
                        capture_output=True,
                        timeout=2.0,
                    )
                    if res.returncode == 0:
                        return True
                except Exception as e:
                    logger.debug("dbus-send spotify %s failed: %s", dbus_method, e)
            return False

        try:
            import pyautogui
            pyautogui.press(win_key)
            return True
        except Exception as e:
            logger.debug("Windows media key fallback %s failed: %s", win_key, e)
            return False

    def _is_local_spotify_reachable(self) -> bool:
        if sys.platform != "win32":
            playerctl = shutil.which("playerctl")
            if playerctl:
                try:
                    res = subprocess.run(
                        [playerctl, "-p", "spotify", "status"],
                        capture_output=True,
                        timeout=1.5,
                    )
                    if res.returncode == 0:
                        return True
                except Exception as e:
                    logger.debug("playerctl spotify reachability probe failed: %s", e)
            dbus_send = shutil.which("dbus-send")
            if dbus_send:
                try:
                    res = subprocess.run(
                        [
                            dbus_send,
                            "--print-reply",
                            "--dest=org.mpris.MediaPlayer2.spotify",
                            "/org/mpris/MediaPlayer2",
                            "org.freedesktop.DBus.Properties.Get",
                            "string:org.mpris.MediaPlayer2.Player",
                            "string:PlaybackStatus",
                        ],
                        capture_output=True,
                        timeout=1.5,
                    )
                    if res.returncode == 0:
                        return True
                except Exception as e:
                    logger.debug("dbus-send spotify reachability probe failed: %s", e)
            return False
        return bool(self._is_spotify_installed())

    def _local_open_uri(self, uri: str) -> bool:
        clean_uri = str(uri or "").strip()
        if not clean_uri:
            return False
        if sys.platform != "win32":
            dbus_send = shutil.which("dbus-send")
            if dbus_send:
                try:
                    res = subprocess.run(
                        [
                            dbus_send,
                            "--print-reply",
                            "--dest=org.mpris.MediaPlayer2.spotify",
                            "/org/mpris/MediaPlayer2",
                            "org.mpris.MediaPlayer2.Player.OpenUri",
                            f"string:{clean_uri}",
                        ],
                        capture_output=True,
                        timeout=2.5,
                    )
                    if res.returncode == 0:
                        return True
                except Exception as e:
                    logger.debug("dbus-send spotify OpenUri failed: %s", e)
            playerctl = shutil.which("playerctl")
            if playerctl:
                try:
                    res = subprocess.run(
                        [playerctl, "-p", "spotify", "open", clean_uri],
                        capture_output=True,
                        timeout=2.5,
                    )
                    if res.returncode == 0:
                        return True
                except Exception as e:
                    logger.debug("playerctl spotify open failed: %s", e)
            opened = open_path(clean_uri)
            if opened:
                time.sleep(0.8)
                self._local_media_control("play")
            return bool(opened)

        try:
            os.startfile(clean_uri)
            time.sleep(1.0)
            self._local_media_control("play")
            return True
        except Exception as e:
            logger.debug("Windows os.startfile spotify URI failed: %s", e)
        try:
            subprocess.Popen(["cmd", "/c", "start", "", clean_uri], shell=True)
            time.sleep(1.0)
            self._local_media_control("play")
            return True
        except Exception as e:
            logger.debug("Windows cmd start spotify URI failed: %s", e)
            return False

    def _start_playback(self, uris: list[str] | None = None, context_uri: str | None = None) -> None:
        kwargs = {}
        if self.device_id:
            kwargs["device_id"] = self.device_id
        if context_uri:
            kwargs["context_uri"] = context_uri
        elif uris:
            kwargs["uris"] = uris

        if self.device_id:
            try:
                self.sp.start_playback(**kwargs)
                return
            except Exception as e:
                err_low = str(e).lower()
                can_fallback = any(
                    marker in err_low
                    for marker in ("no_active_device", "not found", "404", "premium", "403", "restriction")
                )
                if not can_fallback:
                    raise
                logger.info("Spotify Connect start_playback unavailable (%s), falling back to local URI.", e)

        target_uri = context_uri or (uris[0] if uris else None)
        if target_uri and self._local_open_uri(target_uri):
            return
        if self._local_media_control("play"):
            return
        raise RuntimeError("Spotify открылся, но не удалось запустить воспроизведение на локальном устройстве.")

    @staticmethod
    def _extract_track_id_from_mpris(raw_trackid: str) -> str:
        val = str(raw_trackid or "").strip()
        if not val:
            return ""
        m = re.search(r"(?:spotify:track:|/track/)([A-Za-z0-9]{10,})", val)
        return m.group(1) if m else ""

    @staticmethod
    def _parse_dbus_mpris_properties(raw_out: str) -> dict | None:
        if not raw_out:
            return None
        status_m = re.search(r'string\s+"PlaybackStatus"\s+variant\s+string\s+"([^"]+)"', raw_out)
        status_txt = (status_m.group(1) if status_m else "").strip().lower()

        title_m = re.search(r'string\s+"xesam:title"\s+variant\s+string\s+"([^"]*)"', raw_out)
        title = (title_m.group(1) if title_m else "").strip()
        if not title:
            return None

        artist = ""
        art_block = re.search(r'string\s+"xesam:artist"\s+variant\s+array\s*\[(.*?)\]', raw_out, re.DOTALL)
        if art_block:
            artists = re.findall(r'string\s+"([^"]+)"', art_block.group(1))
            artist = ", ".join(a.strip() for a in artists if a.strip())

        album_m = re.search(r'string\s+"xesam:album"\s+variant\s+string\s+"([^"]*)"', raw_out)
        album = (album_m.group(1) if album_m else "").strip()

        tid_m = re.search(r'string\s+"mpris:trackid"\s+variant\s+(?:object\s+path|string)\s+"([^"]+)"', raw_out)
        raw_tid = (tid_m.group(1) if tid_m else "").strip()
        track_id = SpotifyManager._extract_track_id_from_mpris(raw_tid)

        len_m = re.search(r'string\s+"mpris:length"\s+variant\s+(?:u?int64)\s+(\d+)', raw_out)
        duration_ms = int(int(len_m.group(1)) / 1000) if len_m else 0

        pos_m = re.search(r'string\s+"Position"\s+variant\s+int64\s+(-?\d+)', raw_out)
        progress_ms = max(0, int(int(pos_m.group(1)) / 1000)) if pos_m else 0

        year_m = re.search(r'string\s+"xesam:contentCreated"\s+variant\s+string\s+"(\d{4})', raw_out)
        release_year = year_m.group(1) if year_m else ""

        return {
            "title": title,
            "artist": artist,
            "album": album,
            "release_year": release_year,
            "track_id": track_id,
            "mpris_trackid": raw_tid,
            "is_playing": status_txt == "playing",
            "progress_ms": progress_ms,
            "duration_ms": duration_ms,
            "device": "Локальный Spotify",
            "source": "mpris",
        }

    def _windows_local_now_playing(self) -> dict | None:
        if sys.platform != "win32":
            return None
        try:
            import ctypes
            import psutil

            user32 = ctypes.windll.user32
            spotify_pids = set()
            for proc in psutil.process_iter(["pid", "name"]):
                pname = str(proc.info.get("name") or "").lower()
                if pname == "spotify.exe":
                    spotify_pids.add(int(proc.info["pid"]))
            if not spotify_pids:
                return None

            found_title = {"text": ""}

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            def _enum_cb(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) not in spotify_pids:
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                txt = str(buf.value or "").strip()
                if txt and " - " in txt:
                    found_title["text"] = txt
                    return False
                return True

            user32.EnumWindows(_enum_cb, 0)
            raw_title = found_title["text"]
            if not raw_title or raw_title.lower() in ("spotify", "spotify free", "spotify premium"):
                return None
            artist, track = raw_title.split(" - ", 1)
            artist = artist.strip()
            track = track.strip()
            if not track:
                return None
            return {
                "title": track,
                "artist": artist,
                "album": "",
                "release_year": "",
                "track_id": "",
                "is_playing": True,
                "progress_ms": 0,
                "duration_ms": 0,
                "device": "Локальный Spotify",
                "source": "win_window",
            }
        except Exception as e:
            logger.debug("Windows Spotify window title probe failed: %s", e)
            return None

    def _local_now_playing(self) -> dict | None:
        if sys.platform == "win32":
            return self._windows_local_now_playing()
        else:
            playerctl = shutil.which("playerctl")
            if playerctl:
                try:
                    status_res = subprocess.run(
                        [playerctl, "-p", "spotify", "status"],
                        capture_output=True,
                        text=True,
                        timeout=2.0,
                    )
                    if status_res.returncode == 0:
                        status_txt = (status_res.stdout or "").strip().lower()
                        meta_res = subprocess.run(
                            [
                                playerctl,
                                "-p",
                                "spotify",
                                "metadata",
                                "--format",
                                "{{title}}|||{{artist}}|||{{album}}|||{{mpris:trackid}}|||{{mpris:length}}",
                            ],
                            capture_output=True,
                            text=True,
                            timeout=2.0,
                        )
                        if meta_res.returncode == 0:
                            parts = (meta_res.stdout or "").strip().split("|||")
                            title = parts[0].strip() if len(parts) > 0 else ""
                            artist = parts[1].strip() if len(parts) > 1 else ""
                            album = parts[2].strip() if len(parts) > 2 else ""
                            raw_tid = parts[3].strip() if len(parts) > 3 else ""
                            raw_len = parts[4].strip() if len(parts) > 4 else ""
                            duration_ms = int(int(raw_len) / 1000) if raw_len.isdigit() else 0
                            progress_ms = 0
                            try:
                                pos_res = subprocess.run(
                                    [playerctl, "-p", "spotify", "position"],
                                    capture_output=True,
                                    text=True,
                                    timeout=1.5,
                                )
                                if pos_res.returncode == 0 and (pos_res.stdout or "").strip():
                                    progress_ms = max(0, int(float(pos_res.stdout.strip()) * 1000))
                            except Exception as pos_exc:
                                logger.debug("playerctl position probe failed: %s", pos_exc)
                            if title:
                                return {
                                    "title": title,
                                    "artist": artist,
                                    "album": album,
                                    "release_year": "",
                                    "track_id": self._extract_track_id_from_mpris(raw_tid),
                                    "mpris_trackid": raw_tid,
                                    "is_playing": status_txt == "playing",
                                    "progress_ms": progress_ms,
                                    "duration_ms": duration_ms,
                                    "device": "Локальный Spotify",
                                    "source": "mpris",
                                }
                except Exception as e:
                    logger.debug("MPRIS playerctl now playing probe failed: %s", e)

            dbus_send = shutil.which("dbus-send")
            if dbus_send:
                try:
                    res = subprocess.run(
                        [
                            dbus_send,
                            "--print-reply",
                            "--dest=org.mpris.MediaPlayer2.spotify",
                            "/org/mpris/MediaPlayer2",
                            "org.freedesktop.DBus.Properties.GetAll",
                            "string:org.mpris.MediaPlayer2.Player",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=2.0,
                    )
                    if res.returncode == 0:
                        parsed = self._parse_dbus_mpris_properties(res.stdout or "")
                        if parsed:
                            return parsed
                except Exception as e:
                    logger.debug("MPRIS dbus-send now playing probe failed: %s", e)
        return None

    def _local_seek(self, position_ms: int | None = None, delta_ms: int | None = None) -> tuple[bool, int]:
        if sys.platform == "win32":
            return False, 0
        info = self._local_now_playing() or {}
        cur_ms = int(info.get("progress_ms") or 0)
        dur_ms = int(info.get("duration_ms") or 0)
        if delta_ms is not None:
            target_ms = max(0, cur_ms + int(delta_ms))
            effective_delta_ms = int(delta_ms)
        elif position_ms is not None:
            target_ms = max(0, int(position_ms))
            effective_delta_ms = target_ms - cur_ms
        else:
            return False, 0
        if dur_ms > 0:
            target_ms = min(target_ms, max(0, dur_ms - 1000))

        playerctl = shutil.which("playerctl")
        if playerctl:
            try:
                if delta_ms is not None:
                    sec = abs(int(delta_ms)) / 1000.0
                    sign = "+" if int(delta_ms) >= 0 else "-"
                    arg = f"{sec:.1f}{sign}"
                else:
                    arg = f"{target_ms / 1000.0:.1f}"
                res = subprocess.run(
                    [playerctl, "-p", "spotify", "position", arg],
                    capture_output=True,
                    timeout=2.0,
                )
                if res.returncode == 0:
                    return True, target_ms
            except Exception as e:
                logger.debug("playerctl spotify seek failed: %s", e)

        dbus_send = shutil.which("dbus-send")
        if dbus_send:
            try:
                raw_tid = str(info.get("mpris_trackid") or "").strip()
                if position_ms is not None and raw_tid.startswith("/"):
                    res = subprocess.run(
                        [
                            dbus_send,
                            "--print-reply",
                            "--dest=org.mpris.MediaPlayer2.spotify",
                            "/org/mpris/MediaPlayer2",
                            "org.mpris.MediaPlayer2.Player.SetPosition",
                            f"objpath:{raw_tid}",
                            f"int64:{int(target_ms) * 1000}",
                        ],
                        capture_output=True,
                        timeout=2.0,
                    )
                    if res.returncode == 0:
                        return True, target_ms
                res = subprocess.run(
                    [
                        dbus_send,
                        "--print-reply",
                        "--dest=org.mpris.MediaPlayer2.spotify",
                        "/org/mpris/MediaPlayer2",
                        "org.mpris.MediaPlayer2.Player.Seek",
                        f"int64:{int(effective_delta_ms) * 1000}",
                    ],
                    capture_output=True,
                    timeout=2.0,
                )
                if res.returncode == 0:
                    return True, target_ms
            except Exception as e:
                logger.debug("dbus-send spotify seek failed: %s", e)
        return False, 0

    def _ensure_ready(self, require_device: bool = True, launch_if_missing: bool = True) -> tuple[bool, str]:
        if not self._load_client_id():
            return False, "Подключи Spotify в настройках Акиры."
        if not self._init_client():
            return False, "Авторизуй Spotify в настройках Акиры (кнопка «Войти»)."
        if not require_device:
            return True, ""
        return self._ensure_active_device(launch_if_missing=launch_if_missing)

    def _ensure_active_device(self, launch_if_missing: bool = True) -> tuple[bool, str]:
        try:
            devices = (self.sp.devices() or {}).get("devices", [])
            if devices:
                active_dev = next((d for d in devices if d.get("is_active")), devices[0])
                self.device_id = active_dev.get("id")
                return True, ""

            if not launch_if_missing:
                return False, "Не нашла активное устройство Spotify. Открой Spotify на ПК, телефоне или в браузере."

            already_local = self._is_local_spotify_reachable()
            if already_local:
                self._local_media_control("play")
                for _ in range(2):
                    time.sleep(0.8)
                    devices = (self.sp.devices() or {}).get("devices", [])
                    if devices:
                        active_dev = next((d for d in devices if d.get("is_active")), devices[0])
                        self.device_id = active_dev.get("id")
                        return True, ""
                self.device_id = None
                return True, ""

            if not self._is_spotify_installed():
                return False, "Не нашла активное устройство Spotify. Открой Spotify в браузере, на телефоне или установи приложение на ПК."

            if not self._launch_app():
                return False, "Не удалось запустить приложение Spotify."

            for attempt in range(8):
                time.sleep(1.0)
                devices = (self.sp.devices() or {}).get("devices", [])
                if devices:
                    active_dev = next((d for d in devices if d.get("is_active")), devices[0])
                    self.device_id = active_dev.get("id")
                    return True, ""
                if attempt in (2, 5):
                    self._local_media_control("play")

            if self._is_local_spotify_reachable():
                self.device_id = None
                return True, ""

            return False, "Spotify открылся, но устройство ещё не появилось в сети. Нажми play один раз и повтори команду."
        except Exception as e:
            logger.warning("[Spotify Device Error]: %s", e)
            return False, self._format_api_error(e)

    def _ensure_active_device_async(self) -> bool:
        ok, _ = self._ensure_active_device(launch_if_missing=True)
        return ok

    def list_devices(self) -> tuple[list[dict], str]:
        ok, err = self._ensure_ready(require_device=False)
        if not ok:
            return [], err
        try:
            devices = (self.sp.devices() or {}).get("devices", [])
            return devices, ""
        except Exception as e:
            logger.warning("[Spotify List Devices Error]: %s", e)
            return [], self._format_api_error(e)

    def get_devices_text(self) -> str:
        devices, err = self.list_devices()
        if err:
            return err
        if not devices:
            return "Сейчас нет активных устройств Spotify. Открой приложение на ПК, телефоне или в браузере."
        lines = []
        for dev in devices:
            name = dev.get("name") or "Устройство"
            dev_type = dev.get("type") or ""
            mark = " (активно)" if dev.get("is_active") else ""
            lines.append(f"• {name} [{dev_type}]{mark}")
        return "Доступные устройства Spotify:\n" + "\n".join(lines)

    def transfer_playback_to(self, target_query: str) -> str:
        devices, err = self.list_devices()
        if err:
            return err
        if not devices:
            return "Сейчас нет доступных устройств Spotify для переключения."

        q = str(target_query or "").strip().lower()
        target_type = ""
        for alias, canonical in _DEVICE_TYPE_ALIASES.items():
            if alias in q:
                target_type = canonical
                break

        chosen = None
        if q:
            for dev in devices:
                name_low = str(dev.get("name") or "").lower()
                if q in name_low or name_low in q:
                    chosen = dev
                    break
        if chosen is None and target_type:
            for dev in devices:
                if str(dev.get("type") or "").lower() == target_type:
                    chosen = dev
                    break
        if chosen is None and q:
            names = [str(d.get("name") or "").lower() for d in devices]
            best = difflib.get_close_matches(q, names, n=1, cutoff=0.45)
            if best:
                chosen = next((d for d in devices if str(d.get("name") or "").lower() == best[0]), None)

        if chosen is None:
            available = ", ".join(str(d.get("name") or "?") for d in devices)
            return f"Не нашла устройство «{target_query}». Доступны: {available}."

        try:
            self.sp.transfer_playback(device_id=chosen["id"], force_play=True)
            self.device_id = chosen["id"]
            return f"Переключила Spotify на «{chosen.get('name', 'устройство')}»."
        except Exception as e:
            logger.warning("[Spotify Transfer Error]: %s", e)
            return self._format_api_error(e)

    def _find_user_playlist(self, query: str) -> dict | None:
        q = str(query or "").strip().lower()
        if not q:
            return None
        try:
            res = self.sp.current_user_playlists(limit=50) or {}
            items = [p for p in (res.get("items") or []) if isinstance(p, dict) and p.get("uri")]
        except Exception as e:
            logger.debug("Spotify user playlists fetch failed: %s", e)
            return None
        if not items:
            return None

        for pl in items:
            name_low = str(pl.get("name") or "").strip().lower()
            if name_low == q:
                return pl
        for pl in items:
            name_low = str(pl.get("name") or "").strip().lower()
            if q in name_low or name_low in q:
                return pl

        names = [str(pl.get("name") or "").strip().lower() for pl in items]
        matches = difflib.get_close_matches(q, names, n=1, cutoff=0.45)
        if matches:
            return next((pl for pl in items if str(pl.get("name") or "").strip().lower() == matches[0]), None)
        return None

    def play_playlist(self, query: str) -> str:
        ok, err = self._ensure_ready(require_device=True)
        if not ok:
            return err

        try:
            user_pl = self._find_user_playlist(query)
            if user_pl:
                self._start_playback(context_uri=user_pl["uri"])
                return f"Включаю твой плейлист «{user_pl.get('name', query)}» в Spotify"

            res = self.sp.search(q=query, limit=3, type="playlist") or {}
            playlists = [p for p in (res.get("playlists", {}).get("items") or []) if isinstance(p, dict) and p.get("uri")]
            if playlists:
                pl = playlists[0]
                self._start_playback(context_uri=pl["uri"])
                return f"Включаю плейлист «{pl.get('name', query)}» в Spotify"
            return f"Не нашла плейлист «{query}» в Spotify."
        except Exception as e:
            logger.error("[Spotify Playlist Error]: %s", e)
            return self._format_api_error(e)

    def play_album(self, query: str) -> str:
        ok, err = self._ensure_ready(require_device=True)
        if not ok:
            return err

        try:
            res = self.sp.search(q=query, limit=3, type="album") or {}
            albums = [a for a in (res.get("albums", {}).get("items") or []) if isinstance(a, dict) and a.get("uri")]
            if albums:
                alb = albums[0]
                artists = ", ".join(a.get("name", "") for a in (alb.get("artists") or []) if a.get("name"))
                self._start_playback(context_uri=alb["uri"])
                suffix = f" — {artists}" if artists else ""
                return f"Включаю альбом «{alb.get('name', query)}»{suffix} в Spotify"
            return f"Не нашла альбом «{query}» в Spotify."
        except Exception as e:
            logger.error("[Spotify Album Error]: %s", e)
            return self._format_api_error(e)

    def play_favorites(self) -> str:
        ok, err = self._ensure_ready(require_device=True)
        if not ok:
            return err

        try:
            saved = self.sp.current_user_saved_tracks(limit=50) or {}
            items = saved.get("items") or []
            uris = [
                item["track"]["uri"]
                for item in items
                if isinstance(item, dict) and isinstance(item.get("track"), dict) and item["track"].get("uri")
            ]
            if not uris:
                return "В твоей библиотеке Spotify пока нет любимых треков."
            random.shuffle(uris)
            self._start_playback(uris=uris[:40])
            return "Включаю твои любимые треки в Spotify"
        except Exception as e:
            logger.error("[Spotify Favorites Error]: %s", e)
            return self._format_api_error(e)

    def play_query(self, query: str, content_type: str | None = None) -> str:
        clean_q = str(query or "").strip()
        if not clean_q:
            return self.play_my_wave()

        if content_type == "playlist":
            return self.play_playlist(clean_q)
        if content_type == "album":
            return self.play_album(clean_q)

        ok, err = self._ensure_ready(require_device=True)
        if not ok:
            return err

        try:
            res = self.sp.search(q=clean_q, limit=3, type="track,artist,album,playlist") or {}
            tracks = [t for t in (res.get("tracks", {}).get("items") or []) if isinstance(t, dict) and t.get("uri")]
            if tracks:
                tr = tracks[0]
                artists = ", ".join(a.get("name", "") for a in (tr.get("artists") or []) if a.get("name"))
                self._start_playback(uris=[tr["uri"]])
                suffix = f" — {artists}" if artists else ""
                return f"Включаю «{tr.get('name', clean_q)}»{suffix} в Spotify"

            artists = [a for a in (res.get("artists", {}).get("items") or []) if isinstance(a, dict) and a.get("uri")]
            if artists:
                art = artists[0]
                self._start_playback(context_uri=art["uri"])
                return f"Включаю исполнителя {art.get('name', clean_q)} в Spotify"

            albums = [a for a in (res.get("albums", {}).get("items") or []) if isinstance(a, dict) and a.get("uri")]
            if albums:
                alb = albums[0]
                self._start_playback(context_uri=alb["uri"])
                return f"Включаю альбом «{alb.get('name', clean_q)}» в Spotify"

            playlists = [p for p in (res.get("playlists", {}).get("items") or []) if isinstance(p, dict) and p.get("uri")]
            if playlists:
                pl = playlists[0]
                self._start_playback(context_uri=pl["uri"])
                return f"Включаю плейлист «{pl.get('name', clean_q)}» в Spotify"

            return f"Ничего не нашла в Spotify по запросу «{clean_q}»."
        except Exception as e:
            logger.error("[Spotify Play Error]: %s", e)
            return self._format_api_error(e)

    def play_my_wave(self) -> str:
        ok, err = self._ensure_ready(require_device=True)
        if not ok:
            return err

        try:
            saved = self.sp.current_user_saved_tracks(limit=30) or {}
            items = [
                it for it in (saved.get("items") or [])
                if isinstance(it, dict) and isinstance(it.get("track"), dict) and it["track"].get("uri")
            ]

            uris: list[str] = []
            seen: set[str] = set()

            if items:
                saved_uris = [it["track"]["uri"] for it in items]
                random.shuffle(saved_uris)

                rec_uris: list[str] = []
                try:
                    seed_ids = [
                        it["track"]["id"]
                        for it in random.sample(items, min(3, len(items)))
                        if it["track"].get("id")
                    ]
                    if seed_ids and hasattr(self.sp, "recommendations"):
                        recs = self.sp.recommendations(seed_tracks=seed_ids, limit=20) or {}
                        rec_uris = [t["uri"] for t in (recs.get("tracks") or []) if isinstance(t, dict) and t.get("uri")]
                except Exception as rec_exc:
                    logger.debug("Spotify recommendations unavailable, using library fallback: %s", rec_exc)

                for uri in saved_uris[:8] + rec_uris + saved_uris[8:]:
                    if uri not in seen:
                        seen.add(uri)
                        uris.append(uri)

            if len(uris) < 10 and hasattr(self.sp, "current_user_top_tracks"):
                try:
                    top = self.sp.current_user_top_tracks(limit=20) or {}
                    for tr in (top.get("items") or []):
                        uri = tr.get("uri") if isinstance(tr, dict) else None
                        if uri and uri not in seen:
                            seen.add(uri)
                            uris.append(uri)
                except Exception as top_exc:
                    logger.debug("Spotify top tracks fallback skipped: %s", top_exc)

            if uris:
                random.shuffle(uris)
                self._start_playback(uris=uris[:30])
                return "Включаю твою волну в Spotify"

            try:
                pl_res = self.sp.current_user_playlists(limit=10) or {}
                pls = [p for p in (pl_res.get("items") or []) if isinstance(p, dict) and p.get("uri")]
                if pls:
                    picked = random.choice(pls)
                    self._start_playback(context_uri=picked["uri"])
                    return f"Включаю плейлист «{picked.get('name', 'Spotify')}»"
            except Exception as pl_exc:
                logger.debug("Spotify playlist wave fallback skipped: %s", pl_exc)

            return "В библиотеке Spotify пока пусто. Лайкни пару треков или назови конкретного исполнителя."
        except Exception as e:
            logger.error("[Spotify Wave Error]: %s", e)
            return self._format_api_error(e)

    def play_track_list(self, track_queries: list[str], mood_label: str = "") -> str:
        ok, err = self._ensure_ready(require_device=True)
        if not ok:
            return err

        resolved_uris: list[str] = []
        resolved_titles: list[str] = []
        seen: set[str] = set()

        for raw_q in (track_queries or [])[:12]:
            q = str(raw_q or "").strip()
            if not q:
                continue
            try:
                res = self.sp.search(q=q, limit=1, type="track") or {}
                items = res.get("tracks", {}).get("items") or []
                if items and isinstance(items[0], dict) and items[0].get("uri"):
                    uri = items[0]["uri"]
                    if uri not in seen:
                        seen.add(uri)
                        resolved_uris.append(uri)
                        artists = ", ".join(a.get("name", "") for a in (items[0].get("artists") or []) if a.get("name"))
                        title = items[0].get("name") or q
                        resolved_titles.append(f"«{title}» — {artists}" if artists else f"«{title}»")
            except Exception as e:
                logger.debug("Spotify mood track lookup failed (%s): %s", q, e)

        if not resolved_uris:
            return "Не удалось подобрать треки в Spotify по этому запросу."

        try:
            self._start_playback(uris=resolved_uris)
            label = f" ({mood_label})" if mood_label else ""
            preview = ", ".join(resolved_titles[:3])
            return f"Собрала подборку в Spotify{label}: {preview} и ещё {max(0, len(resolved_uris) - 3)}." if len(resolved_uris) > 3 else f"Включаю подборку в Spotify{label}: {preview}."
        except Exception as e:
            logger.error("[Spotify Mood Playback Error]: %s", e)
            return self._format_api_error(e)

    def add_to_queue(self, query: str) -> str:
        clean_q = str(query or "").strip()
        if not clean_q:
            return "Назови трек, который нужно поставить следующим в очередь."

        ok, err = self._ensure_ready(require_device=True)
        if not ok:
            return err

        try:
            res = self.sp.search(q=clean_q, limit=1, type="track") or {}
            tracks = [t for t in (res.get("tracks", {}).get("items") or []) if isinstance(t, dict) and t.get("uri")]
            if not tracks:
                return f"Не нашла трек «{clean_q}» в Spotify."
            tr = tracks[0]
            artists = ", ".join(a.get("name", "") for a in (tr.get("artists") or []) if a.get("name"))
            self.sp.add_to_queue(tr["uri"], device_id=self.device_id)
            suffix = f" — {artists}" if artists else ""
            return f"Добавила в очередь Spotify: «{tr.get('name', clean_q)}»{suffix}"
        except Exception as e:
            logger.error("[Spotify Queue Error]: %s", e)
            return self._format_api_error(e)

    @staticmethod
    def _is_premium_required_error(exc: Exception) -> bool:
        status = getattr(exc, "http_status", None)
        low = str(exc or "").lower()
        if status == 403 and ("premium" in low or "subscription" in low):
            return True
        if "403" in low and ("premium" in low or "active premium subscription" in low):
            return True
        return False

    def _mark_premium_blocked(self, exc: Exception) -> None:
        import logging

        self._premium_blocked_until = time.monotonic() + 1800.0
        if not getattr(self, "_premium_warned", False):
            self._premium_warned = True
            logger.warning(
                "[Spotify]: Требуется активная подписка Premium для Web API плеера — "
                "приостанавливаю опрос /v1/me/player на 30 мин и использую локальный режим (%s)",
                str(exc)[:140],
            )
            try:
                logging.getLogger("spotipy.client").setLevel(logging.CRITICAL)
            except Exception:
                pass

    def _is_premium_polling_blocked(self) -> bool:
        until = float(getattr(self, "_premium_blocked_until", 0.0) or 0.0)
        if until <= 0.0:
            return False
        if time.monotonic() >= until:
            self._premium_blocked_until = 0.0
            self._premium_warned = False
            return False
        return True

    def get_currently_playing(self) -> dict | None:
        api_info = None
        if not self._is_premium_polling_blocked() and self._init_client():
            try:
                pb = self.sp.current_playback()
                item = pb.get("item") if isinstance(pb, dict) else None
                if item and isinstance(item, dict):
                    artists = ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name"))
                    album_obj = item.get("album") or {}
                    album = str(album_obj.get("name") or "").strip()
                    release_date = str(album_obj.get("release_date") or "").strip()
                    release_year = release_date[:4] if len(release_date) >= 4 and release_date[:4].isdigit() else ""
                    device = str((pb.get("device") or {}).get("name") or "").strip()
                    api_info = {
                        "title": str(item.get("name") or "").strip(),
                        "artist": artists,
                        "album": album,
                        "release_year": release_year,
                        "track_id": str(item.get("id") or "").strip(),
                        "is_playing": bool(pb.get("is_playing")),
                        "progress_ms": int(pb.get("progress_ms") or 0),
                        "duration_ms": int(item.get("duration_ms") or 0),
                        "device": device,
                        "source": "api",
                    }
                    if api_info["is_playing"] and api_info["title"]:
                        return api_info
            except Exception as e:
                if self._is_premium_required_error(e):
                    self._mark_premium_blocked(e)
                else:
                    logger.debug("Spotify current_playback failed, trying local fallback: %s", e)
        local_info = self._local_now_playing()
        if local_info and local_info.get("is_playing") and local_info.get("title"):
            return local_info
        return api_info or local_info

    def get_currently_playing_text(self) -> str:
        info = self.get_currently_playing()
        if not info or not info.get("title"):
            return "Сейчас в Spotify ничего не играет."
        state_word = "Сейчас играет" if info.get("is_playing") else "На паузе"
        artist_part = f" — {info['artist']}" if info.get("artist") else ""
        details = []
        if info.get("album"):
            details.append(f"альбом «{info['album']}»")
        if info.get("duration_ms"):
            details.append(f"{_format_ms(info.get('progress_ms'))} / {_format_ms(info.get('duration_ms'))}")
        extra = f" ({', '.join(details)})" if details else ""
        return f"{state_word} «{info['title']}»{artist_part}{extra}."

    def get_prompt_context(self) -> str:
        info = self.get_currently_playing()
        if not info or not info.get("title"):
            return ""
        artist = f" — {info['artist']}" if info.get("artist") else ""
        album = f", альбом «{info['album']}»" if info.get("album") else ""
        return f"[Сейчас в Spotify у пользователя играет: «{info['title']}»{artist}{album}]"

    def toggle_pause(self) -> str:
        if self._init_client():
            try:
                state = self.sp.current_playback()
                if state and state.get("is_playing"):
                    self.sp.pause_playback()
                    return "Пауза"
                if state:
                    self.sp.start_playback()
                    return "Продолжаю воспроизведение"
            except Exception as e:
                logger.debug("Spotify API toggle_pause failed, trying local fallback: %s", e)
        if self._local_media_control("play_pause"):
            return ""
        return "Не удалось переключить паузу в Spotify."

    def stop(self) -> str:
        if self._init_client():
            try:
                self.sp.pause_playback()
                return "Выключаю музыку"
            except Exception as e:
                logger.debug("Spotify API stop pause failed, trying local fallback: %s", e)
        self._local_media_control("pause")
        return "Выключаю музыку"

    def next_track(self) -> str:
        if self._init_client():
            try:
                self.sp.next_track()
                return ""
            except Exception as e:
                logger.debug("Spotify API next_track failed, trying local fallback: %s", e)
        self._local_media_control("next")
        return ""

    def prev_track(self) -> str:
        if self._init_client():
            try:
                self.sp.previous_track()
                return ""
            except Exception as e:
                logger.debug("Spotify API prev_track failed, trying local fallback: %s", e)
        self._local_media_control("previous")
        return ""

    def _resolve_current_track_id_and_name(self) -> tuple[str, str]:
        try:
            current = self.sp.current_user_playing_track()
            if current and current.get("item") and current["item"].get("id"):
                return str(current["item"]["id"]), str(current["item"].get("name") or "трек")
        except Exception as e:
            logger.debug("Spotify current_user_playing_track failed: %s", e)

        local = self._local_now_playing()
        if local and local.get("title"):
            tid = str(local.get("track_id") or "").strip()
            title = str(local.get("title") or "трек").strip()
            artist = str(local.get("artist") or "").strip()
            if tid:
                return tid, title
            try:
                q = f"{title} {artist}".strip()
                res = self.sp.search(q=q, limit=1, type="track") or {}
                items = res.get("tracks", {}).get("items") or []
                if items and isinstance(items[0], dict) and items[0].get("id"):
                    return str(items[0]["id"]), str(items[0].get("name") or title)
            except Exception as se:
                logger.debug("Spotify fallback track_id search failed: %s", se)
        return "", ""

    def like_current(self) -> tuple[bool, str]:
        ok, err = self._ensure_ready(require_device=False)
        if not ok:
            return False, err
        try:
            track_id, track_name = self._resolve_current_track_id_and_name()
            if track_id:
                self.sp.current_user_saved_tracks_add([track_id])
                return True, f"Добавила «{track_name}» в любимые Spotify."
            return False, "Сейчас в Spotify ничего не играет, чтобы поставить лайк."
        except Exception as e:
            logger.error("[Spotify Like Error]: %s", e)
            return False, self._format_api_error(e)

    def unlike_current(self) -> tuple[bool, str]:
        ok, err = self._ensure_ready(require_device=False)
        if not ok:
            return False, err
        try:
            track_id, track_name = self._resolve_current_track_id_and_name()
            if track_id:
                self.sp.current_user_saved_tracks_delete([track_id])
                return True, f"Убрала «{track_name}» из любимых Spotify."
            return False, "Сейчас в Spotify ничего не играет."
        except Exception as e:
            logger.error("[Spotify Unlike Error]: %s", e)
            return False, self._format_api_error(e)

    def set_shuffle(self, state: bool = True) -> str:
        ok, err = self._ensure_ready(require_device=True, launch_if_missing=False)
        if not ok:
            return err
        try:
            self.sp.shuffle(bool(state), device_id=self.device_id)
            return "Перемешивание в Spotify включено." if state else "Перемешивание в Spotify выключено."
        except Exception as e:
            logger.error("[Spotify Shuffle Error]: %s", e)
            return self._format_api_error(e)

    def set_repeat(self, mode: str = "track") -> str:
        target_mode = mode if mode in ("track", "context", "off") else "track"
        ok, err = self._ensure_ready(require_device=True, launch_if_missing=False)
        if not ok:
            return err
        try:
            self.sp.repeat(target_mode, device_id=self.device_id)
            labels = {
                "track": "Поставила текущий трек на повтор.",
                "context": "Включила повтор плейлиста.",
                "off": "Выключила повтор в Spotify.",
            }
            return labels[target_mode]
        except Exception as e:
            logger.error("[Spotify Repeat Error]: %s", e)
            return self._format_api_error(e)

    def seek_position(self, position_ms: int | None = None, delta_ms: int | None = None) -> str:
        if position_ms is None and delta_ms is None:
            return "Укажи, куда перемотать трек."

        ok, err = self._ensure_ready(require_device=True, launch_if_missing=False)
        if ok and self.device_id:
            try:
                pb = self.sp.current_playback() or {}
                duration_ms = int(((pb.get("item") or {}).get("duration_ms")) or 0)
                current_ms = int(pb.get("progress_ms") or 0)
                if delta_ms is not None:
                    target_ms = current_ms + int(delta_ms)
                else:
                    target_ms = int(position_ms)
                target_ms = max(0, target_ms)
                if duration_ms > 0:
                    target_ms = min(target_ms, max(0, duration_ms - 1000))
                self.sp.seek_track(target_ms, device_id=self.device_id)
                return f"Перемотала трек на {_format_ms(target_ms)}."
            except Exception as e:
                logger.info("Spotify API seek_track failed (%s), trying local MPRIS seek.", e)

        local_ok, local_target_ms = self._local_seek(position_ms=position_ms, delta_ms=delta_ms)
        if local_ok:
            return f"Перемотала трек на {_format_ms(local_target_ms)}."
        return err if not ok else "Не удалось перемотать трек в Spotify."

    def set_volume(self, volume_percent: int) -> str:
        ok, err = self._ensure_ready(require_device=True, launch_if_missing=False)
        if not ok:
            return err
        vol = max(0, min(100, int(volume_percent)))
        try:
            self.sp.volume(vol, device_id=self.device_id)
            return f"Громкость Spotify: {vol}%."
        except Exception as e:
            logger.error("[Spotify Volume Error]: %s", e)
            return self._format_api_error(e)
