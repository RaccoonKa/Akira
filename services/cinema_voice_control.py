import re
import threading
import time
from typing import Any

from core.logger import get_logger
from core.utils.config import load_config

logger = get_logger("cinema_voice")

_MAX_COMMAND_WORDS = 5

_EXACT_COMMANDS: dict[str, tuple[str, dict[str, Any]]] = {
    "пауза": ("pause", {}),
    "стоп": ("pause", {}),
    "на паузу": ("pause", {}),
    "поставь на паузу": ("pause", {}),
    "подожди": ("pause", {}),
    "приостанови": ("pause", {}),
    "тормози": ("pause", {}),
    "продолжай": ("resume", {}),
    "продолжить": ("resume", {}),
    "дальше": ("resume", {}),
    "поехали": ("resume", {}),
    "играй": ("resume", {}),
    "пуск": ("resume", {}),
    "возобнови": ("resume", {}),
    "сними с паузы": ("resume", {}),
    "убери паузу": ("resume", {}),
    "включи обратно": ("resume", {}),
    "назад": ("seek", {"direction": "backward", "seconds": 10}),
    "отмотай": ("seek", {"direction": "backward", "seconds": 10}),
    "отмотай назад": ("seek", {"direction": "backward", "seconds": 10}),
    "перемотай назад": ("seek", {"direction": "backward", "seconds": 10}),
    "что он сказал": ("seek", {"direction": "backward", "seconds": 10}),
    "что она сказала": ("seek", {"direction": "backward", "seconds": 10}),
    "что сказали": ("seek", {"direction": "backward", "seconds": 10}),
    "что было": ("seek", {"direction": "backward", "seconds": 10}),
    "повтори": ("seek", {"direction": "backward", "seconds": 10}),
    "вперед": ("seek", {"direction": "forward", "seconds": 15}),
    "перемотай вперед": ("seek", {"direction": "forward", "seconds": 15}),
    "пропусти": ("seek", {"direction": "forward", "seconds": 15}),
    "пропусти заставку": ("seek", {"direction": "forward", "seconds": 85}),
    "пропустить заставку": ("seek", {"direction": "forward", "seconds": 85}),
    "пропусти интро": ("seek", {"direction": "forward", "seconds": 85}),
    "пропустить интро": ("seek", {"direction": "forward", "seconds": 85}),
    "пропусти титры": ("seek", {"direction": "forward", "seconds": 85}),
    "сначала": ("restart", {}),
    "в начало": ("restart", {}),
    "с самого начала": ("restart", {}),
    "тише": ("volume", {"delta": -10}),
    "потише": ("volume", {"delta": -10}),
    "сделай тише": ("volume", {"delta": -10}),
    "убавь звук": ("volume", {"delta": -10}),
    "убавь громкость": ("volume", {"delta": -10}),
    "чуть тише": ("volume", {"delta": -5}),
    "немного тише": ("volume", {"delta": -5}),
    "громче": ("volume", {"delta": 10}),
    "погромче": ("volume", {"delta": 10}),
    "сделай громче": ("volume", {"delta": 10}),
    "прибавь звук": ("volume", {"delta": 10}),
    "прибавь громкость": ("volume", {"delta": 10}),
    "чуть громче": ("volume", {"delta": 5}),
    "немного громче": ("volume", {"delta": 5}),
    "без звука": ("mute", {}),
    "выключи звук": ("mute", {}),
    "выруби звук": ("mute", {}),
    "заглуши": ("mute", {}),
    "мьют": ("mute", {}),
    "верни звук": ("unmute", {}),
    "включи звук": ("unmute", {}),
    "на весь экран": ("fullscreen", {}),
    "полный экран": ("fullscreen", {}),
    "разверни": ("fullscreen", {}),
    "сверни": ("fullscreen", {}),
    "выйди из полного экрана": ("fullscreen", {}),
    "субтитры": ("subtitles", {}),
    "включи субтитры": ("subtitles", {}),
    "выключи субтитры": ("subtitles", {}),
    "убери субтитры": ("subtitles", {}),
    "следующие субтитры": ("subtitles", {}),
    "смени субтитры": ("subtitles", {}),
    "смени озвучку": ("audio_track", {}),
    "следующая озвучка": ("audio_track", {}),
    "другая озвучка": ("audio_track", {}),
    "поменяй озвучку": ("audio_track", {}),
    "следующая дорожка": ("audio_track", {}),
    "смени дорожку": ("audio_track", {}),
    "быстрее": ("speed_up", {}),
    "ускорь": ("speed_up", {}),
    "медленнее": ("speed_down", {}),
    "замедли": ("speed_down", {}),
    "обычная скорость": ("speed_normal", {}),
    "нормальная скорость": ("speed_normal", {}),
    "верни скорость": ("speed_normal", {}),
    "следующая серия": ("next_episode", {}),
    "включи следующую серию": ("next_episode", {}),
    "следующий эпизод": ("next_episode", {}),
    "предыдущая серия": ("prev_episode", {}),
    "прошлая серия": ("prev_episode", {}),
    "предыдущий эпизод": ("prev_episode", {}),
    "закрой фильм": ("stop", {}),
    "закрой кино": ("stop", {}),
    "закрой плеер": ("stop", {}),
    "хватит смотреть": ("stop", {}),
}

