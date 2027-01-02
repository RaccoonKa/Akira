import re
import shutil
import subprocess
import sys
from typing import Any

from core.logger import get_logger

logger = get_logger("browser_media")

_EXCLUDED_PLAYERS = (
    "vlc",
    "mpv",
    "totem",
    "celluloid",
    "smplayer",
    "spotify",
    "rhythmbox",
    "audacious",
)

_BROWSER_PLAYER_HINTS = (
    "firefox",
    "chromium",
    "chrome",
    "yandex",
    "brave",
    "opera",
    "vivaldi",
    "edge",
    "msedge",
    "zen",
    "librewolf",
    "plasma-browser-integration",
)

_VIDEO_URL_MARKERS = (
    "youtube.com/watch",
    "youtu.be/",
    "twitch.tv",
    "vk.com/video",
    "vkvideo.ru",
    "rutube.ru",
    "kinopoisk.ru",
    "netflix.com",
    "tiktok.com",
    "vimeo.com",
    "kick.com",
)

_VIDEO_TITLE_MARKERS = (
    "youtube",
    "twitch",
    "rutube",
    "кинопоиск",
    "netflix",
    "tiktok",
)

_YANDEX_MUSIC_PAGE_BOILERPLATE = (
    "собираем музыку и подкасты",
    "слушать онлайн",
    "моя волна",
    "главная",
    "коллекция",
    "яндекс музыка",
    "yandex music",
)

_BROWSER_SUFFIX_RE = re.compile(
    r"\s*[-—–|]\s*(?:Mozilla Firefox|Google Chrome|Chromium|Yandex Browser|Яндекс\.?\s*Браузер|"
    r"Microsoft Edge|Brave|Opera|Vivaldi|Zen Browser)\s*$",
    re.IGNORECASE,
)

_YANDEX_MUSIC_SUFFIX_RE = re.compile(
    r"\s*[-—–|]\s*(?:Яндекс\s*Музыка|Yandex\s*Music)\s*$",
    re.IGNORECASE,
)


def _is_excluded_player(player_name: str) -> bool:
    low = str(player_name or "").strip().lower()
    if not low:
        return True
    return any(low == ex or low.startswith(f"{ex}.") for ex in _EXCLUDED_PLAYERS)


def _is_browser_player(player_name: str) -> bool:
    low = str(player_name or "").strip().lower()
    return any(hint in low for hint in _BROWSER_PLAYER_HINTS)


def _is_video_stream(url: str, title: str, album: str) -> bool:
    low_url = str(url or "").strip().lower()
    if low_url:
        if "music.yandex" in low_url or "music.youtube" in low_url or "open.spotify" in low_url:
            return False
        if any(m in low_url for m in _VIDEO_URL_MARKERS):
            return True
    low_title = str(title or "").strip().lower()
    low_album = str(album or "").strip().lower()
    if any(m in low_title or m in low_album for m in _VIDEO_TITLE_MARKERS):
        if "music.yandex" not in low_url and "music.youtube" not in low_url:
            return True
    return False


def _detect_source_tag(player_name: str, url: str, album: str, title: str) -> str:
    combined = f"{player_name} {url} {album} {title}".lower()
    if "music.yandex" in combined or "яндекс музык" in combined or "yandex music" in combined:
        return "yandex_music"
    if "open.spotify" in combined:
        return "spotify"
    return "yandex_music"


def parse_playerctl_lines(raw_output: str) -> dict[str, Any] | None:
    best_playing: dict[str, Any] | None = None
    best_paused: dict[str, Any] | None = None

    for line in str(raw_output or "").splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        while len(parts) < 6:
            parts.append("")
        player_name, status, artist, title, album, url = [p.strip() for p in parts[:6]]
        if _is_excluded_player(player_name):
            continue
        if not _is_browser_player(player_name) and "music.yandex" not in url.lower():
            continue
        if _is_video_stream(url, title, album):
            continue

        clean_title = _YANDEX_MUSIC_SUFFIX_RE.sub("", title).strip()
        clean_artist = artist.strip()
        if not clean_title or not clean_artist:
            continue
        if clean_title.lower() in _YANDEX_MUSIC_PAGE_BOILERPLATE:
            continue

        is_playing = status.lower() == "playing"
        source = _detect_source_tag(player_name, url, album, title)
        entry = {
            "is_playing": is_playing,
            "title": clean_title,
            "artist": clean_artist,
            "artists": [a.strip() for a in re.split(r"[,;&]", clean_artist) if a.strip()] or [clean_artist],
            "album": album,
            "source": source,
            "via_browser": True,
        }
        if is_playing:
            if "music.yandex" in url.lower():
                return entry
            if best_playing is None:
                best_playing = entry
        elif best_paused is None:
            best_paused = entry

    return best_playing or best_paused


