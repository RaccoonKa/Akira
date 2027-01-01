import datetime

from PyQt6.QtCore import QTimer, QUrl

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
except Exception:
    QAudioOutput = None
    QMediaPlayer = None

from core.logger import get_logger
from core.system.activity_tracker import activity_tracker
from core.system.volume_ducker import volume_ducker
from core.utils.config import is_creator_key_valid, load_config, save_config
from core.utils.holidays import build_new_year_greeting, get_holiday_sound_path

logger = get_logger("holiday_controller")


def init_holiday_players(win):
    if QMediaPlayer is None or QAudioOutput is None:
        return
    if win._ny_chime_player is None:
        try:
            win._ny_chime_audio = QAudioOutput(win)
            win._ny_chime_player = QMediaPlayer(win)
            win._ny_chime_player.setAudioOutput(win._ny_chime_audio)
            win._ny_chime_player.mediaStatusChanged.connect(win._on_ny_chime_media_status)
        except Exception as e:
            logger.warning("Holiday chime player init failed: %s", e)
            win._ny_chime_player = None
            win._ny_chime_audio = None
    if win._ny_song_player is None:
        try:
            win._ny_song_audio = QAudioOutput(win)
            win._ny_song_player = QMediaPlayer(win)
            win._ny_song_player.setAudioOutput(win._ny_song_audio)
            win._ny_song_player.mediaStatusChanged.connect(win._on_ny_song_media_status)
        except Exception as e:
            logger.warning("Holiday song player init failed: %s", e)
            win._ny_song_player = None
            win._ny_song_audio = None


def on_ny_chime_media_status(win, status):
    if QMediaPlayer is None:
        return
    if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
        if getattr(win, "_ny_chime_playing", False) and win._ny_chime_player is not None:
            if win._ny_chime_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                win._ny_chime_player.play()
    elif status in (QMediaPlayer.MediaStatus.EndOfMedia, QMediaPlayer.MediaStatus.InvalidMedia):
        win._ny_chime_playing = False
        cb = getattr(win, "_ny_chime_done_cb", None)
        win._ny_chime_done_cb = None
        if callable(cb):
            QTimer.singleShot(150, cb)


def on_ny_song_media_status(win, status):
    if QMediaPlayer is None:
        return
    if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
        if getattr(win, "_ny_song_playing", False) and win._ny_song_player is not None:
            if win._ny_song_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                win._ny_song_player.play()
    elif status == QMediaPlayer.MediaStatus.EndOfMedia:
        stop_new_year_song(win, fade_sec=0.0)


def release_ny_ducks(win):
    if getattr(win, "_ny_ducked_audio", False):
        win._ny_ducked_audio = False
        try:
            from core.system.actions import ym_manager
            ym_manager.unduck()
        except Exception as e:
            logger.debug("Holiday ym_manager unduck skipped: %s", e)
        try:
            volume_ducker.restore()
        except Exception as e:
            logger.debug("Holiday volume_ducker restore skipped: %s", e)


def step_new_year_song_fade(win):
    if win._ny_song_audio is None or win._ny_song_player is None:
        win._ny_song_fade_timer.stop()
        return
    cur = float(win._ny_song_audio.volume())
    if win._ny_song_fading_out:
        nxt = max(0.0, cur - 0.075)
        win._ny_song_audio.setVolume(nxt)
        if nxt <= 0.005:
            win._ny_song_fade_timer.stop()
            try:
                win._ny_song_player.stop()
            except Exception as e:
                logger.debug("Holiday song fade-out stop skipped: %s", e)
            win._ny_song_playing = False
            win._ny_song_fading_out = False
            release_ny_ducks(win)
    else:
        nxt = min(win._ny_song_target_vol, cur + 0.02)
        win._ny_song_audio.setVolume(nxt)
        if nxt >= win._ny_song_target_vol - 0.002:
            win._ny_song_fade_timer.stop()


def start_new_year_song(win):
    if getattr(win, "_is_shutting_down", False) or getattr(win, "is_muted", False):
        release_ny_ducks(win)
        return
    song_path = get_holiday_sound_path("new_year_song")
    if not song_path:
        release_ny_ducks(win)
        return
    init_holiday_players(win)
    if win._ny_song_player is None or win._ny_song_audio is None:
        release_ny_ducks(win)
        return
    try:
        from core.system.actions import ym_manager
        ym_manager.duck(factor=0.08)
    except Exception as e:
        logger.debug("Holiday song ym_manager duck skipped: %s", e)
    try:
        volume_ducker.duck(factor=0.12)
        win._ny_ducked_audio = True
    except Exception as e:
        logger.debug("Holiday song volume_ducker duck skipped: %s", e)

    win._ny_song_fading_out = False
    win._ny_song_playing = True
    win._ny_song_audio.setVolume(0.06)
    win._ny_song_player.setSource(QUrl.fromLocalFile(song_path))
    win._ny_song_player.play()
    win._ny_song_fade_timer.start()