_NUMBER_WORDS: dict[str, int] = {
    "один": 1,
    "одну": 1,
    "два": 2,
    "две": 2,
    "пару": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "пятнадцать": 15,
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
}

_SEEK_PATTERN = re.compile(
    r"^(?:(?:перемотай|отмотай|мотай)\s+)?(назад|вперед)\s+(?:на\s+)?(.+)$"
)
_REWIND_ONLY_PATTERN = re.compile(r"^отмотай\s+на\s+(.+)$")


def _normalize_phrase(text: str) -> str:
    cleaned = str(text or "").strip().lower().replace("ё", "е")
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _parse_duration_seconds(expr: str) -> int | None:
    norm = expr.strip()
    if not norm:
        return None
    if norm in ("полминуты", "пол минуты"):
        return 30
    if norm in ("минуту", "минута"):
        return 60
    if norm in ("пару минут", "две минуты"):
        return 120

    tokens = norm.split()
    unit_mult = 1
    if tokens and tokens[-1].startswith("мин"):
        unit_mult = 60
        tokens = tokens[:-1]
    elif tokens and tokens[-1].startswith("сек"):
        unit_mult = 1
        tokens = tokens[:-1]
    else:
        return None

    if not tokens:
        return 60 if unit_mult == 60 else None

    total = 0
    for tok in tokens:
        if tok.isdigit():
            total += int(tok)
        elif tok in _NUMBER_WORDS:
            total += _NUMBER_WORDS[tok]
        else:
            return None

    if total <= 0:
        return None
    return max(5, min(3600, total * unit_mult))


def parse_cinema_command(text: str) -> tuple[str, dict[str, Any]] | None:
    norm = _normalize_phrase(text)
    if not norm:
        return None
    words = norm.split()
    if len(words) > _MAX_COMMAND_WORDS:
        return None

    exact = _EXACT_COMMANDS.get(norm)
    if exact is not None:
        return exact[0], dict(exact[1])

    m_seek = _SEEK_PATTERN.match(norm)
    if m_seek:
        direction = "backward" if m_seek.group(1) == "назад" else "forward"
        secs = _parse_duration_seconds(m_seek.group(2))
        if secs is not None:
            return "seek", {"direction": direction, "seconds": secs}

    m_rew = _REWIND_ONLY_PATTERN.match(norm)
    if m_rew:
        secs = _parse_duration_seconds(m_rew.group(1))
        if secs is not None:
            return "seek", {"direction": "backward", "seconds": secs}

    return None