def _probe_linux_playerctl() -> dict[str, Any] | None:
    exe = shutil.which("playerctl")
    if not exe:
        return None
    try:
        res = subprocess.run(
            [
                exe,
                "-a",
                "metadata",
                "--format",
                "{{playerName}}\t{{status}}\t{{artist}}\t{{title}}\t{{album}}\t{{xesam:url}}",
            ],
            capture_output=True,
            text=True,
            timeout=1.2,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        return parse_playerctl_lines(res.stdout)
    except Exception as exc:
        logger.debug("playerctl browser media probe skipped: %s", exc)
        return None


def _extract_gdbus_string(blob: str, key: str) -> str:
    m = re.search(rf"'{re.escape(key)}':\s*<(?:@as\s*)?\[?'([^']+)'", blob)
    if m:
        return m.group(1).strip()
    return ""


def _probe_linux_gdbus() -> dict[str, Any] | None:
    gdbus = shutil.which("gdbus")
    if not gdbus:
        return None
    try:
        names_res = subprocess.run(
            [
                gdbus,
                "call",
                "--session",
                "--dest",
                "org.freedesktop.DBus",
                "--object-path",
                "/org/freedesktop/DBus",
                "--method",
                "org.freedesktop.DBus.ListNames",
            ],
            capture_output=True,
            text=True,
            timeout=1.2,
        )
        if names_res.returncode != 0:
            return None
        bus_names = re.findall(r"org\.mpris\.MediaPlayer2\.[A-Za-z0-9_.-]+", names_res.stdout)
        lines: list[str] = []
        for bus_name in bus_names:
            short_name = bus_name.replace("org.mpris.MediaPlayer2.", "", 1)
            if _is_excluded_player(short_name) or not _is_browser_player(short_name):
                continue
            props_res = subprocess.run(
                [
                    gdbus,
                    "call",
                    "--session",
                    "--dest",
                    bus_name,
                    "--object-path",
                    "/org/mpris/MediaPlayer2",
                    "--method",
                    "org.freedesktop.DBus.Properties.GetAll",
                    "org.mpris.MediaPlayer2.Player",
                ],
                capture_output=True,
                text=True,
                timeout=1.2,
            )
            if props_res.returncode != 0:
                continue
            out = props_res.stdout
            status_m = re.search(r"'PlaybackStatus':\s*<'([^']+)'>", out)
            status = status_m.group(1) if status_m else ""
            title = _extract_gdbus_string(out, "xesam:title")
            artist = _extract_gdbus_string(out, "xesam:artist")
            album = _extract_gdbus_string(out, "xesam:album")
            url = _extract_gdbus_string(out, "xesam:url")
            lines.append(f"{short_name}\t{status}\t{artist}\t{title}\t{album}\t{url}")
        if not lines:
            return None
        return parse_playerctl_lines("\n".join(lines))
    except Exception as exc:
        logger.debug("gdbus browser media probe skipped: %s", exc)
        return None


def parse_yandex_browser_window_title(window_title: str) -> dict[str, Any] | None:
    raw = str(window_title or "").strip()
    if not raw:
        return None
    low = raw.lower()
    stripped = _BROWSER_SUFFIX_RE.sub("", raw).strip()

    if "яндекс музыка" in low or "yandex music" in low:
        stripped = _YANDEX_MUSIC_SUFFIX_RE.sub("", stripped).strip()
        if not stripped:
            return None
        stripped_low = stripped.lower()
        if any(bp in stripped_low for bp in _YANDEX_MUSIC_PAGE_BOILERPLATE):
            return None

        parts = [p.strip() for p in re.split(r"\s+[—–-]\s+", stripped, maxsplit=1) if p.strip()]
        if len(parts) < 2:
            return None

        title, artist = parts[0], parts[1]
        if not title or not artist:
            return None
        return {
            "is_playing": True,
            "title": title,
            "artist": artist,
            "artists": [a.strip() for a in re.split(r"[,;&]", artist) if a.strip()] or [artist],
            "album": "",
            "source": "yandex_music",
            "via_browser": True,
        }

    if " • " in stripped and any(b in low for b in ("firefox", "chrome", "chromium", "edge", "brave", "opera", "vivaldi", "yandex", "spotify")):
        parts = [p.strip() for p in stripped.split(" • ", maxsplit=1) if p.strip()]
        if len(parts) == 2 and parts[0] and parts[1]:
            title, artist = parts[0], parts[1]
            return {
                "is_playing": True,
                "title": title,
                "artist": artist,
                "artists": [a.strip() for a in re.split(r"[,;&]", artist) if a.strip()] or [artist],
                "album": "",
                "source": "spotify",
                "via_browser": True,
            }

    return None


def _probe_windows_browser_titles() -> dict[str, Any] | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        found: list[dict[str, Any]] = []

        def _enum_cb(hwnd, _lparam):
            if not ctypes.windll.user32.IsWindowVisible(hwnd):
                return True
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buff = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buff, length + 1)
            parsed = parse_yandex_browser_window_title(buff.value)
            if parsed is not None:
                found.append(parsed)
                return False
            return True

        cb_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        ctypes.windll.user32.EnumWindows(cb_type(_enum_cb), 0)
        return found[0] if found else None
    except Exception as exc:
        logger.debug("Windows browser media title probe skipped: %s", exc)
        return None


def get_browser_now_playing() -> dict[str, Any] | None:
    if sys.platform == "win32":
        return _probe_windows_browser_titles()
    res = _probe_linux_playerctl()
    if res is not None:
        return res
    return _probe_linux_gdbus()