def stop_new_year_song(win, fade_sec: float = 0.55) -> bool:
    was_playing = bool(getattr(win, "_ny_song_playing", False))
    win._awaiting_ny_speech_end = False
    win._ny_chime_playing = False
    win._ny_chime_done_cb = None

    chime_player = getattr(win, "_ny_chime_player", None)
    if chime_player is not None:
        try:
            chime_player.stop()
        except Exception as e:
            logger.debug("Holiday chime player stop skipped: %s", e)

    if not was_playing:
        release_ny_ducks(win)
        return False

    if fade_sec <= 0 or win._ny_song_audio is None or win._ny_song_player is None:
        win._ny_song_fade_timer.stop()
        if win._ny_song_player is not None:
            try:
                win._ny_song_player.stop()
            except Exception as e:
                logger.debug("Holiday song player stop skipped: %s", e)
        win._ny_song_playing = False
        win._ny_song_fading_out = False
        release_ny_ducks(win)
    else:
        win._ny_song_fading_out = True
        win._ny_song_fade_timer.start()
    return True


def trigger_new_year_celebration(
    win,
    mode: str = "midnight",
    greeting_override: str | None = None,
    use_cached_speech: bool = False,
    save_year: bool = True,
    is_preview: bool = False,
):
    if getattr(win, "_is_shutting_down", False):
        return
    now = datetime.datetime.now()
    cfg = load_config()
    if save_year and not is_preview:
        cfg["new_year_greeted_year"] = now.year
        save_config(cfg)
        if isinstance(win.config, dict):
            win.config.update(cfg)

    win._ny_seq += 1
    my_seq = win._ny_seq
    win._ny_celebrating = True
    win._awaiting_ny_speech_end = False

    try:
        from core.system.actions import ym_manager
        ym_manager.duck(factor=0.18)
    except Exception as e:
        logger.debug("Holiday celebration ym_manager duck skipped: %s", e)
    try:
        volume_ducker.duck(factor=0.22)
        win._ny_ducked_audio = True
    except Exception as e:
        logger.debug("Holiday celebration volume_ducker duck skipped: %s", e)

    if hasattr(win, "bg_frame"):
        win.bg_frame.start_new_year_effect(duration_sec=28.0)
    if hasattr(win, "left_panel"):
        win.left_panel.set_new_year_mode(True, duration_sec=28.0)
        win.left_panel.set_emotion("happy")
    if hasattr(win, "mini_window") and win.mini_window.isVisible():
        win.mini_window.mini_mic.set_new_year_mode(True, duration_sec=28.0)
        win.mini_window.mini_mic.set_emotion("happy")

    if greeting_override:
        greeting_text = greeting_override
    else:
        act_summary = ""
        try:
            act_summary = activity_tracker.get_recent_summary_text()
        except Exception as e:
            logger.debug("Holiday celebration activity summary unavailable: %s", e)
        greeting_text = build_new_year_greeting(
            user_name=cfg.get("user_name", "друг"),
            user_gender=cfg.get("user_gender", "male"),
            mode=mode,
            year=now.year,
            activity_summary=act_summary,
            is_creator=is_creator_key_valid(),
        )

    act2_started = [False]

    def _act2_speak():
        if act2_started[0] or my_seq != win._ny_seq or getattr(win, "_is_shutting_down", False):
            return
        act2_started[0] = True
        win._ny_celebrating = False
        win._ny_chime_playing = False
        win._ny_chime_done_cb = None
        if win._ny_chime_player is not None:
            try:
                win._ny_chime_player.stop()
            except Exception as e:
                logger.debug("Holiday chime stop before speech skipped: %s", e)
        if hasattr(win, "chat_history"):
            if hasattr(win.chat_history, "stream_message"):
                win.chat_history.stream_message(greeting_text, emotion="happy")
                win.chat_history.finish_active_stream()
            else:
                win.chat_history.append(f"Акира: {greeting_text}\n")
        if not getattr(win, "is_muted", False):
            win._awaiting_ny_speech_end = True
            if use_cached_speech and getattr(win.tts_thread, "cached_greeting_audio", None) is not None:
                win.tts_thread.play_cached_greeting()
            else:
                win.speak_reply(greeting_text)
        else:
            release_ny_ducks(win)

    chime_path = get_holiday_sound_path("new_year_chime")
    chime_started = False
    if chime_path and not getattr(win, "is_muted", False):
        init_holiday_players(win)
        if win._ny_chime_player is not None and win._ny_chime_audio is not None:
            try:
                win._ny_chime_audio.setVolume(0.78)
                win._ny_chime_done_cb = _act2_speak
                win._ny_chime_playing = True
                win._ny_chime_player.setSource(QUrl.fromLocalFile(chime_path))
                win._ny_chime_player.play()
                chime_started = True
            except Exception as e:
                logger.warning("Holiday chime playback failed: %s", e)
                win._ny_chime_done_cb = None
                win._ny_chime_playing = False
    QTimer.singleShot(14500 if chime_started else 650, _act2_speak)