def execute_cinema_command(
    action: str,
    params: dict[str, Any],
    *,
    player=None,
    audio_ctrl=None,
) -> bool:
    target_player = player
    if target_player is None:
        from services.torrent.vlc_player import vlc_player
        target_player = vlc_player

    target_audio = audio_ctrl
    if target_audio is None and action in ("volume", "mute", "unmute"):
        import core.system.audio_control as audio_control_mod
        target_audio = audio_control_mod

    try:
        if action == "pause":
            if hasattr(target_player, "pause"):
                target_player.pause()
            else:
                target_player.toggle_pause()
            return True
        if action == "resume":
            if hasattr(target_player, "resume"):
                target_player.resume()
            else:
                target_player.toggle_pause()
            return True
        if action == "seek":
            target_player.seek(
                direction=str(params.get("direction", "forward")),
                seconds=int(params.get("seconds", 10)),
            )
            return True
        if action == "restart":
            if hasattr(target_player, "restart"):
                target_player.restart()
            else:
                target_player.seek("backward", 3600)
            return True
        if action == "volume":
            delta = int(params.get("delta", 10))
            if delta >= 0:
                target_audio.volume_up(abs(delta))
            else:
                target_audio.volume_down(abs(delta))
            return True
        if action == "mute":
            target_audio.mute_volume()
            return True
        if action == "unmute":
            target_audio.unmute_volume()
            return True
        if action == "fullscreen":
            target_player.toggle_fullscreen()
            return True
        if action == "subtitles":
            target_player.toggle_subtitles()
            return True
        if action == "audio_track":
            target_player.next_audio_track()
            return True
        if action == "speed_up":
            target_player.speed_up()
            return True
        if action == "speed_down":
            target_player.speed_down()
            return True
        if action == "speed_normal":
            target_player.speed_normal()
            return True
        if action == "next_episode":
            target_player.next_episode()
            return True
        if action == "prev_episode":
            target_player.prev_episode()
            return True
        if action == "stop":
            target_player.stop()
            return True
    except Exception as exc:
        logger.debug("Cinema voice command %s failed: %s", action, exc)
    return False


class CinemaVoiceController:
    """Wake-wordless silent voice command controller for active VLC cinema playback."""

    def __init__(self, playing_cache_ttl_sec: float = 1.5):
        self._lock = threading.Lock()
        self._playing_cache_ttl = float(playing_cache_ttl_sec)
        self._last_playing_check_mono = 0.0
        self._cached_playing = False
        self._last_action = ""
        self._last_action_mono = 0.0

    @staticmethod
    def is_enabled(cfg: dict[str, Any] | None = None) -> bool:
        eff_cfg = cfg if isinstance(cfg, dict) else load_config()
        return bool(eff_cfg.get("cinema_voice_control", True))

    def is_cinema_active(self, player=None, *, force_refresh: bool = False) -> bool:
        now = time.monotonic()
        with self._lock:
            if not force_refresh and (now - self._last_playing_check_mono) < self._playing_cache_ttl:
                return self._cached_playing

        target_player = player
        if target_player is None:
            from services.torrent.vlc_player import vlc_player
            target_player = vlc_player

        try:
            active = bool(target_player.is_playing())
        except Exception:
            active = False

        with self._lock:
            self._cached_playing = active
            self._last_playing_check_mono = now
        return active

    def try_handle_phrase(
        self,
        text: str,
        audio_bytes: bytes = b"",
        *,
        cfg: dict[str, Any] | None = None,
        player=None,
        audio_ctrl=None,
        speaker_verifier=None,
        blocking: bool = False,
        force_refresh: bool = False,
    ) -> bool:
        if not self.is_enabled(cfg=cfg):
            return False

        parsed = parse_cinema_command(text)
        if parsed is None:
            return False

        if not self.is_cinema_active(player=player, force_refresh=force_refresh):
            return False

        action, params = parsed
        now = time.monotonic()
        cooldown = 0.25 if action == "volume" else 0.6
        with self._lock:
            if action == self._last_action and (now - self._last_action_mono) < cooldown:
                return True
            self._last_action = action
            self._last_action_mono = now

        if speaker_verifier is not None and audio_bytes:
            try:
                if speaker_verifier.is_enrolled():
                    is_recognized, _, _, _ = speaker_verifier.verify(audio_bytes)
                    if not is_recognized:
                        logger.debug("[CinemaVoice] Ignored unrecognized speaker for action=%s", action)
                        return False
            except Exception as exc:
                logger.debug("[CinemaVoice] Speaker verification skipped: %s", exc)

        logger.info("[CinemaVoice] Executing silent command action=%s params=%s", action, params)
        if blocking:
            return execute_cinema_command(action, params, player=player, audio_ctrl=audio_ctrl)

        threading.Thread(
            target=execute_cinema_command,
            args=(action, params),
            kwargs={"player": player, "audio_ctrl": audio_ctrl},
            name="CinemaVoiceExec",
            daemon=True,
        ).start()
        return True


_cinema_controller_singleton: CinemaVoiceController | None = None
_cinema_singleton_lock = threading.Lock()


def get_cinema_voice_controller() -> CinemaVoiceController:
    global _cinema_controller_singleton
    with _cinema_singleton_lock:
        if _cinema_controller_singleton is None:
            _cinema_controller_singleton = CinemaVoiceController()
        return _cinema_controller_singleton
