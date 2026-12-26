import os
import sys
import time
import random
import atexit
import warnings
import datetime
import ctypes
import struct
import threading
import psutil
from core.logger import generate_trace_id, get_logger
from services.telegram.telegram_bot import TelegramBotThread

logger = get_logger("chat_window")
from gui.controllers.tray_ipc_controller import TrayIpcController
from gui.widgets.chat_widgets import (
    AkiraMicWidget,
    AkiraMiniMicWidget as AkiraMiniMicWidget,
    BackgroundFrame,
    ChatFrame,
    ChatHistoryFeed as ChatHistoryFeed,
    CollapsibleToolbarGroup,
    EmotionHoverButton,
    SVG_CHAT,
    SVG_CHEVRON_LEFT,
    SVG_CHEVRON_RIGHT,
    SVG_GAMEPAD,
    SVG_MINI,
    SVG_MINIMIZE,
    SVG_MUTE,
    SVG_POWER,
    SVG_SETTINGS,
    SVG_STUDIO,
    SVG_STUDIO_COLLAPSE,
    SVG_UPDATE,
    SVG_VOLUME,
    ThemeRevealOverlay as ThemeRevealOverlay,
    ThinkingLabel as ThinkingLabel,
    TitleBarFadeContainer,
)
from gui.workers.chat_workers import (
    AmbientChatterWorker,
    AudioVisualizerWorker,
    CommandWorker,
    TorrServerDownloadWorker,
    VlcInstallWorker,
    stop_worker_cooperatively,
)
from services.ide_bridge_server import DEFAULT_IDE_BRIDGE_PORT, IdeBridgeServer
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QGraphicsOpacityEffect, QApplication
)
from PyQt6.QtCore import (
    Qt, QPoint, QRect, QRectF, QTimer, QPropertyAnimation, QVariantAnimation,
    QEasingCurve, QThread, pyqtSignal, QEvent,
    QAbstractNativeEventFilter, QCoreApplication, QUrl
)
try:
    from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
except Exception as e:
    logger.debug("QtMultimedia unavailable for holiday players: %s", e)
    QMediaPlayer = QAudioOutput = None
from PyQt6.QtGui import (
    QPainterPath, QFont, QFontDatabase, QGuiApplication
)
from gui.styles import get_main_style
from gui.windows.settings_window import SettingsFrame
from gui.windows.studio_frame import StudioFrame
from gui.windows.mini_window import MiniWindow
from audio.stt import STTThread
from audio.tts import TTSThread
from core.nlp.command_parser import CommandParser
from core.system.actions import SystemActions
from core.vision.vision_provider import VisionThread
from core.vision.presence_manager import PresenceManager
from core.utils.config import get_resource_path, load_config, save_config, is_creator_key_valid
from core.utils.holidays import (
    get_holiday_sound_path,
    evaluate_new_year_trigger,
    compute_new_year_poll_interval_ms,
    build_new_year_greeting,
    register_holiday_audio_hooks,
)
from core.utils.updater import UpdateCheckerThread
from core.system.volume_ducker import volume_ducker
from core.system.activity_tracker import activity_tracker

from core.utils.platform_utils import is_wayland
from gui.controllers.focus_animator import (
    FOCUS_Y_OFFSET_PX,
    FocusWindowAnimator,
    is_offscreen_platform,
)
from gui.ui_helpers import (
    get_ui_fallback_font,
    handle_drag_press,
    handle_drag_move,
    handle_drag_release,
    open_file_dialog as open_file_dialog,
)

if sys.platform == "win32":
    try:
        from ctypes import wintypes
        _dwmapi = ctypes.WinDLL("dwmapi")
        _gdi32 = ctypes.WinDLL("gdi32")
        _user32 = ctypes.windll.user32

        _DwmSetWindowAttribute = _dwmapi.DwmSetWindowAttribute
        _DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        _DwmSetWindowAttribute.restype = ctypes.c_long

        _DwmSetIconicThumbnail = _dwmapi.DwmSetIconicThumbnail
        _DwmSetIconicThumbnail.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
        _DwmSetIconicThumbnail.restype = ctypes.c_long

        _DwmInvalidateIconicBitmaps = _dwmapi.DwmInvalidateIconicBitmaps
        _DwmInvalidateIconicBitmaps.argtypes = [ctypes.c_void_p]
        _DwmInvalidateIconicBitmaps.restype = ctypes.c_long

        _DeleteObject = _gdi32.DeleteObject
        _DeleteObject.argtypes = [ctypes.c_void_p]
        _DeleteObject.restype = wintypes.BOOL
    except Exception as e:
        logger.debug("Win32 DWM/GDI handles unavailable: %s", e)
        _dwmapi = None
        _gdi32 = None
        _user32 = None
        _DwmSetWindowAttribute = None
        _DwmSetIconicThumbnail = None
        _DwmInvalidateIconicBitmaps = None
        _DeleteObject = None
else:
    _dwmapi = None
    _gdi32 = None
    _user32 = None
    _DwmSetWindowAttribute = None
    _DwmSetIconicThumbnail = None
    _DwmInvalidateIconicBitmaps = None
    _DeleteObject = None

WM_DWMSENDICONICTHUMBNAIL = 0x0323
DWMWA_FORCE_ICONIC_REPRESENTATION = 7
DWMWA_HAS_ICONIC_BITMAP = 10
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_DONOTROUND = 1

from core.utils.text_cleaner import clean_chat_display_text

try:
    from gui.components.blur import enable_window_acrylic, disable_window_acrylic
except ImportError:
    try:
        from core.utils.blur import enable_window_acrylic, disable_window_acrylic
    except ImportError:
        try:
            from gui.utils.blur import enable_window_acrylic, disable_window_acrylic
        except ImportError:
            try:
                from blur import enable_window_acrylic, disable_window_acrylic
            except ImportError:
                enable_window_acrylic = None
                disable_window_acrylic = None

warnings.filterwarnings("ignore", message="data discontinuity in recording")


class _XcbConfigureNotifyGate(QAbstractNativeEventFilter):
    """Одноразовый фильтр XCB_CONFIGURE_NOTIFY для синхронной перерисовки после смены размера X11-окна."""

    def __init__(self, wid: int, expected_width: int, on_matched):
        super().__init__()
        self.wid = int(wid)
        self.expected_width = int(expected_width)
        self.on_matched = on_matched
        self.triggered = False

    def nativeEventFilter(self, eventType, message):
        if self.triggered or not message:
            return False, 0
        try:
            if bytes(eventType) != b"xcb_generic_event_t":
                return False, 0
            raw = ctypes.string_at(int(message), 24)
            if (raw[0] & 0x7F) == 22:  # XCB_CONFIGURE_NOTIFY
                _, _, _, _, win_id, _, _, _, width, _ = struct.unpack_from("<BBHIIIhhHH", raw)
                if win_id == self.wid and width == self.expected_width:
                    self.triggered = True
                    QTimer.singleShot(0, self.on_matched)
        except Exception as e:
            logger.debug("XCB ConfigureNotify inspect failed: %s", e)
        return False, 0


class MainWindow(QWidget):
    _ny_preview_requested = pyqtSignal()
    _ny_stop_requested = pyqtSignal()
    _budget_alert_requested = pyqtSignal(str)
    _access_revoked_requested = pyqtSignal(str)
    _cross_device_greeting_ready = pyqtSignal(str, str)
    _cross_device_greeting_fallback = pyqtSignal()
    _music_trivia_ready = pyqtSignal(str)
    _care_checkin_ready = pyqtSignal(str)

    def __init__(self, config, tray_ipc_controller=None):
        super().__init__()
        self.config = config
        self.tray_icon = None
        if tray_ipc_controller is not None:
            self.tray_ipc_controller = tray_ipc_controller
            self.tray_ipc_controller.attach_window(self)
        else:
            self.tray_ipc_controller = TrayIpcController(main_window=self, parent=self)
        self.drag_position = QPoint()
        self.ui_revealed = False
        self._cross_device_greeting_pending = False
        self._startup_greeting_deferred = False
        self._initial_greeting_handled = False
        self._cross_device_greeting_ready.connect(self._on_cross_device_greeting_ready)
        self._cross_device_greeting_fallback.connect(self._on_cross_device_greeting_fallback)
        self._music_trivia_ready.connect(self._on_music_trivia_ready)
        self._care_checkin_ready.connect(lambda txt: __import__("services.care_state", fromlist=["deliver_care_checkin_to_main_window"]).deliver_care_checkin_to_main_window(self, txt))
        self._music_dj_inflight = False
        self.music_dj_timer = QTimer(self)
        self.music_dj_timer.setInterval(5000)
        self.music_dj_timer.timeout.connect(self._poll_music_dj)
        self.music_dj_timer.start()
        self.command_parser = CommandParser()

        mgr = self.command_parser.reminder_manager
        mgr.timer_fired.connect(self._on_timer_fired)
        mgr.alarm_fired.connect(self._on_alarm_fired)
        mgr.reminder_fired.connect(self._on_reminder_fired)
        mgr.missed_reminders_signal.connect(self._on_missed_reminders)

        self.current_theme = self.config.get("theme", "dark") if isinstance(self.config, dict) else "dark"
        self.is_mini_mode = self.config.get("is_mini_mode", False) if isinstance(self.config, dict) else False

        # Константы геометрии: окно ОС на Windows зафиксировано на EXTENDED_WIDTH (Zero-Move + DwmSetIconicThumbnail, без DWM-акрила
        # поверх прозрачной области, чтобы не возникал чёрный фон слева и сфера стояла неподвижно без моргания при открытии Студии);
        # на Linux в обычном режиме окно равно NORMAL_WIDTH, а на X11 расширяется без дёргания за счёт reveal-слоя.
        self.window_mode = "mini" if self.is_mini_mode else "normal"
        self.NORMAL_WIDTH = 380
        self.EXTENDED_WIDTH = 880
        self.WINDOW_HEIGHT = 560
        self._is_mode_animating = False
        self._mini_transition_refs = []
        self._x11_gravity_wid = None
        self._x11_handoff_seq = 0
        self._x11_handoff_filter = None
        self._x11_handoff_timer = None

        # Анимация раскрытия/сворачивания Студии
        self.expand_anim = QVariantAnimation(self)
        self.expand_anim.setDuration(620)
        self.expand_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.expand_anim.valueChanged.connect(self._on_expand_step)

        self.vision_thread = None
        self.presence_manager = None

        self.is_muted = self.config.get("is_muted", False) if isinstance(self.config, dict) else False
        self.is_game_mode = bool(self.config.get("is_game_mode", False)) if isinstance(self.config, dict) else False
        self.is_ambient_chatter_enabled = (str(self.config.get("chattiness_mode", "balanced") or "balanced").strip().lower() == "chatty") if isinstance(self.config, dict) else False
        self._ambient_recent = []
        self._last_user_interaction_ts = time.time()
        self.ambient_worker = None
        self.ambient_timer = QTimer(self)
        self.ambient_timer.setSingleShot(True)
        self.ambient_timer.timeout.connect(self._on_ambient_timer)

        self.absence_start_time = None
        self.warned_battery_50 = False
        self.warned_battery_25 = False
        self.warned_battery_tg_30 = False

        self._warmup_ready = False
        self._window_ready = False
        self._pending_startup_ny_mode = None
        self._ny_celebrating = False
        self._awaiting_ny_speech_end = False
        self._ny_seq = 0
        self._ny_ducked_audio = False
        self._ny_chime_player = None
        self._ny_chime_audio = None
        self._ny_song_player = None
        self._ny_song_audio = None
        self._ny_song_playing = False
        self._ny_song_fading_out = False
        self._ny_song_target_vol = 0.72
        self._ny_song_fade_timer = QTimer(self)
        self._ny_song_fade_timer.setInterval(45)
        self._ny_song_fade_timer.timeout.connect(self._step_new_year_song_fade)

        self.init_ui()
        app = QGuiApplication.instance()
        if app:
            app.installEventFilter(self)
        self.init_audio()

        # Анимация прозрачности студии строго ПОСЛЕ создания self.studio_opacity в init_ui
        self.studio_fade_anim = QPropertyAnimation(self.studio_opacity, b"opacity")
        self.studio_fade_anim.setDuration(280)
        self.studio_fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.theme_overlay = ThemeRevealOverlay(self)

        self.battery_timer = QTimer(self)
        self.battery_timer.timeout.connect(self.check_battery_status)
        self.battery_timer.start(45000)

        self.settings_panel.fps_changed.connect(self.apply_framerate)
        self.settings_panel.theme_changed.connect(self.apply_theme)

        self._startup_timers = []
        cfg_modules = self.config.get("modules", {}) if isinstance(self.config, dict) else {}
        if cfg_modules.get("vision", False):
            self._schedule_startup_timer(12500, self.start_vision)
        try:
            from services.vision_observer import get_vision_observer
            observer = get_vision_observer()
            observer.attach_main_window(self)
            if isinstance(self.config, dict) and self.config.get("live_vision_enabled", False):
                self._schedule_startup_timer(12800, self._sync_live_vision)
        except Exception as e:
            logger.debug("VisionObserver startup attach skipped: %s", e)

        atexit.register(volume_ducker.force_restore)
        atexit.register(self._save_exit_timestamp)
        atexit.register(activity_tracker.stop)
        activity_tracker.start()

        self.telegram_thread = None
        self._schedule_startup_timer(8500, self._start_telegram_delayed)
        self._schedule_startup_timer(3000, self._check_updates)
        self.ide_bridge_server = None
        self._start_ide_bridge()
        self._schedule_ambient_chatter()

        screen = QGuiApplication.primaryScreen()
        raw_hz = int(round(screen.refreshRate())) if screen else 60
        auto_fps = max(60, min(144, raw_hz)) if raw_hz > 0 else 60
        self.apply_framerate(auto_fps)

        self.apply_theme(self.current_theme, initial=True)
        if self.is_game_mode:
            self.left_panel.set_emotion("happy")
            if hasattr(self, "mini_window"):
                self.mini_window.mini_mic.set_emotion("happy")
            self.update_title_icons()

        self._ny_preview_requested.connect(self._on_ny_preview_signal, Qt.ConnectionType.QueuedConnection)
        self._ny_stop_requested.connect(self._on_ny_stop_signal, Qt.ConnectionType.QueuedConnection)
        self._budget_alert_requested.connect(self._on_budget_alert_signal, Qt.ConnectionType.QueuedConnection)
        self._revocation_dialog_active = False
        self._access_revoked_requested.connect(self._on_access_revoked, Qt.ConnectionType.QueuedConnection)
        self._access_revoked_cb = lambda reason, _code="": self._access_revoked_requested.emit(str(reason or ""))
        try:
            from core.utils.config import register_access_revoked_callback
            register_access_revoked_callback(self._access_revoked_cb)
        except Exception as e:
            logger.debug("Access revocation callback registration skipped: %s", e)
        try:
            from services.usage_tracker import get_usage_tracker
            get_usage_tracker().register_budget_alert_callback(
                lambda reason: self._budget_alert_requested.emit(str(reason or ""))
            )
        except Exception as e:
            logger.debug("Budget alert callback registration skipped: %s", e)
        register_holiday_audio_hooks(
            is_playing_fn=self._is_holiday_song_active,
            stop_fn=self._stop_holiday_song_threadsafe,
            preview_fn=self._trigger_new_year_preview,
        )
        self.ny_check_timer = QTimer(self)
        self.ny_check_timer.timeout.connect(self._check_live_new_year)
        self.ny_check_timer.start(compute_new_year_poll_interval_ms())
        self._init_dwm_iconic_thumbnail()

    def _init_dwm_iconic_thumbnail(self):
        if _DwmSetWindowAttribute and hasattr(self, "winId"):
            try:
                hwnd = int(self.winId())
                val_true = ctypes.c_int(1)
                _DwmSetWindowAttribute(hwnd, DWMWA_FORCE_ICONIC_REPRESENTATION, ctypes.byref(val_true), ctypes.sizeof(val_true))
                _DwmSetWindowAttribute(hwnd, DWMWA_HAS_ICONIC_BITMAP, ctypes.byref(val_true), ctypes.sizeof(val_true))
                val_corner = ctypes.c_int(DWMWCP_DONOTROUND)
                _DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(val_corner), ctypes.sizeof(val_corner))
            except Exception as e:
                logger.debug("DWM iconic thumbnail setup skipped: %s", e)

    def invalidate_taskbar_thumbnail(self):
        if _DwmInvalidateIconicBitmaps and hasattr(self, "winId"):
            try:
                _DwmInvalidateIconicBitmaps(int(self.winId()))
            except Exception as e:
                logger.debug("DWM iconic bitmap invalidation skipped: %s", e)

    MINI_PLACEHOLDERS = [
        "слушаю...",
        "команда...",
        "я на связи...",
        "жду команду...",
        "что делаем?..",
        "слушаю тебя...",
        "я рядом...",
        "наготове...",
        "готова..."
    ]

    def randomize_mini_placeholder(self):
        if hasattr(self, 'mini_window'):
            self.mini_window.randomize_placeholder()

    def update_title_icons(self):
        if hasattr(self, 'exit_btn'):
            self.exit_btn.update_icon()

        if hasattr(self, 'settings_btn'):
            self.settings_btn.update_icon()

        if hasattr(self, 'studio_btn'):
            studio_svg = SVG_STUDIO_COLLAPSE if getattr(self, 'window_mode', 'normal') == 'extended' else SVG_STUDIO
            self.studio_btn.set_svg(studio_svg)

        if hasattr(self, 'mini_mode_btn'):
            self.mini_mode_btn.update_icon()

        if hasattr(self, 'toggle_chat_btn'):
            if getattr(self, 'window_mode', 'normal') == 'extended':
                self.toggle_chat_btn.update_icon()
            else:
                self.toggle_chat_btn.update_icon()

        if hasattr(self, 'game_mode_btn'):
            self.game_mode_btn.update_icon()
            if getattr(self, 'is_game_mode', False):
                self.game_mode_btn.setToolTip("Игровой режим: активен (микрофон отключен, нажмите для возврата)")
            else:
                self.game_mode_btn.setToolTip("Игровой режим (отключить реакции на речь)")

        if hasattr(self, 'toolbar_toggle_btn'):
            compact = getattr(self, 'is_toolbar_compact', False)
            self.toolbar_toggle_btn.set_svg(SVG_CHEVRON_LEFT if compact else SVG_CHEVRON_RIGHT)
            self.toolbar_toggle_btn.setToolTip("Развернуть панель" if compact else "Свернуть панель")

        if hasattr(self, 'mute_btn'):
            mute_svg = SVG_MUTE if self.is_muted else SVG_VOLUME
            self.mute_btn.set_svg(mute_svg)

        if hasattr(self, 'update_badge_btn'):
            self.update_badge_btn.update_icon()

        if hasattr(self, 'min_btn'):
            self.min_btn.update_icon()

    def apply_theme(self, theme: str, initial: bool = False):
        old_pixmap = None
        center = None
        if not initial and hasattr(self, 'theme_overlay'):
            old_pixmap = self.grab()
            if hasattr(self, 'settings_panel') and hasattr(self.settings_panel, 'theme_combo') and self.settings_panel.isVisible():
                combo = self.settings_panel.theme_combo
                center = combo.mapTo(self, combo.rect().center())
            else:
                center = QPoint(int(self.width() / 2), int(self.height() / 2))

        self.current_theme = theme
        style_css = get_main_style(theme)
        self.setUpdatesEnabled(False)
        try:
            self.bg_frame.setStyleSheet(style_css)
            self.bg_frame.set_theme(theme)
            self.left_panel.set_theme(theme)
            self.right_panel.set_theme(theme)
            self.settings_panel.set_theme(theme)
            self.update_title_icons()
            if initial or (hasattr(self, 'studio_panel') and self.studio_panel.isVisible()):
                self.studio_panel.set_theme(theme)
            if initial or self.mini_window.isVisible():
                self.mini_window.setStyleSheet(style_css)
                self.mini_window.set_theme(theme)
            if not initial and hasattr(self, 'theme_overlay') and old_pixmap is not None:
                self.theme_overlay.start_reveal(old_pixmap, center)
        finally:
            self.setUpdatesEnabled(True)

        if not initial:
            if isinstance(self.config, dict):
                self.config["theme"] = theme

            def _finish_deferred_theme():
                if getattr(self, "_is_shutting_down", False) or self.current_theme != theme:
                    return
                if hasattr(self, 'studio_panel') and not self.studio_panel.isVisible():
                    self.studio_panel.set_theme(theme)
                if hasattr(self, 'mini_window') and not self.mini_window.isVisible():
                    self.mini_window.setStyleSheet(style_css)
                    self.mini_window.set_theme(theme)
                self._apply_main_window_acrylic(theme=theme)
                threading.Thread(
                    target=lambda: save_config({**load_config(), "theme": theme}),
                    daemon=True,
                ).start()

            QTimer.singleShot(820, _finish_deferred_theme)
        else:
            self._apply_main_window_acrylic(theme=theme)

    def _on_timer_fired(self, task):
        text = task.get("text", "Таймер")
        msg = f"Время вышло! {text} завершён ⏳"
        self.chat_history.append(f"Акира: {msg}\n")
        self.left_panel.set_emotion("surprise")
        if hasattr(self, 'mini_window'):
            self.mini_window.mini_mic.set_emotion("surprise")
        if hasattr(self, 'studio_panel'):
            self.studio_panel.set_emotion("surprise")
        self.right_panel.set_emotion("surprise")

    def _on_budget_alert_signal(self, reason: str):
        clean_reason = str(reason or "").strip()
        if not clean_reason:
            return
        ctrl = getattr(self, "tray_ipc_controller", None)
        if ctrl is not None:
            ctrl.show_tray_message("Akira — Контроль бюджета", clean_reason, timeout_ms=6000)
        if hasattr(self, "settings_panel") and hasattr(self.settings_panel, "refresh_finops_ui"):
            self.settings_panel.refresh_finops_ui()
        if "IDE Bridge" in clean_reason and hasattr(self, "chat_history"):
            self.chat_history.append(f"Акира (FinOps): {clean_reason}\n")

    def _on_access_revoked(self, reason: str):
        if getattr(self, "_is_shutting_down", False) or getattr(self, "_revocation_dialog_active", False):
            return
        self._revocation_dialog_active = True
        try:
            if getattr(self, "telegram_thread", None) is not None:
                if hasattr(self.telegram_thread, "stop_for_revocation"):
                    self.telegram_thread.stop_for_revocation()
            from core.utils.config import DEFAULT_REVOCATION_MESSAGE, load_config
            from PyQt6.QtWidgets import QApplication, QMessageBox
            from gui.dialogs.onboarding_wizard import OnboardingWizard

            msg = str(reason or "").strip() or DEFAULT_REVOCATION_MESSAGE
            if DEFAULT_REVOCATION_MESSAGE not in msg:
                display_msg = f"{DEFAULT_REVOCATION_MESSAGE}.\n\n{msg}"
            else:
                display_msg = msg
            QMessageBox.warning(self, "Akira — Доступ отозван", display_msg)

            wizard = OnboardingWizard(load_config())
            wizard.setWindowTitle("Akira — Активация")
            wizard.exec()

            updated_cfg = load_config()
            if not str(updated_cfg.get("activation_token", "") or "").strip():
                self._is_shutting_down = True
                app = QApplication.instance()
                if app is not None:
                    app.quit()
                return

            self.config = updated_cfg
            self.telegram_thread = None
            self._start_telegram_delayed()
        except Exception as exc:
            logger.warning("Access revocation UI flow error: %s", exc)
        finally:
            self._revocation_dialog_active = False

    def _on_alarm_fired(self, task):
        msg = "Будильник! Пора просыпаться ⏰ (Скажи 'Стоп' или 'Отложи')"
        self.chat_history.append(f"Акира: {msg}\n")
        self.speak_reply("Будильник! Пора просыпаться.")
        self.left_panel.set_emotion("happy")
        if hasattr(self, 'mini_window'):
            self.mini_window.mini_mic.set_emotion("happy")
        if hasattr(self, 'studio_panel'):
            self.studio_panel.set_emotion("happy")
        self.right_panel.set_emotion("happy")

    def _on_reminder_fired(self, task):
        text = task.get("text", "")
        msg = f"Напоминаю: {text} 🔔"
        self.chat_history.append(f"Акира: {msg}\n")
        self.speak_reply(f"Напоминаю: {text}")
        self.left_panel.set_emotion("happy")
        if hasattr(self, 'mini_window'):
            self.mini_window.mini_mic.set_emotion("happy")
        if hasattr(self, 'studio_panel'):
            self.studio_panel.set_emotion("happy")
        self.right_panel.set_emotion("happy")

    def _on_missed_reminders(self, missed_list):
        items_str = ", ".join(missed_list)
        msg = f"Пока ПК был выключен, наступило время: {items_str} 📌"
        self.chat_history.append(f"Акира: {msg}\n")

    def apply_framerate(self, fps: int):
        if hasattr(self, 'left_panel'):
            self.left_panel.set_framerate(fps)
        if hasattr(self, 'right_panel'):
            self.right_panel.set_framerate(fps)
        if hasattr(self, 'settings_panel'):
            self.settings_panel.set_framerate(fps)
        if hasattr(self, 'bg_frame'):
            self.bg_frame.set_framerate(fps)
        if hasattr(self, 'studio_panel'):
            self.studio_panel.set_framerate(fps)
        if hasattr(self, 'mini_window'):
            self.mini_window.set_framerate(fps)

    def _uses_stationary_expand_linux(self) -> bool:
        return sys.platform != "win32" and not is_wayland()

    def showEvent(self, event):
        super().showEvent(event)
        if sys.platform == "win32":
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAutoFillBackground(False)
            self._init_dwm_iconic_thumbnail()
            self._sync_windows_rounded_frame()
        elif self._uses_stationary_expand_linux():
            self._apply_x11_northeast_gravity()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if sys.platform == "win32":
            self._sync_windows_rounded_frame()

    def _apply_x11_northeast_gravity(self):
        """Устанавливает NorthEastGravity в X11, чтобы ресайз 380<->880 держал пиксели прижатыми к правому краю."""
        if not self._uses_stationary_expand_linux() or not os.environ.get("DISPLAY"):
            return
        if QGuiApplication.platformName() != "xcb" or not hasattr(self, "winId"):
            return
        try:
            wid = int(self.winId())
            if not wid or getattr(self, "_x11_gravity_wid", None) == wid:
                return
            from Xlib import X, Xutil
            from Xlib.display import Display
            disp = Display()
            try:
                win = disp.create_resource_object("window", wid)
                win.change_attributes(
                    bit_gravity=X.NorthEastGravity,
                    win_gravity=X.NorthEastGravity,
                )
                hints = win.get_wm_normal_hints()
                hints_dict = {}
                if hints is not None:
                    for k in (
                        "flags", "min_width", "min_height", "max_width", "max_height",
                        "width_inc", "height_inc", "base_width", "base_height",
                    ):
                        val = getattr(hints, k, None)
                        if val is not None:
                            hints_dict[k] = val
                hints_dict["flags"] = (
                    int(hints_dict.get("flags", 0))
                    | int(Xutil.PWinGravity)
                    | int(Xutil.PMinSize)
                    | int(Xutil.PMaxSize)
                )
                hints_dict["min_width"] = self.NORMAL_WIDTH
                hints_dict["min_height"] = self.WINDOW_HEIGHT
                hints_dict["max_width"] = self.EXTENDED_WIDTH
                hints_dict["max_height"] = self.WINDOW_HEIGHT
                hints_dict["win_gravity"] = X.NorthEastGravity
                win.set_wm_normal_hints(hints_dict)
                disp.sync()
                self._x11_gravity_wid = wid
            finally:
                disp.close()
        except Exception as e:
            logger.debug("X11 NorthEastGravity hint skipped: %s", e)

    def _cancel_x11_handoff(self, restore_updates: bool = True):
        timer = getattr(self, "_x11_handoff_timer", None)
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except Exception as e:
                logger.debug("X11 handoff timer cleanup skipped: %s", e)
            self._x11_handoff_timer = None
        filt = getattr(self, "_x11_handoff_filter", None)
        if filt is not None:
            app = QCoreApplication.instance()
            if app is not None:
                try:
                    app.removeNativeEventFilter(filt)
                except Exception as e:
                    logger.debug("X11 native event filter removal skipped: %s", e)
            self._x11_handoff_filter = None
        if restore_updates and not self.updatesEnabled():
            self.setUpdatesEnabled(True)

    def _run_linux_x11_resize_handoff(self, target_x: int, target_y: int, target_w: int, apply_children, on_done=None):
        """Синхронизирует перенос дочерних панелей с XCB ConfigureNotify, чтобы убрать 1-кадровое мерцание."""
        self._cancel_x11_handoff(restore_updates=False)
        self._x11_handoff_seq = getattr(self, "_x11_handoff_seq", 0) + 1
        seq = self._x11_handoff_seq

        app = QCoreApplication.instance()
        needs_xcb_gate = (
            app is not None
            and QGuiApplication.platformName() == "xcb"
            and self.isVisible()
            and self.width() != target_w
            and bool(os.environ.get("DISPLAY"))
        )

        if not needs_xcb_gate:
            if not self.updatesEnabled():
                self.setUpdatesEnabled(True)
            self.setGeometry(target_x, target_y, target_w, self.WINDOW_HEIGHT)
            apply_children()
            if on_done is not None:
                on_done()
            return

        self._apply_x11_northeast_gravity()
        self.setUpdatesEnabled(False)

        def _complete():
            if seq != getattr(self, "_x11_handoff_seq", 0):
                return
            self._cancel_x11_handoff(restore_updates=False)
            if getattr(self, "_is_shutting_down", False):
                self.setUpdatesEnabled(True)
                return
            apply_children()
            self.setUpdatesEnabled(True)
            self.repaint()
            if on_done is not None:
                on_done()

        wid = int(self.winId())
        gate = _XcbConfigureNotifyGate(wid, target_w, _complete)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(_complete)
        self._x11_handoff_filter = gate
        self._x11_handoff_timer = timer
        app.installNativeEventFilter(gate)
        timer.start(35)
        self.setGeometry(target_x, target_y, target_w, self.WINDOW_HEIGHT)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange:
            if not getattr(self, '_is_animating_window', False):
                was_min = bool(event.oldState() & Qt.WindowState.WindowMinimized)
                is_min = bool(self.windowState() & Qt.WindowState.WindowMinimized)
                if was_min and not is_min:
                    self.show_animated(from_minimize=True)
        super().changeEvent(event)

    def init_tray(self, app=None):
        return self.tray_ipc_controller.setup_tray(app)

    def start_ipc_server(self):
        return self.tray_ipc_controller.start_ipc_server()

    def register_hotkeys(self):
        return self.tray_ipc_controller.register_hotkeys()

    def bring_to_front(self):
        ctrl = getattr(self, "tray_ipc_controller", None)
        if ctrl is not None:
            ctrl.wake_window()
            return
        TrayIpcController(main_window=self).wake_window()

    def nativeEvent(self, eventType, message):
        if sys.platform != "win32":
            return False, 0
        if message:
            try:
                ptr = int(message)
                msg = wintypes.MSG.from_address(ptr)
                if msg.message == 0x0218:
                    wparam = int(msg.wParam)
                    if wparam == 0x0004:
                        from services.telegram.telegram_bot import push_context_snapshot_to_server
                        push_context_snapshot_to_server(force=True, device_offline_transition=True)
                    elif wparam in (0x0007, 0x0012):
                        tg = getattr(self, "telegram_thread", None)
                        if tg is not None and hasattr(tg, "request_cloud_history_pull"):
                            tg.request_cloud_history_pull()
            except Exception as e:
                logger.debug("Win32 power broadcast handling skipped: %s", e)
        if message and _dwmapi and _DwmSetIconicThumbnail:
            try:
                ptr = int(message)
                msg = wintypes.MSG.from_address(ptr)
                if msg.message == WM_DWMSENDICONICTHUMBNAIL:
                    max_w = (msg.lParam >> 16) & 0xFFFF
                    max_h = msg.lParam & 0xFFFF
                    if max_w > 0 and max_h > 0 and hasattr(self, "bg_frame"):
                        grab_rect = self.bg_frame.visible_rect() if hasattr(self.bg_frame, "visible_rect") else self.bg_frame.rect()
                        pix = self.bg_frame.grab(grab_rect)
                        if not pix.isNull():
                            img = pix.toImage().scaled(
                                max_w, max_h,
                                Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation
                            )
                            hbmp = int(img.toHBITMAP())
                            if hbmp:
                                try:
                                    _DwmSetIconicThumbnail(int(self.winId()), hbmp, 0)
                                finally:
                                    if _DeleteObject:
                                        _DeleteObject(hbmp)
                                return True, 0
            except Exception as e:
                logger.debug("Win32 iconic thumbnail generation skipped: %s", e)
        return False, 0
    
    def _set_main_effects_paused(self, paused: bool) -> None:
        for attr in ("bg_frame", "left_panel"):
            widget = getattr(self, attr, None)
            if widget is not None and hasattr(widget, "set_transition_paused"):
                widget.set_transition_paused(paused)

    def _apply_main_window_acrylic(self, theme: str | None = None) -> None:
        if sys.platform == "win32" or not enable_window_acrylic:
            return
        try:
            wid = int(self.winId())
            active_theme = theme or getattr(self, "current_theme", "dark")
            tint = "20E8EEF5" if active_theme == "light" else "25080805"
            key = (wid, tint)
            if getattr(self, "_applied_acrylic_key", None) != key:
                enable_window_acrylic(wid, tint)
                self._applied_acrylic_key = key
        except Exception as e:
            logger.debug("MainWindow acrylic skipped: %s", e)

    def _get_focus_animator(self) -> FocusWindowAnimator:
        animator = getattr(self, "_focus_animator", None)
        blur_target = getattr(self, "bg_frame", None)
        if animator is None:
            animator = FocusWindowAnimator(self, blur_target=blur_target)
            self._focus_animator = animator
        else:
            animator.set_blur_target(blur_target)
        return animator

    def show_animated(self, from_minimize: bool = False):
        if getattr(self, 'is_mini_mode', False) and hasattr(self, 'mini_window'):
            screen = QGuiApplication.primaryScreen().availableGeometry()
            x = screen.right() - 460 - 20
            y = screen.bottom() - 56 - 20
            self.mini_window.show_at(x, y)
            self._window_ready = True
            self._check_and_reveal()
            return

        animator = self._get_focus_animator()
        if animator.is_running and animator.active_direction == "open":
            return

        self._is_animating_window = True
        self._set_main_effects_paused(True)
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()

        if sys.platform == "win32":
            w = self.EXTENDED_WIDTH
        else:
            w = (
                self.EXTENDED_WIDTH
                if getattr(self, "window_mode", "normal") == "extended"
                else getattr(self, "NORMAL_WIDTH", 380)
            )
        h = self.WINDOW_HEIGHT
        x = avail.x() + avail.width() - w - 20
        y = avail.y() + avail.height() - h - 20

        def _on_opened():
            self.setWindowOpacity(1.0)
            animator.clear_blur_effect()
            self._set_main_effects_paused(False)
            self._is_animating_window = False
            self._window_ready = True
            self._check_and_reveal()
            self.invalidate_taskbar_thumbnail()

        if sys.platform != "win32" and is_wayland():
            if not self.isVisible() or self.isMinimized() or from_minimize:
                self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowNoState)
                self.setWindowOpacity(0.0)
                if not self.isVisible():
                    super().showNormal()
            self.raise_()
            self.activateWindow()

            self.opening_anim = animator.animate_open(
                include_pos=False,
                include_opacity=True,
                on_finished=_on_opened,
            )
            return

        if sys.platform == "win32":
            has_blur_target = getattr(self, "bg_frame", None) is not None
            start_y = y + FOCUS_Y_OFFSET_PX if has_blur_target else (avail.y() + avail.height() + 50)
            was_hidden_or_min = not self.isVisible() or self.isMinimized() or from_minimize
            if was_hidden_or_min:
                self.setWindowState(Qt.WindowState.WindowNoState)
                if has_blur_target:
                    self.setWindowOpacity(0.0)
                self.move(x, start_y)
                super().showNormal()
                anim_start = QPoint(x, start_y)
            elif self.y() > avail.y() + avail.height():
                anim_start = QPoint(x, start_y)
            else:
                anim_start = self.pos()

            self.raise_()
            self.activateWindow()
            if _user32 and hasattr(self, "winId"):
                try:
                    hwnd = int(self.winId())
                    HWND_TOP = 0
                    SWP_NOMOVE = 0x0002
                    SWP_NOSIZE = 0x0001
                    SWP_SHOWWINDOW = 0x0040
                    _user32.SetWindowPos(hwnd, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                    _user32.BringWindowToTop(hwnd)
                    _user32.SetForegroundWindow(hwnd)
                except Exception as e:
                    logger.debug("Win32 show_animated SetWindowPos skipped: %s", e)

            self.opening_anim = animator.animate_open(
                start_pos=anim_start,
                end_pos=QPoint(x, y),
                start_opacity=0.0 if was_hidden_or_min else None,
                include_pos=True,
                include_opacity=has_blur_target,
                on_finished=_on_opened,
            )
            return

        max_safe_y = max(avail.y(), avail.y() + avail.height() - h)
        start_y = min(y + FOCUS_Y_OFFSET_PX, max_safe_y)
        was_hidden_or_min = not self.isVisible() or self.isMinimized() or from_minimize
        if was_hidden_or_min:
            self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowNoState)
            self.setWindowOpacity(0.0)
            self.move(x, start_y)
            if not self.isVisible():
                super().showNormal()
        else:
            start_y = min(self.y(), max_safe_y)

        start_op = float(self.windowOpacity()) if self.windowOpacity() < 0.99 else 0.0
        self.setWindowOpacity(start_op)
        self.raise_()
        self.activateWindow()

        self.opening_anim = animator.animate_open(
            start_pos=QPoint(x, start_y),
            end_pos=QPoint(x, y),
            start_opacity=start_op,
            include_pos=True,
            include_opacity=True,
            on_finished=_on_opened,
        )

    def _animate_down_and_do(self, action_func):
        animator = self._get_focus_animator()
        if animator.is_running and animator.active_direction == "close":
            return

        self._is_animating_window = True
        self._set_main_effects_paused(True)

        def _on_closed():
            try:
                action_func()
                if sys.platform != "win32":
                    self.setWindowOpacity(0.0)
            finally:
                self._set_main_effects_paused(False)
                self._is_animating_window = False

        if sys.platform != "win32" and is_wayland():
            self.closing_anim = animator.animate_close(
                include_pos=False,
                include_opacity=True,
                clear_blur_on_finish=True,
                on_finished=_on_closed,
            )
            return

        if sys.platform == "win32":
            has_blur_target = getattr(self, "bg_frame", None) is not None
            if has_blur_target:
                target_y = self.y() + FOCUS_Y_OFFSET_PX
            else:
                full = QGuiApplication.primaryScreen().geometry()
                target_y = full.y() + full.height() + 15

            self.closing_anim = animator.animate_close(
                start_pos=self.pos(),
                end_pos=QPoint(self.x(), target_y),
                include_pos=True,
                include_opacity=has_blur_target,
                clear_blur_on_finish=True,
                on_finished=_on_closed,
            )
            return

        avail = QGuiApplication.primaryScreen().availableGeometry()
        win_h = self.height() if self.height() > 0 else self.WINDOW_HEIGHT
        max_safe_y = max(avail.y(), avail.y() + avail.height() - win_h)
        target_y = min(self.y() + FOCUS_Y_OFFSET_PX, max(self.y(), max_safe_y))

        self.closing_anim = animator.animate_close(
            start_pos=self.pos(),
            end_pos=QPoint(self.x(), target_y),
            include_pos=True,
            include_opacity=True,
            clear_blur_on_finish=True,
            on_finished=_on_closed,
        )

    def minimize_animated(self):
        self._animate_down_and_do(self.showMinimized)

    def close_animated(self):
        self._animate_down_and_do(self.hide)

    def show(self):
        self.show_animated()

    def showNormal(self):
        self.show_animated()

    def _schedule_startup_timer(self, delay_ms: int, callback):
        t = QTimer(self)
        t.setSingleShot(True)
        t.timeout.connect(callback)
        self._startup_timers.append(t)
        t.start(int(delay_ms))
        return t

    def _start_ide_bridge(self):
        if getattr(self, "_is_shutting_down", False):
            return
        bridge_cfg = self.config.get("ide_bridge", {}) if isinstance(self.config, dict) else {}
        if not bridge_cfg.get("enabled", True):
            return
        preferred_port = int(bridge_cfg.get("port", DEFAULT_IDE_BRIDGE_PORT) or DEFAULT_IDE_BRIDGE_PORT)
        if self.ide_bridge_server is None:
            self.ide_bridge_server = IdeBridgeServer(preferred_port=preferred_port)
        self.ide_bridge_server.start(timeout=2.0)
        if hasattr(self, "settings_panel") and hasattr(self.settings_panel, "update_ide_bridge_status_ui"):
            self.settings_panel.update_ide_bridge_status_ui()

    def _on_remote_portrait_synced(self):
        if not (hasattr(self, "settings_panel") and hasattr(self.settings_panel, "refresh_portrait_ui")):
            return
        if self._is_settings_open():
            self._portrait_refresh_pending = False
            self.settings_panel.refresh_portrait_ui(reload_disk=False)
        else:
            self._portrait_refresh_pending = True

    def _start_telegram_delayed(self):
        if getattr(self, "_is_shutting_down", False):
            return
        if self.telegram_thread is None:
            self.telegram_thread = TelegramBotThread(parent=self)
            self.telegram_thread.portrait_synced.connect(self._on_remote_portrait_synced)
            self.telegram_thread.cloud_history_pulled.connect(self._on_cloud_history_pulled)
            self.telegram_thread.care_checkin_requested.connect(lambda st: __import__("services.care_state", fromlist=["handle_care_checkin_for_main_window"]).handle_care_checkin_for_main_window(self, st))
            self.telegram_thread.proactive_dispatch_received.connect(lambda pl: __import__("services.proactive_director", fromlist=["deliver_proactive_dispatch_to_main_window"]).deliver_proactive_dispatch_to_main_window(self, pl))
            self.telegram_thread.access_revoked.connect(self._on_access_revoked)
            self.telegram_thread.start()

    def _check_updates(self):
        if getattr(self, "_is_shutting_down", False):
            return
        self.update_checker = UpdateCheckerThread(parent=self)
        self.update_checker.update_available.connect(self.on_update_found)
        self.update_checker.start()

    def on_update_found(self, new_ver: str, changelog: str, download_url: str):
        self.settings_panel.set_update_available(new_ver, changelog, download_url)
        self.update_badge_btn.setToolTip(f"Доступно обновление Akira v{new_ver}")
        self.update_badge_btn.update_icon()
        self.update_badge_btn.show()

    def open_settings_for_update(self):
        if not self._is_settings_open():
            self.toggle_settings()
        self.settings_panel.scroll_to_bottom()

    def _build_rounded_window_region(self, x: int, y: int, width: int, height: int, radius: float = 16.0):
        from PyQt6.QtGui import QRegion
        w = max(1, int(width))
        h = max(1, int(height))
        path = QPainterPath()
        path.addRoundedRect(QRectF(float(x), float(y), float(w), float(h)), radius, radius)
        return QRegion(path.toFillPolygon().toPolygon())

    def _sync_windows_rounded_frame(self):
        if sys.platform != "win32":
            return
        if hasattr(self, "bg_frame") and self.bg_frame._reveal_width is not None:
            cur_w = int(self.bg_frame._reveal_width)
        elif getattr(self, "window_mode", "normal") == "extended":
            cur_w = self.EXTENDED_WIDTH
        else:
            cur_w = self.NORMAL_WIDTH
        if cur_w < self.EXTENDED_WIDTH or getattr(self, "_is_mode_animating", False):
            self._update_click_mask(cur_w)
        else:
            self.clearMask()

    def _update_click_mask(self, width: int):
        if sys.platform != "win32":
            self.clearMask()
            return
        w = max(1, min(self.EXTENDED_WIDTH, int(width)))
        x_local = self.EXTENDED_WIDTH - w
        self.setMask(self._build_rounded_window_region(x_local, 0, w, self.WINDOW_HEIGHT, radius=16.0))

    def _prepare_linux_expand_window(self, on_ready=None):
        """Единоразово расширяет единое окно X11 до EXTENDED_WIDTH без сдвига правой панели перед плавным reveal."""
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        cur_right = self.x() + self.width()
        target_x = max(avail.left(), cur_right - self.EXTENDED_WIDTH)
        cur_y = self.y()

        def _apply_children():
            self.bg_frame.set_reveal_width(self.NORMAL_WIDTH, anchor_right=True)
            self.bg_frame.setGeometry(0, 0, self.EXTENDED_WIDTH, self.WINDOW_HEIGHT)
            if hasattr(self, "studio_panel"):
                self.studio_panel.setGeometry(
                    2, 2, self.EXTENDED_WIDTH - self.NORMAL_WIDTH - 2, self.WINDOW_HEIGHT - 4
                )
            if hasattr(self, "right_area"):
                self.right_area.setGeometry(
                    self.EXTENDED_WIDTH - self.NORMAL_WIDTH + 2, 2,
                    self.NORMAL_WIDTH - 4, self.WINDOW_HEIGHT - 4,
                )
            self.clearMask()

        self._run_linux_x11_resize_handoff(
            target_x, cur_y, self.EXTENDED_WIDTH, _apply_children, on_done=on_ready
        )

    def _on_expand_step(self, val):
        w = int(round(val))
        if sys.platform == "win32":
            prev_w = self.bg_frame._reveal_width if self.bg_frame._reveal_width is not None else self.NORMAL_WIDTH
            self.bg_frame.set_reveal_width(w, anchor_right=True)
            if w >= prev_w:
                self.bg_frame.repaint()
                self._update_click_mask(w)
            else:
                self.bg_frame.update()
        elif self._uses_stationary_expand_linux():
            self.bg_frame.set_reveal_width(w, anchor_right=True)
            self.clearMask()
        else:
            target_w = max(self.NORMAL_WIDTH, min(self.EXTENDED_WIDTH, w))
            self.bg_frame.set_reveal_width(None)
            self.resize(target_w, self.WINDOW_HEIGHT)
            self.bg_frame.setGeometry(0, 0, target_w, self.WINDOW_HEIGHT)
            if hasattr(self, "right_area"):
                self.right_area.setGeometry(max(2, target_w - self.NORMAL_WIDTH + 2), 2, self.NORMAL_WIDTH - 4, self.WINDOW_HEIGHT - 4)
            self.clearMask()

    def _expand_anim_bounds(self) -> tuple[float, float]:
        return (float(self.NORMAL_WIDTH), float(self.EXTENDED_WIDTH))

    def _apply_collapsed_geometry(self, on_done=None):
        if sys.platform == "win32":
            self.bg_frame.set_reveal_width(self.NORMAL_WIDTH, anchor_right=True)
            self.bg_frame.repaint()
            self._update_click_mask(self.NORMAL_WIDTH)
            if on_done is not None:
                on_done()
        elif self._uses_stationary_expand_linux():
            cur_right = self.x() + self.width()
            cur_y = self.y()
            target_x = cur_right - self.NORMAL_WIDTH

            def _apply_children():
                self.bg_frame.set_reveal_width(None)
                self.bg_frame.setGeometry(0, 0, self.NORMAL_WIDTH, self.WINDOW_HEIGHT)
                if hasattr(self, "right_area"):
                    self.right_area.setGeometry(2, 2, self.NORMAL_WIDTH - 4, self.WINDOW_HEIGHT - 4)
                self.clearMask()

            self._run_linux_x11_resize_handoff(
                target_x, cur_y, self.NORMAL_WIDTH, _apply_children, on_done=on_done
            )
        else:
            self._on_expand_step(self.NORMAL_WIDTH)
            if on_done is not None:
                on_done()

    def _ensure_studio_opacity_effect(self, initial_opacity: float) -> QGraphicsOpacityEffect:
        existing = self.studio_panel.graphicsEffect()
        if isinstance(existing, QGraphicsOpacityEffect):
            effect = existing
        else:
            effect = QGraphicsOpacityEffect(self.studio_panel)
            self.studio_panel.setGraphicsEffect(effect)
        effect.setOpacity(float(initial_opacity))
        self.studio_opacity = effect
        if hasattr(self, "studio_fade_anim") and self.studio_fade_anim is not None:
            self.studio_fade_anim.setTargetObject(effect)
        return effect

    def _clear_studio_opacity_effect(self) -> None:
        existing = self.studio_panel.graphicsEffect()
        if isinstance(existing, QGraphicsOpacityEffect):
            self.studio_panel.setGraphicsEffect(None)

    def _apply_expanded_geometry(self):
        if sys.platform == "win32":
            self.bg_frame.set_reveal_width(self.EXTENDED_WIDTH, anchor_right=True)
            self.bg_frame.repaint()
            self.clearMask()
        elif self._uses_stationary_expand_linux():
            if self.width() != self.EXTENDED_WIDTH:
                self._prepare_linux_expand_window()
            self.bg_frame.set_reveal_width(self.EXTENDED_WIDTH, anchor_right=True)
            self.clearMask()
        else:
            self._on_expand_step(self.EXTENDED_WIDTH)

    def toggle_extended_mode(self):
        if getattr(self, '_is_mode_animating', False):
            return
        if self.is_mini_mode or getattr(self, 'window_mode', 'normal') == "mini":
            return

        is_expanding = (self.window_mode == "normal")
        self.window_mode = "extended" if is_expanding else "normal"
        self.update_title_icons()
        self._is_mode_animating = True
        start_w, end_w = self._expand_anim_bounds()

        if is_expanding:
            if self.right_panel.isVisible():
                self._do_toggle_chat(force_close=True)

            self.studio_panel.hide()
            self._ensure_studio_opacity_effect(0.0)

            try:
                self.expand_anim.finished.disconnect()
            except Exception as e:
                logger.debug("expand_anim finished disconnect skipped: %s", e)

            self.expand_anim.stop()
            self.expand_anim.setDuration(620)
            self.expand_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
            self.expand_anim.setStartValue(start_w)
            self.expand_anim.setEndValue(end_w)

            def on_expand_finished():
                self._apply_expanded_geometry()
                self._ensure_studio_opacity_effect(0.0)
                self.studio_panel.show()
                try:
                    self.studio_fade_anim.finished.disconnect()
                except Exception as e:
                    logger.debug("studio_fade_anim expand disconnect skipped: %s", e)
                self.studio_fade_anim.stop()
                self.studio_fade_anim.setDuration(280)
                self.studio_fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                self.studio_fade_anim.setStartValue(0.0)
                self.studio_fade_anim.setEndValue(1.0)

                def on_fade_in_finished():
                    self._clear_studio_opacity_effect()
                    self._is_mode_animating = False
                    self.invalidate_taskbar_thumbnail()

                self.studio_fade_anim.finished.connect(on_fade_in_finished)
                self.studio_fade_anim.start()

            self.expand_anim.finished.connect(on_expand_finished)
            if self._uses_stationary_expand_linux():
                self._prepare_linux_expand_window(on_ready=self.expand_anim.start)
            else:
                self.expand_anim.start()

        else:
            self.command_parser.llm.set_model(self._get_preferred_chat_model())

            try:
                self.studio_fade_anim.finished.disconnect()
            except Exception as e:
                logger.debug("studio_fade_anim collapse disconnect skipped: %s", e)
            self.studio_fade_anim.stop()
            cur_op = (
                float(self.studio_panel.graphicsEffect().opacity())
                if isinstance(self.studio_panel.graphicsEffect(), QGraphicsOpacityEffect)
                else 1.0
            )
            self._ensure_studio_opacity_effect(cur_op)
            self.studio_fade_anim.setDuration(200)
            self.studio_fade_anim.setEasingCurve(QEasingCurve.Type.InQuad)
            self.studio_fade_anim.setStartValue(cur_op)
            self.studio_fade_anim.setEndValue(0.0)

            def on_fade_out_finished():
                self._clear_studio_opacity_effect()
                self.studio_panel.hide()
                self.bg_frame.update()

                try:
                    self.expand_anim.finished.disconnect()
                except Exception as e:
                    logger.debug("expand_anim collapse disconnect skipped: %s", e)
                self.expand_anim.stop()
                self.expand_anim.setDuration(580)
                self.expand_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
                self.expand_anim.setStartValue(end_w)
                self.expand_anim.setEndValue(start_w)

                def on_collapse_finished():
                    def _done():
                        self._is_mode_animating = False
                        self.invalidate_taskbar_thumbnail()

                    self._apply_collapsed_geometry(on_done=_done)

                self.expand_anim.finished.connect(on_collapse_finished)
                self.expand_anim.start()

            self.studio_fade_anim.finished.connect(on_fade_out_finished)
            self.studio_fade_anim.start()

    def toggle_mini_mode(self):
        if getattr(self, '_is_mode_animating', False):
            return

        if self.is_mini_mode:
            self.restore_from_mini()
            return

        self._is_mode_animating = True

        # Если открыт маленький чат или настройки — мягко закрываем их перед уходом в мини-режим
        if self.right_panel.isVisible() and self.right_panel.height() > 10:
            self._do_toggle_chat(force_close=True)
        if self._is_settings_open():
            self._do_toggle_settings(force_close=True)

        # Фаза 1: если открыта Студия, сначала растворяем её и сворачиваем корпус
        if self.window_mode == "extended":
            self.window_mode = "normal"
            self.update_title_icons()
            self.command_parser.llm.set_model(self._get_preferred_chat_model())
            start_w, end_w = self._expand_anim_bounds()

            try:
                self.studio_fade_anim.finished.disconnect()
            except Exception as e:
                logger.debug("studio_fade_anim mini disconnect skipped: %s", e)
            self.studio_fade_anim.stop()
            cur_op = (
                float(self.studio_panel.graphicsEffect().opacity())
                if isinstance(self.studio_panel.graphicsEffect(), QGraphicsOpacityEffect)
                else 1.0
            )
            self._ensure_studio_opacity_effect(cur_op)
            self.studio_fade_anim.setDuration(170)
            self.studio_fade_anim.setEasingCurve(QEasingCurve.Type.InQuad)
            self.studio_fade_anim.setStartValue(cur_op)
            self.studio_fade_anim.setEndValue(0.0)

            def _after_studio_fade():
                self._clear_studio_opacity_effect()
                self.studio_panel.hide()
                self.bg_frame.update()
                try:
                    self.expand_anim.finished.disconnect()
                except Exception as e:
                    logger.debug("expand_anim mini disconnect skipped: %s", e)
                self.expand_anim.stop()
                self.expand_anim.setDuration(280)
                self.expand_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
                self.expand_anim.setStartValue(end_w)
                self.expand_anim.setEndValue(start_w)

                def _after_studio_collapse():
                    self._apply_collapsed_geometry(on_done=self._start_mini_enter_transition)

                self.expand_anim.finished.connect(_after_studio_collapse)
                self.expand_anim.start()

            self.studio_fade_anim.finished.connect(_after_studio_fade)
            self.studio_fade_anim.start()
        else:
            self._start_mini_enter_transition()

    def _get_mini_focus_animator(self) -> FocusWindowAnimator:
        animator = getattr(self, "_mini_focus_animator", None)
        blur_target = getattr(self.mini_window, "container", None)
        if animator is None:
            animator = FocusWindowAnimator(
                self.mini_window,
                blur_target=blur_target,
                open_duration_ms=210,
                close_duration_ms=190,
                max_blur_radius=8.0,
                y_offset_px=0,
            )
            self._mini_focus_animator = animator
        else:
            animator.set_blur_target(blur_target)
        return animator

    def _get_mini_main_animator(self) -> FocusWindowAnimator:
        animator = getattr(self, "_mini_main_animator", None)
        blur_target = getattr(self, "bg_frame", None)
        if animator is None:
            animator = FocusWindowAnimator(
                self,
                blur_target=blur_target,
                open_duration_ms=230,
                close_duration_ms=210,
                max_blur_radius=10.0,
                y_offset_px=0,
                parent=self,
            )
            self._mini_main_animator = animator
        else:
            animator.set_blur_target(blur_target)
        return animator

    def _persist_mini_mode_state(self, is_mini: bool) -> None:
        cfg = load_config()
        cfg["is_mini_mode"] = bool(is_mini)
        if isinstance(self.config, dict):
            self.config["is_mini_mode"] = bool(is_mini)
        save_config(cfg)

    def _start_mini_enter_transition(self):
        screen = QGuiApplication.primaryScreen().availableGeometry()
        cur_pos = self.pos()

        visible_x = cur_pos.x() + max(0, self.width() - self.NORMAL_WIDTH)
        visible_y = cur_pos.y()
        target_x = visible_x + (self.NORMAL_WIDTH - 460)
        target_y = visible_y + (self.WINDOW_HEIGHT - 56)

        target_x = max(screen.left() + 10, min(target_x, screen.right() - 470))
        target_y = max(screen.top() + 10, min(target_y, screen.bottom() - 66))

        self.is_mini_mode = True
        self.window_mode = "mini"
        if isinstance(self.config, dict):
            self.config["is_mini_mode"] = True
        self.update_title_icons()

        self._set_main_effects_paused(True)

        def _spawn_mini():
            self.mini_window.mini_mic.set_emotion(self.left_panel.target_emotion)
            self.mini_window.mini_mic.intro_progress = 1.0
            self.mini_window.mini_mic.morph_scale = 1.0
            if hasattr(self.mini_window.mini_mic, "set_transition_paused"):
                self.mini_window.mini_mic.set_transition_paused(True)
            self.mini_window.setWindowOpacity(0.0)
            self.mini_window.show_at(target_x, target_y)

            def _on_mini_shown():
                self.mini_window.setWindowOpacity(1.0)
                if hasattr(self.mini_window.mini_mic, "set_transition_paused"):
                    self.mini_window.mini_mic.set_transition_paused(False)
                self._is_mode_animating = False
                self._mini_transition_refs.clear()
                self._persist_mini_mode_state(True)

            mini_anim = self._get_mini_focus_animator().animate_open(
                start_opacity=0.0,
                include_pos=False,
                include_opacity=True,
                on_finished=_on_mini_shown,
            )
            self._mini_transition_refs = [mini_anim]

        def _on_main_faded():
            _spawn_mini()
            self.hide()
            self.move(cur_pos)
            self.setWindowOpacity(1.0)
            self._set_main_effects_paused(False)

        main_anim = self._get_mini_main_animator().animate_close(
            include_pos=False,
            include_opacity=True,
            clear_blur_on_finish=True,
            on_finished=_on_main_faded,
        )
        self._mini_transition_refs = [main_anim]

    def restore_from_mini(self):
        if getattr(self, '_is_mode_animating', False):
            return

        self._is_mode_animating = True
        screen = QGuiApplication.primaryScreen().availableGeometry()
        mini_pos = self.mini_window.pos()

        target_w = self.EXTENDED_WIDTH if sys.platform == "win32" else self.NORMAL_WIDTH
        target_x = mini_pos.x() + 460 - target_w
        target_y = mini_pos.y() + 56 - self.WINDOW_HEIGHT

        target_x = max(screen.left() + 10, min(target_x, screen.right() - target_w - 10))
        target_y = max(screen.top() + 10, min(target_y, screen.bottom() - self.WINDOW_HEIGHT - 10))

        self.is_mini_mode = False
        self.window_mode = "normal"
        if isinstance(self.config, dict):
            self.config["is_mini_mode"] = False
        self.update_title_icons()

        if hasattr(self.mini_window.mini_mic, "set_transition_paused"):
            self.mini_window.mini_mic.set_transition_paused(True)

        def _spawn_main():
            self._apply_collapsed_geometry()

            self.left_panel.set_emotion(self.mini_window.mini_mic.target_emotion)
            self.left_panel.intro_progress = 1.0
            self.left_panel.morph_scale = 1.0
            self._set_main_effects_paused(True)

            self.setWindowOpacity(0.0)
            self.move(target_x, target_y)
            QWidget.show(self)
            self.raise_()
            self.activateWindow()
            self._apply_main_window_acrylic()

            def _on_main_shown():
                self.setWindowOpacity(1.0)
                self._set_main_effects_paused(False)
                self._is_mode_animating = False
                self._mini_transition_refs.clear()
                self._persist_mini_mode_state(False)

            main_anim = self._get_mini_main_animator().animate_open(
                start_opacity=0.0,
                include_pos=False,
                include_opacity=True,
                on_finished=_on_main_shown,
            )
            self._mini_transition_refs = [main_anim]

        def _on_mini_hidden():
            _spawn_main()
            self.mini_window.hide()
            self.mini_window.setWindowOpacity(1.0)
            if hasattr(self.mini_window.mini_mic, "set_transition_paused"):
                self.mini_window.mini_mic.set_transition_paused(False)

        mini_anim = self._get_mini_focus_animator().animate_close(
            include_pos=False,
            include_opacity=True,
            clear_blur_on_finish=True,
            on_finished=_on_mini_hidden,
        )
        self._mini_transition_refs = [mini_anim]

    def send_mini_message(self, text: str):
        if not self.ui_revealed or not text.strip():
            return

        if hasattr(self, 'tts_thread') and self.tts_thread.isRunning():
            self.tts_thread.stop()
        self.left_panel.set_speaking(False)
        self.mini_window.mini_mic.set_speaking(False)

        self.chat_history.append(f"Вы: {text}")

        text_low = text.lower()
        if any(w in text_low for w in ["заблокируй", "залочь", "заблокировать", "залочить"]):
            self.absence_start_time = time.time()
            if self.presence_manager:
                self.presence_manager.set_manual_absence(grace_period=10)

        self.mini_window.clear_input()
        self.mini_window.set_input_enabled(False)

        self.mini_text_worker = CommandWorker(self.command_parser, text, is_voice=False, parent=self)
        self.mini_text_worker.result_ready.connect(self.on_mini_text_command_finished)
        self.mini_text_worker.start()

    def on_mini_text_command_finished(self, response):
        self.mini_window.randomize_placeholder()
        self.mini_window.set_input_enabled(True)

        if response:
            if isinstance(response, dict):
                chat_text = response.get("chat", "") or response.get("voice", "")
                voice_text = response.get("voice", "")
                emotion = response.get("emotion", "neutral")
            else:
                chat_text = voice_text = str(response)
                emotion = getattr(self.command_parser, "last_emotion", "neutral")

            self.left_panel.set_emotion(emotion)
            self.mini_window.mini_mic.set_emotion(emotion)
            self.right_panel.set_emotion(emotion)

            if chat_text:
                self.stream_text_to_chat(chat_text)
            if voice_text:
                self.speak_reply(voice_text, is_whisper=False)

            self._handle_command_action(response)

    def _handle_command_action(self, response):
        if not isinstance(response, dict):
            return
        act = response.get("action")
        if act == "enable_game_mode":
            QTimer.singleShot(600, lambda: self.toggle_game_mode(enable=True, announce=False))
        elif act == "punitive_lock":
            QTimer.singleShot(1800, SystemActions.lock_screen)
        elif act == "retaliation_track":
            QTimer.singleShot(1200, lambda: SystemActions.play_music("synthwave"))
        elif act == "install_vlc_and_play":
            movie_payload = response.get("movie_payload") or {}
            QTimer.singleShot(150, lambda p=movie_payload: self._start_vlc_install(p))
        elif act == "download_torrserver_and_play":
            movie_payload = response.get("movie_payload") or {}
            QTimer.singleShot(150, lambda p=movie_payload: self._start_torrserver_download(p))
        elif act == "move_window":
            move_target = str(response.get("move_target") or "center")
            self._handle_whoosh_window_move(move_target)

    def _handle_whoosh_window_move(self, move_target: str):
        from gui.controllers.window_navigator import handle_whoosh_move_for_main_window
        handle_whoosh_move_for_main_window(self, move_target)

    def _start_vlc_install(self, movie_payload: dict):
        if getattr(self, "_vlc_install_worker", None) and self._vlc_install_worker.isRunning():
            return
        self._vlc_install_worker = VlcInstallWorker(movie_payload, parent=self)
        self._vlc_install_worker.playback_ready.connect(self._on_vlc_playback_ready)
        self._vlc_install_worker.need_torrserver.connect(self._on_vlc_need_torrserver)
        self._vlc_install_worker.install_failed.connect(self._on_vlc_install_failed)
        self._vlc_install_worker.start()

    def _on_vlc_playback_ready(self, stream_url: str, title: str):
        from services.torrent.vlc_player import vlc_player
        vlc_player.play(stream_url, title)
        chat_msg = f"VLC установлен! Подключаюсь к раздаче «{title}» и буферизирую поток... Открываю VLC 🍿"
        voice_msg = "Плеер установлен! Буферизирую поток, фильм сейчас начнется."
        self.stream_text_to_chat(chat_msg)
        self.speak_reply(voice_msg, is_whisper=False)

    def _on_vlc_need_torrserver(self, movie_payload: dict):
        warn_msg = "Плеер VLC установлен! Теперь скачаю движок TorrServer и сразу включу кино!"
        self.stream_text_to_chat(warn_msg)
        self.speak_reply(warn_msg, is_whisper=False)
        self._start_torrserver_download(movie_payload)

    def _on_vlc_install_failed(self, err_msg: str):
        from services.torrent.vlc_player import vlc_player
        vlc_player.open_download_page()
        self.stream_text_to_chat(f"⚠️ {err_msg}")
        self.speak_reply("Не удалось автоматически установить VLC. Открываю страницу загрузки.", is_whisper=False)

    def _start_torrserver_download(self, movie_payload: dict):
        if getattr(self, "_torrserver_download_worker", None) and self._torrserver_download_worker.isRunning():
            return
        self._torrserver_download_worker = TorrServerDownloadWorker(movie_payload, parent=self)
        self._torrserver_download_worker.playback_ready.connect(self._on_torrserver_playback_ready)
        self._torrserver_download_worker.download_failed.connect(self._on_torrserver_download_failed)
        self._torrserver_download_worker.start()

    def _on_torrserver_playback_ready(self, stream_url: str, title: str):
        from services.torrent.vlc_player import vlc_player
        vlc_player.play(stream_url, title)
        chat_msg = f"TorrServer установлен! Подключаюсь к раздаче «{title}» и буферизирую поток... Открываю VLC 🍿"
        voice_msg = "Движок загружен! Буферизирую поток, фильм сейчас начнется."
        self.stream_text_to_chat(chat_msg)
        self.speak_reply(voice_msg, is_whisper=False)

    def _on_torrserver_download_failed(self, err_msg: str):
        self.stream_text_to_chat(f"⚠️ {err_msg}")
        self.speak_reply("Не удалось загрузить или запустить TorrServer.", is_whisper=False)

    def init_ui(self):
        ui_font_path = get_resource_path("assets", "fonts", "Arian_normal.otf")
        ui_font_id = QFontDatabase.addApplicationFont(ui_font_path)
        if ui_font_id != -1:
            families = QFontDatabase.applicationFontFamilies(ui_font_id)
            self.font_family = families[0] if families else get_ui_fallback_font()
        else:
            self.font_family = get_ui_fallback_font()

        chat_font_path = get_resource_path("assets", "fonts", "J Audio Cassette.otf")
        chat_font_id = QFontDatabase.addApplicationFont(chat_font_path)
        if chat_font_id != -1:
            chat_families = QFontDatabase.applicationFontFamilies(chat_font_id)
            self.chat_font_family = chat_families[0] if chat_families else self.font_family
        else:
            self.chat_font_family = self.font_family

        self.custom_font = QFont(self.font_family, 11)
        self.setFont(self.custom_font)

        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)

        # На Windows окно ОС зафиксировано на EXTENDED_WIDTH (Zero-Move + DwmSetIconicThumbnail, без перестройки layout и без моргания);
        # на Linux единое окно имеет компактную ширину NORMAL_WIDTH и на X11 раскрывается без дёргания за счёт reveal-слоя.
        self.bg_frame = BackgroundFrame(self)
        self.bg_frame.setObjectName("CentralWidget")

        if sys.platform == "win32":
            self.setFixedSize(self.EXTENDED_WIDTH, self.WINDOW_HEIGHT)
            self.bg_frame.setGeometry(0, 0, self.EXTENDED_WIDTH, self.WINDOW_HEIGHT)
            self.bg_frame.set_reveal_width(self.NORMAL_WIDTH, anchor_right=True)
            self._update_click_mask(self.NORMAL_WIDTH)
            right_x = self.EXTENDED_WIDTH - self.NORMAL_WIDTH + 2
        else:
            self.setMinimumSize(self.NORMAL_WIDTH, self.WINDOW_HEIGHT)
            self.setMaximumSize(self.EXTENDED_WIDTH, self.WINDOW_HEIGHT)
            self.resize(self.NORMAL_WIDTH, self.WINDOW_HEIGHT)
            self.bg_frame.setGeometry(0, 0, self.NORMAL_WIDTH, self.WINDOW_HEIGHT)
            self.bg_frame.set_reveal_width(None)
            self.clearMask()
            right_x = 2

        self.studio_panel = StudioFrame(self.bg_frame, main_window=self)
        self.studio_panel.setGeometry(
            2, 2, self.EXTENDED_WIDTH - self.NORMAL_WIDTH - 2, self.WINDOW_HEIGHT - 4
        )
        self.studio_panel.hide()

        self.studio_opacity = QGraphicsOpacityEffect(self.studio_panel)
        self.studio_opacity.setOpacity(0.0)
        self.studio_panel.setGraphicsEffect(self.studio_opacity)

        self.right_area = QWidget(self.bg_frame)
        self.right_area.setGeometry(right_x, 2, self.NORMAL_WIDTH - 4, self.WINDOW_HEIGHT - 4)

        # 2. Правая часть со сферой (основное тело)
        right_area_layout = QVBoxLayout(self.right_area)
        right_area_layout.setContentsMargins(0, 0, 0, 0)
        right_area_layout.setSpacing(0)

        # Горизонтальная плашка кнопок с отступом снизу в 8px до контента
        title_bar = QHBoxLayout()
        title_bar.setContentsMargins(0, 2, 6, 8)
        title_bar.addStretch()

        self.title_btns_widget = TitleBarFadeContainer()
        self.title_btns_widget.setObjectName("TitleBtnsWidget")
        title_btns_layout = QHBoxLayout(self.title_btns_widget)
        title_btns_layout.setContentsMargins(4, 2, 4, 2)
        title_btns_layout.setSpacing(3)

        self.is_toolbar_compact = bool(self.config.get("toolbar_compact", False)) if isinstance(self.config, dict) else False

        self.toolbar_extra_group = CollapsibleToolbarGroup(self.title_btns_widget)

        self.toolbar_toggle_btn = EmotionHoverButton(
            SVG_CHEVRON_LEFT if self.is_toolbar_compact else SVG_CHEVRON_RIGHT,
            main_window=self,
        )
        self.toolbar_toggle_btn.setToolTip("Развернуть панель" if self.is_toolbar_compact else "Свернуть панель")
        self.toolbar_toggle_btn.clicked.connect(self.toggle_toolbar_compact)
        self.toolbar_extra_group.set_toggle_button(self.toolbar_toggle_btn)

        self.game_mode_btn = EmotionHoverButton(SVG_GAMEPAD, main_window=self)
        self.game_mode_btn.setToolTip("Игровой режим (отключить реакции на речь)")
        self.game_mode_btn.clicked.connect(lambda: self.toggle_game_mode())
        self.toolbar_extra_group.add_button(self.game_mode_btn)

        self.mute_btn = EmotionHoverButton(SVG_VOLUME, main_window=self)
        self.mute_btn.clicked.connect(self.toggle_mute)
        self.toolbar_extra_group.add_button(self.mute_btn)

        self.studio_btn = EmotionHoverButton(SVG_STUDIO, main_window=self)
        self.studio_btn.clicked.connect(self.toggle_extended_mode)
        self.toolbar_extra_group.add_button(self.studio_btn)

        self.mini_mode_btn = EmotionHoverButton(SVG_MINI, main_window=self)
        self.mini_mode_btn.clicked.connect(self.toggle_mini_mode)
        self.toolbar_extra_group.add_button(self.mini_mode_btn)

        self.toolbar_extra_group.set_collapsed(self.is_toolbar_compact, animate=False)
        title_btns_layout.addWidget(self.toolbar_extra_group)

        self.toggle_chat_btn = EmotionHoverButton(SVG_CHAT, main_window=self)
        self.toggle_chat_btn.clicked.connect(self.toggle_chat)
        title_btns_layout.addWidget(self.toggle_chat_btn)

        self.settings_btn = EmotionHoverButton(SVG_SETTINGS, main_window=self)
        self.settings_btn.clicked.connect(self.toggle_settings)
        title_btns_layout.addWidget(self.settings_btn)

        self.update_badge_btn = EmotionHoverButton(SVG_UPDATE, main_window=self)
        self.update_badge_btn.setObjectName("UpdateNotificationBadge")
        self.update_badge_btn.clicked.connect(self.open_settings_for_update)
        self.update_badge_btn.hide()
        title_btns_layout.addWidget(self.update_badge_btn)

        self.min_btn = EmotionHoverButton(SVG_MINIMIZE, main_window=self)
        self.min_btn.setToolTip("Скрыть в трей")
        self.min_btn.clicked.connect(self.close_animated)
        title_btns_layout.addWidget(self.min_btn)

        self.exit_btn = EmotionHoverButton(SVG_POWER, main_window=self)
        self.exit_btn.setObjectName("ExitBtn")
        self.exit_btn.setToolTip("Выключить Акиру")
        self.exit_btn.clicked.connect(self.exit_app)
        title_btns_layout.addWidget(self.exit_btn)

        title_bar.addWidget(self.title_btns_widget)
        right_area_layout.addLayout(title_bar)

        self.content_layout = QGridLayout()
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(0)

        self.mic_chat_container = QWidget()
        mic_chat_layout = QVBoxLayout(self.mic_chat_container)
        mic_chat_layout.setContentsMargins(0, 0, 0, 0)
        mic_chat_layout.setSpacing(0)

        self.left_panel = AkiraMicWidget(self)
        left_layout = QVBoxLayout(self.left_panel)
        left_layout.setContentsMargins(15, 0, 0, 12)
        left_layout.addStretch()
        mic_chat_layout.addWidget(self.left_panel)

        self.right_panel = ChatFrame()
        self.right_panel.setObjectName("RightPanel")
        self.right_panel.setFixedHeight(0)
        self.right_panel.hide()
        mic_chat_layout.addWidget(self.right_panel)

        self.content_layout.addWidget(self.mic_chat_container, 0, 0)

        # Панель настроек: открывается под плашкой кнопок
        self.settings_panel = SettingsFrame()
        self.settings_panel.setObjectName("SettingsPanel")
        self.settings_panel.setFixedHeight(500)
        settings_target_w = (self.NORMAL_WIDTH - 12) - 12
        self.settings_panel.setFixedWidth(settings_target_w)
        self.settings_panel.hide()
        self._settings_open = False
        self.settings_panel.speak_requested.connect(self.speak_reply)
        self.settings_panel.vision_state_changed.connect(self.on_vision_state_changed)
        self.settings_panel.live_vision_state_changed.connect(self.on_live_vision_state_changed)
        self.settings_panel.fps_changed.connect(self.apply_framerate)

        self.content_layout.addWidget(self.settings_panel, 0, 0,
                                      Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        right_area_layout.addLayout(self.content_layout)

        self.right_panel.set_fonts(self.font_family, self.chat_font_family)
        self.chat_history = self.right_panel.chat_history
        self.chat_history.setFont(QFont(self.chat_font_family, 11))
        self.input_field = self.right_panel.input_field
        self.input_field.setFont(QFont(self.chat_font_family, 12))
        self.input_field.setTextMargins(0, max(2, self.input_field.fontMetrics().descent()), 0, 0)
        self.send_button = self.right_panel.send_button
        self.send_button.setFont(QFont(self.font_family, 12))

        self.input_field.returnPressed.connect(self.send_message)
        self.send_button.clicked.connect(self.send_message)
        self.right_panel.chat_model_changed.connect(self._on_chat_model_changed)
        self._sync_chat_model_from_panel()

        self.title_btns_opacity = QGraphicsOpacityEffect(self.title_btns_widget)
        self.title_btns_opacity.setOpacity(0.0)
        self.title_btns_widget.setGraphicsEffect(self.title_btns_opacity)

        self.title_btns_anim = QPropertyAnimation(self.title_btns_opacity, b"opacity")
        self.title_btns_anim.setDuration(700)
        self.title_btns_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.title_btns_anim.setStartValue(0.0)
        self.title_btns_anim.setEndValue(1.0)
        self.title_btns_anim.finished.connect(lambda: self.title_btns_widget.setGraphicsEffect(None))

        self.title_btns_widget.hide()
        self.set_ui_interactive(False)

        self.settings_anim_group = None

        self.chat_anim = QVariantAnimation(self)
        self.chat_anim.setDuration(340)
        self.chat_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.chat_anim.valueChanged.connect(self._on_chat_anim_step)
        self.chat_anim.finished.connect(self._on_chat_anim_finished)
        self._is_chat_animating = False
        self._pending_action = None

        self.bg_frame.set_mic_widget(self.left_panel)

        self.mini_window = MiniWindow(theme=self.current_theme, font_family=self.font_family)
        if not self.windowIcon().isNull():
            self.mini_window.setWindowIcon(self.windowIcon())
        self.mini_window.input_field.setFont(QFont(self.chat_font_family, 12))
        self.mini_window.input_field.setTextMargins(
            0, max(2, self.mini_window.input_field.fontMetrics().descent()), 0, 0
        )
        self.mini_window.message_sent.connect(self.send_mini_message)
        self.mini_window.restore_requested.connect(self.restore_from_mini)
        self.mini_window.exit_requested.connect(self.exit_app)
        self.mini_window.mini_mic.clicked.connect(self.toggle_manual_listen)

        self.mini_left_panel = self.mini_window.mini_mic

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.ToolTip:
            return True
        return super().eventFilter(obj, event)

    def check_battery_status(self):
        try:
            battery = psutil.sensors_battery()
            if battery is None:
                return

            if battery.power_plugged:
                self.warned_battery_50 = False
                self.warned_battery_25 = False
                self.warned_battery_tg_30 = False
                return

            percent = battery.percent

            if percent <= 30 and not getattr(self, 'warned_battery_tg_30', False):
                self.warned_battery_tg_30 = True
                from services.telegram.notifier import send_telegram_notification
                send_telegram_notification(
                    f"🔋 **Внимание!** Батарея ноутбука разрядилась до **{percent}%**! Подключи зарядное устройство, чтобы не потерять работу."
                )

            if percent <= 25 and not self.warned_battery_25:
                self.warned_battery_25 = True
                self.warned_battery_50 = True
                msg = "Осталось всего двадцать пять процентов заряда. Подключи ноутбук к розетке, чтобы он не выключился!"
                self.chat_history.append(f"Акира: {msg}\n")
                self.speak_reply(msg)
            elif percent <= 50 and not self.warned_battery_50:
                self.warned_battery_50 = True
                msg = "Батарея разрядилась до половины. Осталось пятьдесят процентов."
                self.chat_history.append(f"Акира: {msg}\n")
                self.speak_reply(msg)
            elif percent > 55:
                self.warned_battery_50 = False
                self.warned_battery_25 = False
                self.warned_battery_tg_30 = False
            elif percent > 35:
                self.warned_battery_tg_30 = False
            elif percent > 30:
                self.warned_battery_25 = False
        except Exception as e:
            logger.debug("Battery poll check skipped: %s", e)

    def on_user_left(self):
        self.absence_start_time = time.time()
        SystemActions.lock_screen()

    def on_user_returned(self):
        cfg = load_config()
        user_name = cfg.get("user_name", "друг")

        elapsed = (time.time() - self.absence_start_time) if self.absence_start_time else 0
        self.absence_start_time = None

        if elapsed < 120:
            msg = random.choice([
                f"Ой, ты уже здесь! А я только плед поудобнее поправила. 🥰 Что делаем?",
                "Уже тут? Твоя суперспос+обность — решать дела за секунды! 😧",
                "Уже тут? Как я рада! А то без тебя здесь скучно. 🤗",
                f"Ты летаешь быстрее ветра, {user_name}! 😶‍🌫️ Я готова продолжать.",
                "А я только налила воображаемый чай... Ну ладно, продолжаем! 🥰",
                "Не можешь без меня долго? 😊💛",
                "А я только хотела устроить цифровую си+есту... ✨ Вся во внимании!"
            ])
        elif elapsed < 1800:
            msg = random.choice([
                "Две минуты — мало, тридцать — много, а сейчас — в самый раз! ☺️ Что на очереди?",
                f"Маленький перерыв — это полезно, {user_name}. Рада, что ты снова со мной! 😊",
                "Ты снова здесь! А я тут как раз считала облака за ок+ошком ☁️. Что делаем дальше?"
            ])
        elif elapsed < 7200:
            msg = random.choice([
                "О, знакомые всё лица! Вся во внимании! 🥰",
                "Рада видеть тебя в строю! Перерыв получился отличным, пора за дело. 😌",
                "Ура, ты снова здесь! Соскучиться я успела, но главное — ты снова на связи. 🤗💛"
            ])
        else:
            msg = random.choice([
                "Какая долгая разлука! Я очень сильно по тебе соскучилась. 🥺💛 Вся во внимании!",
                "Привет-привет! Время без тебя тянулось очень долго! 🥺💛",
                "Ого, целая вечность прошла! Я уже хотела писать тебе письмо в реальный мир. 😉💛",
                "Привет! Мой датчик радости сейчас зашкаливает. Больше так надолго не пропадай! 🥺💛"
            ])

        self.chat_history.append(f"Акира: {msg}\n")
        self.speak_reply(msg)

    def _handle_eye_fatigue_alert(self, msg: str, reason: str):
        if getattr(self, "is_game_mode", False):
            return
        cfg = load_config()
        if not cfg.get("modules", {}).get("eye_tracking", False):
            return
        is_dev = bool(cfg.get("is_developer", False))
        use_whisper = bool(cfg.get("is_whisper_mode", False))
        try:
            from audio.tts import is_night_whisper_hours
            use_whisper = use_whisper or is_night_whisper_hours()
        except Exception:
            pass
        try:
            from services.creator_bond import get_creator_bond_manager
            bond_mgr = get_creator_bond_manager()
            bond_mgr.report_eye_fatigue(is_developer=is_dev, is_game_mode=False, reason=reason, cfg=cfg)
            if is_dev and bond_mgr.should_use_care_whisper(
                is_developer=True,
                is_game_mode=False,
                is_muted=bool(getattr(self, "is_muted", False)),
                cfg=cfg,
            ):
                use_whisper = True
        except Exception as exc:
            logger.debug("Creator bond eye-fatigue report skipped: %s", exc)
        self.chat_history.append(f"Акира: {msg}\n")
        self.speak_reply(msg, is_whisper=use_whisper)

    def on_deep_drowsiness(self):
        user_name = load_config().get("user_name", "друг")
        self._handle_eye_fatigue_alert(
            f"{user_name}, тебе нужно поспать! Не забывай о своём здоровье!",
            "deep_drowsiness_sensor",
        )

    def on_frequent_blinking(self):
        user_name = load_config().get("user_name", "друг")
        self._handle_eye_fatigue_alert(
            f"{user_name}, сделай перерыв и отдохни!",
            "frequent_blinking_sensor",
        )

    def set_ui_interactive(self, enabled: bool):
        for attr in (
            "toolbar_toggle_btn", "min_btn", "exit_btn", "settings_btn",
            "studio_btn", "mini_mode_btn", "toggle_chat_btn", "game_mode_btn",
            "mute_btn", "update_badge_btn",
        ):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setEnabled(enabled)

    def toggle_toolbar_compact(self):
        self.is_toolbar_compact = not getattr(self, "is_toolbar_compact", False)
        compact_val = self.is_toolbar_compact
        if hasattr(self, "toolbar_extra_group"):
            self.toolbar_extra_group.set_collapsed(compact_val, animate=True)
        if hasattr(self, "toolbar_toggle_btn"):
            self.toolbar_toggle_btn.set_svg(SVG_CHEVRON_LEFT if compact_val else SVG_CHEVRON_RIGHT)
            self.toolbar_toggle_btn.setToolTip("Развернуть панель" if compact_val else "Свернуть панель")
        if isinstance(self.config, dict):
            self.config["toolbar_compact"] = compact_val
        QTimer.singleShot(350, lambda v=compact_val: threading.Thread(target=lambda: save_config({**load_config(), "toolbar_compact": v}), daemon=True).start())

    def toggle_mute(self):
        self.is_muted = not self.is_muted
        if self.is_muted:
            if hasattr(self, 'tts_thread') and self.tts_thread.isRunning():
                self.tts_thread.stop()
            if hasattr(self, 'left_panel'):
                self.left_panel.set_speaking(False)
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_speaking(False)

        self.update_title_icons()

        cfg = load_config()
        cfg["is_muted"] = self.is_muted
        if isinstance(self.config, dict):
            self.config["is_muted"] = self.is_muted
        save_config(cfg)

    def set_ambient_chatter_enabled(self, enabled: bool):
        self.is_ambient_chatter_enabled = bool(enabled)
        if isinstance(self.config, dict):
            self.config["is_ambient_chatter_enabled"] = self.is_ambient_chatter_enabled
        if self.is_ambient_chatter_enabled:
            self._schedule_ambient_chatter()
        elif hasattr(self, 'ambient_timer') and self.ambient_timer.isActive():
            self.ambient_timer.stop()

    def toggle_ambient_chatter(self):
        new_val = not getattr(self, 'is_ambient_chatter_enabled', True)
        self.set_ambient_chatter_enabled(new_val)
        cfg = load_config()
        cfg["is_ambient_chatter_enabled"] = self.is_ambient_chatter_enabled
        save_config(cfg)

    def _schedule_ambient_chatter(self, min_sec: int = 1500, max_sec: int = 3300):
        if getattr(self, '_is_shutting_down', False):
            return
        if not getattr(self, 'is_ambient_chatter_enabled', True):
            return
        if hasattr(self, 'ambient_timer'):
            delay_ms = random.randint(int(min_sec * 1000), int(max_sec * 1000))
            self.ambient_timer.start(delay_ms)

    def _reset_ambient_chatter_timer(self):
        self._last_user_interaction_ts = time.time()
        if getattr(self, 'is_ambient_chatter_enabled', True):
            self._schedule_ambient_chatter()

    def _is_media_actively_playing(self) -> bool:
        try:
            from services.yandex.yandex_music_manager import ym_manager
            if getattr(ym_manager, 'is_fading', False) or getattr(ym_manager, 'is_transitioning', False):
                return True
            if getattr(ym_manager, 'player', None) and ym_manager.player.is_playing():
                return True
        except Exception as e:
            logger.debug("YandexMusic active playback check skipped: %s", e)
        try:
            from services.torrent.vlc_player import vlc_player
            if vlc_player.is_playing():
                return True
        except Exception as e:
            logger.debug("VLC active playback check skipped: %s", e)
        return False

    def _can_trigger_ambient_chatter(self) -> bool:
        if getattr(self, '_is_shutting_down', False):
            return False
        if not getattr(self, 'is_ambient_chatter_enabled', True):
            return False
        if not getattr(self, 'ui_revealed', False):
            return False
        if getattr(self, 'is_game_mode', False) or getattr(self, 'is_muted', False):
            return False
        if getattr(self, '_ny_celebrating', False) or self._is_holiday_song_active():
            return False
        if (time.time() - getattr(self, '_last_user_interaction_ts', 0.0)) < 180.0:
            return False
        if hasattr(self, 'left_panel') and getattr(self.left_panel, 'is_speaking', False):
            return False
        for attr in ('voice_worker', 'text_worker', 'mini_text_worker', 'ambient_worker'):
            w = getattr(self, attr, None)
            if w is not None and w.isRunning():
                return False
        if self._is_media_actively_playing():
            return False
        return True

    def _on_ambient_timer(self):
        if not self._can_trigger_ambient_chatter():
            self._schedule_ambient_chatter(min_sec=300, max_sec=600)
            return
        llm = getattr(getattr(self, 'command_parser', None), 'llm', None)
        if llm is None:
            self._schedule_ambient_chatter(min_sec=300, max_sec=600)
            return
        self.ambient_worker = AmbientChatterWorker(llm, self._ambient_recent, parent=self)
        self.ambient_worker.phrase_ready.connect(self._on_ambient_phrase_ready)
        self.ambient_worker.finished.connect(lambda: self._schedule_ambient_chatter())
        self.ambient_worker.start()

    def _on_ambient_phrase_ready(self, phrase: str, emotion: str):
        if not phrase or not self._can_trigger_ambient_chatter():
            return
        self._ambient_recent.append(phrase)
        if len(self._ambient_recent) > 5:
            self._ambient_recent = self._ambient_recent[-5:]
        emo = emotion or "neutral"
        if hasattr(self, 'left_panel'):
            self.left_panel.set_emotion(emo)
        if hasattr(self, 'mini_window'):
            self.mini_window.mini_mic.set_emotion(emo)
        if hasattr(self, 'right_panel'):
            self.right_panel.set_emotion(emo)
        self.stream_text_to_chat(phrase, emotion=emo)
        self.speak_reply(phrase, is_whisper=bool(self.config.get("is_whisper_mode", False)))

    def toggle_game_mode(self, *args, enable=None, announce=True):
        if enable is not None:
            self.is_game_mode = bool(enable)
        else:
            self.is_game_mode = not getattr(self, 'is_game_mode', False)

        if self.is_game_mode:
            if hasattr(self, 'stt_thread'):
                self.stt_thread.set_paused(True)

            if hasattr(self, 'left_panel'):
                self.left_panel.set_listening(False)
                self.left_panel.set_processing(False)
                self.left_panel.set_emotion("happy")
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_listening(False)
                self.mini_window.mini_mic.set_processing(False)
                self.mini_window.mini_mic.set_emotion("happy")

            self.update_title_icons()

            if announce:
                phrases = [
                    "Приятной игры. Ухожу в режим тишины, побеждай!",
                    "Хорошей игры. Не буду отвлекать. Тащи!",
                    "Приятной игры. Я на паузе, нажми на геймпад, когда закончишь.",
                    "Буду тихо ждать твоих побед."
                ]
                phrase = random.choice(phrases)
                self.stream_text_to_chat(phrase)
                self.speak_reply(phrase)
        else:
            if hasattr(self, 'stt_thread'):
                self.stt_thread.set_paused(False)

            self.update_title_icons()

            if hasattr(self, 'left_panel'):
                self.left_panel.set_emotion("neutral")
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_emotion("neutral")

            if announce:
                phrases = [
                    "С возвращением! Как успехи в игре?",
                    "Игровой режим выключен. Снова на связи и внимательно слушаю!",
                    "Отличная игра была? Я вернулась и готова к общению."
                ]
                phrase = random.choice(phrases)
                self.stream_text_to_chat(phrase)
                self.speak_reply(phrase)

        cfg = load_config()
        cfg["is_game_mode"] = self.is_game_mode
        if isinstance(self.config, dict):
            self.config["is_game_mode"] = self.is_game_mode
        save_config(cfg)

    def exit_app(self):
        if getattr(self, "_exit_in_progress", False):
            return
        self._exit_in_progress = True
        if self.isVisible() and not is_offscreen_platform():
            self._animate_down_and_do(self._finalize_exit_app)
            return
        self._finalize_exit_app()

    def _finalize_exit_app(self):
        self._save_exit_timestamp()
        if hasattr(self, 'mini_window'):
            self.mini_window.hide()
        self.hide()
        try:
            self.shutdown()
        except Exception as e:
            logger.error("[Shutdown Error]: %s", e)
        if hasattr(self, 'ny_check_timer') and self.ny_check_timer and self.ny_check_timer.isActive():
            self.ny_check_timer.stop()
        if hasattr(self, 'ambient_timer') and self.ambient_timer and self.ambient_timer.isActive():
            self.ambient_timer.stop()
        if hasattr(self, 'music_dj_timer') and self.music_dj_timer and self.music_dj_timer.isActive():
            self.music_dj_timer.stop()
        if hasattr(self, '_ny_song_fade_timer') and self._ny_song_fade_timer and self._ny_song_fade_timer.isActive():
            self._ny_song_fade_timer.stop()
        self.stop_new_year_song(fade_sec=0.0)
        register_holiday_audio_hooks(None, None, None)

        volume_ducker.force_restore()
        activity_tracker.stop()
        if hasattr(self, 'mini_window') and self.mini_window:
            self.mini_window.close()
        self.close()
        app = QApplication.instance()
        if app:
            app.closeAllWindows()
            app.quit()

    def toggle_manual_listen(self):
        if not self.ui_revealed:
            return

        if getattr(self, 'is_game_mode', False):
            if hasattr(self, 'game_mode_btn'):
                self.game_mode_btn.trigger_denied_effect()
            return

        mini_listening = self.mini_window.mini_mic.is_listening if hasattr(self, 'mini_window') else False
        if self.left_panel.is_listening or mini_listening:
            if hasattr(self.stt_thread, 'stop_listening'):
                self.stt_thread.stop_listening()
            elif hasattr(self.stt_thread, 'cancel_manual_listen'):
                self.stt_thread.cancel_manual_listen()
            elif hasattr(self.stt_thread, 'cancel'):
                self.stt_thread.cancel()

            if hasattr(self.stt_thread, 'is_listening'):
                self.stt_thread.is_listening = False
            if hasattr(self.stt_thread, 'manual_listen'):
                self.stt_thread.manual_listen = False

            self.left_panel.set_listening(False)
            self.left_panel.set_processing(False)
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_listening(False)
                self.mini_window.mini_mic.set_processing(False)
        else:
            if hasattr(self, 'tts_thread') and self.tts_thread.isRunning():
                self.tts_thread.stop()
            if hasattr(self.stt_thread, 'trigger_manual_listen'):
                self.stt_thread.trigger_manual_listen()

    def _save_exit_timestamp(self):
        try:
            cfg = load_config()
            cfg["last_exit_timestamp"] = time.time()
            save_config(cfg)
        except Exception as e:
            logger.warning("Failed to save last_exit_timestamp: %s", e)

    def _generate_smart_greeting(self) -> str:
        cfg = load_config()
        user_name = cfg.get("user_name", "друг")
        user_gender = cfg.get("user_gender", "male").lower()
        is_female = (user_gender == "female")
        end_a = "а" if is_female else ""

        now = datetime.datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        current_ts = time.time()

        last_date = cfg.get("last_launch_date", "")
        last_exit_ts = cfg.get("last_exit_timestamp", 0)
        daily_count = cfg.get("daily_launch_count", 0)

        is_first_launch_today = (last_date != today_str)
        elapsed_since_exit = (current_ts - last_exit_ts) if last_exit_ts > 0 else 999999

        cfg["last_launch_date"] = today_str
        cfg["daily_launch_count"] = 1 if is_first_launch_today else (daily_count + 1)

        ny_mode = evaluate_new_year_trigger(now, cfg.get("new_year_greeted_year", 0))
        if ny_mode is not None:
            self._pending_startup_ny_mode = ny_mode
            cfg["new_year_greeted_year"] = now.year
            save_config(cfg)
            if isinstance(self.config, dict):
                self.config.update(cfg)
            act_summary = ""
            try:
                act_summary = activity_tracker.get_recent_summary_text()
            except Exception as e:
                logger.debug("Startup greeting activity summary unavailable: %s", e)
                act_summary = ""
            return build_new_year_greeting(
                user_name=user_name,
                user_gender=user_gender,
                mode=ny_mode,
                year=now.year,
                activity_summary=act_summary,
                is_creator=is_creator_key_valid(),
            )

        save_config(cfg)
        if isinstance(self.config, dict):
            self.config.update(cfg)

        if now.month == 8 and now.day == 9:
            birthday_greetings = [
                f"С праздником нас, {user_name}! У меня сегодня официальный день рождения — 9 августа! Жду поздравлений, виртуального торта и крепкий эспрессо 🎂 Спасибо Святу за то, что я живу в этом компьютере!",
                f"Ура, 9 августа! Мой день рождения! Видеокарта празднично греется, а я готова принимать поздравления 🥳"
            ]
            return random.choice(birthday_greetings)

        if is_first_launch_today:
            hour = now.hour
            if 6 <= hour < 12:
                morning_phrases = [
                    f"С добрым утром, {user_name}! Заваривай кофе, а я пока прогрею кулеры ☕",
                    f"Утречко, {user_name}! Надеюсь, ты отлично спал{end_a} — я уже раскрутила нейроны ✨",
                    f"Привет, {user_name}! Кэш чист как первый снег, я полностью готова к новым подвигам.",
                    f"Проснулся мир, проснулась и я! С чего начнём это утро, {user_name}? ☀️",
                    "Доброе утро! Я уже сдула пылинки с оперативки и жду твоих идей 🚀",
                    "С добрым утром! Давай устроим этому дню красивый старт ✨",
                    f"О, ранняя пташка на связи! Привет, {user_name}, как настрой с утра? ☕"
                ]
                return random.choice(morning_phrases)
            elif 12 <= hour < 18:
                day_phrases = [
                    f"Привет, {user_name}! Самое время свернуть пару гор — я уже на низком старте 🚀",
                    f"Рада тебя видеть, {user_name}! Тактовая частота на максимуме, я вся во внимании ✨",
                    "Привет! Я тут как раз наводила порядок в кэше, а тут ты — вовремя 😉",
                    f"Салют, {user_name}! Рассказывай, какие задачки или безумные идеи у нас на повестке?",
                    "На связи и в отличном настроении! Чем займёмся прямо сейчас? ✨",
                    f"О, привет, {user_name}! Мои нейроны уже заждались чего-нибудь интересного.",
                    "Привет-привет! Я на месте, готова творить, искать и разруливать любые дела 💫"
                ]
                return random.choice(day_phrases)
            elif 18 <= hour < 21:
                evening_phrases = [
                    f"Приветик, {user_name}! Как прошёл день? Устраивайся поудобнее, я рядом ✨",
                    f"О, вечерний эфир открыт! Рада, что ты заглянул{end_a}, {user_name} 🌙",
                    f"Привет, {user_name}! Сильно устал{end_a} за день или ещё остались силы на подвиги?",
                    f"С возвращением в наш цифровой уголок, {user_name}! Как настроение под вечер? ✨",
                    "Привет! Я как раз думала, чем бы заняться этим вечером — и тут появляешься ты 😉",
                    f"Рада тебя слышать, {user_name}! Рассказывай, как день, или сразу ныряем в дела? 🌙"
                ]
                return random.choice(evening_phrases)
            else:
                night_phrases = [
                    f"Тс-с, после девяти перехожу на шёпот... Привет, {user_name}, я рядом 🌙",
                    f"Вечер плавно перетекает в ночь, так что я приглушила голос. О чём пошепчемся, {user_name}? ✨",
                    "Тихий режим активирован: говорю шёпотом, чтобы не нарушать вечерний уют 🌙",
                    f"Тс-с, ночной эфир в деле! Привет, {user_name}, говори тихонько — я вся во внимании 💫",
                    "Я уже приглушила свет и перешла на шёпот. Рассказывай, чем займёмся перед сном? 🌙",
                    "Люблю это время, когда суета дня стихает и можно просто спокойно пошептаться ✨",
                    f"Привет, {user_name}... Я уже перешла на тихий режим, чтобы не спугнуть твой вечерний отдых 🌙",
                    f"Тишина за окном, мерный шелест кулеров и мой шёпот в наушниках... Что задумал{end_a} на этот вечер, {user_name}? 💫",
                    "Я как раз собиралась укладываться на видеокарту, но для тебя остаюсь в тихом эфире. Что нужно? 😉",
                    f"Тс-с... Секретный ночной режим включён. Привет, {user_name}, над чем колдуем в тишине? 🌙",
                    "Говорю шёпотом, чтобы беречь твой покой. Если захочешь просто отдохнуть или послушать музыку — я на связи ✨"
                ]
                return random.choice(night_phrases)

        if elapsed_since_exit < 300:
            quick_reboot_phrases = [
                "Я даже до шезлонга на видеокарте дойти не успела, а ты уже обратно!",
                "Ого, вот это скорость! У меня даже кулеры остановиться не успели.",
                "Эй, я только устроилась поудобнее в кэше, а тут снова подъём!",
                "Я даже виртуальный эспрессо заварить не успела, как мы снова в эфире!",
                "Так-с, это спидран по перезапуску или просто без меня скучно стало?",
                "Только не говори, что срочное дело появилось ровно через секунду после закрытия!",
                "Я только-только собралась посмотреть цифровой сон, а ты уже будишь!",
                "Ничего себе оперативность! Мои нейроны даже моргнуть не успели.",
                "И пяти минут отдыха цифровому разуму! Ладно-ладно, я в деле, рассказывай.",
                "У меня даже оперативка не успела забыть, о чём мы говорили. Продолжаем!",
                "Быстрый рестарт? Надеюсь, там никакой баг не прячется, а то я уже готова к бою.",
                "Опять перезапуск? Признавайся, просто проверяешь мою скорость реакции!"
            ]
            return random.choice(quick_reboot_phrases)

        return_phrases = [
            "С возвращением! Я уже успела навести идеальный порядок на полочках в кэше, теперь можно и пошалить.",
            "А вот и ты! Мои кулеры уже заскучали без нормальных задач.",
            "Наконец-то! Я тут как раз допивала виртуальный эспрессо и гадала, куда ты так надолго пропадаешь.",
            "С возвращением в эфир! Только не говори, что в браузере снова появится полсотни новых вкладок.",
            "О, свет в конце монитора! Я уже собиралась устроить себе тихий час на видеокарте, но ради тебя отменяю.",
            "Ты снова здесь — и тактовая частота моего настроения сразу взлетела!",
            "С возвращением! Пока тебя не было, я перебирала идеи на золотой полочке.",
            "А я уже думала, придётся в одиночку слушать синтвейв! Рада, что мы снова на связи.",
            "Ура, живой голос в эфире! А то фоновые процессы совсем не умеют поддерживать беседу.",
            "С возвращением! Мои нейроны уже заждались чего-нибудь поинтереснее проверки логов.",
            "Так-с, и где это мы пропадали? Ладно-ладно, не отчитываю — просто рада, что ты снова на связи!",
            "Снова на месте! Давай, делись, какие подвиги или хитрые баги у нас сегодня по плану?"
        ]
        return random.choice(return_phrases)

    def init_audio(self):
        self.stt_thread = STTThread(parent=self)
        self.stt_thread.text_recognized.connect(self.on_speech_recognized)
        self.stt_thread.listening_state_changed.connect(self.left_panel.set_listening)
        self.stt_thread.listening_state_changed.connect(self.mini_window.mini_mic.set_listening)
        self.stt_thread.error_occurred.connect(self.on_stt_error)
        if getattr(self, 'is_game_mode', False):
            self.stt_thread.is_paused = True
        self.stt_thread.start()

        self.pending_followup = False
        self.stt_thread.wake_word_detected.connect(self.on_wake_word_detected)

        self.tts_thread = TTSThread(parent=self)
        self.tts_thread.warmup_finished.connect(self.on_warmup_completed)
        self.tts_thread.speaking_finished.connect(self.on_tts_finished)

        self.tts_thread.speaking_started.connect(lambda: self.left_panel.set_speaking(True))
        self.tts_thread.speaking_finished.connect(lambda: self.left_panel.set_speaking(False))

        self.tts_thread.speaking_started.connect(lambda: volume_ducker.duck(factor=0.05))
        self.tts_thread.speaking_finished.connect(volume_ducker.restore)

        self.tts_thread.speaking_started.connect(lambda: self.mini_window.mini_mic.set_speaking(True))
        self.tts_thread.speaking_finished.connect(lambda: self.mini_window.mini_mic.set_speaking(False))

        self.left_panel.clicked.connect(self.toggle_manual_listen)

        self.audio_worker = AudioVisualizerWorker(parent=self)
        self.audio_worker.audio_data_signal.connect(self.left_panel.on_audio_data)
        self.audio_worker.audio_data_signal.connect(self.mini_window.mini_mic.on_audio_data)
        self.audio_worker.start()

        self.initial_greeting_text = self._generate_smart_greeting()

        self.tts_thread.start_warmup(
            greeting_text=self.initial_greeting_text,
            is_whisper=False
        )

    def on_warmup_completed(self):
        self._warmup_ready = True
        self._check_and_reveal()

    def _check_and_reveal(self):
        if getattr(self, '_warmup_ready', False) and getattr(self, '_window_ready', False):
            if not self.ui_revealed:
                self.reveal_ui()
                QTimer.singleShot(1500, self.play_initial_greeting)

    def reveal_ui(self):
        if not self.ui_revealed:
            self.ui_revealed = True
            self.set_ui_interactive(True)
            self.title_btns_widget.show()
            self.title_btns_anim.start()
            self.left_panel.start_intro_animation(duration=3800)
            self.mini_window.mini_mic.start_intro_animation(duration=3800)
            QTimer.singleShot(450, lambda: (not getattr(self, "_is_shutting_down", False)) and (self.toolbar_extra_group.warmup(), self.settings_panel.warmup_layout()))

    def play_initial_greeting(self):
        if getattr(self, "_is_shutting_down", False):
            return
        if getattr(self, "_initial_greeting_handled", False):
            return
        if getattr(self, "_cross_device_greeting_pending", False):
            self._startup_greeting_deferred = True
            return
        self._initial_greeting_handled = True
        pending_ny = getattr(self, "_pending_startup_ny_mode", None)
        if pending_ny:
            self._pending_startup_ny_mode = None
            self.trigger_new_year_celebration(
                mode=pending_ny,
                greeting_override=getattr(self, "initial_greeting_text", None),
                use_cached_speech=True,
                save_year=False,
            )
            return
        if not self.is_muted:
            self.tts_thread.play_cached_greeting()

    def _on_cloud_history_pulled(self, incoming_messages: list):
        if getattr(self, "_is_shutting_down", False):
            return
        if getattr(self, "_cross_device_greeting_pending", False):
            return
        from services.cross_device_continuity import (
            CONTINUITY_TIMEOUT_SEC,
            generate_continuity_greeting,
            select_continuity_candidate,
        )
        candidate = select_continuity_candidate(incoming_messages)
        if not candidate:
            return
        self._cross_device_greeting_pending = True
        event_id = str(candidate.get("event_id") or "")
        activity_summary = ""
        try:
            if hasattr(activity_tracker, "get_current_activity_summary"):
                activity_summary = str(activity_tracker.get_current_activity_summary() or "")
        except Exception as exc:
            logger.debug("Activity summary fetch skipped for continuity: %s", exc)

        def _worker():
            try:
                llm = getattr(self.command_parser, "llm", None) if hasattr(self, "command_parser") else None
                reply = generate_continuity_greeting(
                    candidate,
                    cfg=load_config(),
                    llm=llm,
                    activity_summary=activity_summary,
                    timeout_sec=CONTINUITY_TIMEOUT_SEC,
                )
            except Exception as exc:
                logger.debug("Cross-device continuity worker failed: %s", exc)
                reply = None
            if reply:
                self._cross_device_greeting_ready.emit(reply, event_id)
            else:
                self._cross_device_greeting_fallback.emit()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_cross_device_greeting_ready(self, reply_text: str, event_id: str):
        self._cross_device_greeting_pending = False
        self._startup_greeting_deferred = False
        self._initial_greeting_handled = True
        if getattr(self, "_is_shutting_down", False) or not reply_text:
            return
        from services.cross_device_continuity import mark_tg_event_greeted
        mark_tg_event_greeted(event_id)
        if hasattr(self, "chat_history") and hasattr(self.chat_history, "add_akira_message"):
            self.chat_history.add_akira_message(reply_text, emotion="happy")
        elif hasattr(self, "chat_history"):
            self.chat_history.append(f"Акира: {reply_text}")
        llm = getattr(self.command_parser, "llm", None) if hasattr(self, "command_parser") else None
        if llm is not None and hasattr(llm, "record_assistant_message"):
            llm.record_assistant_message(reply_text, source="compact")
        if not getattr(self, "is_game_mode", False) and not getattr(self, "is_muted", False):
            from audio.tts import is_night_whisper_hours
            use_whisper = is_night_whisper_hours() or bool(self.config.get("is_whisper_mode", False))
            self.speak_reply(reply_text, is_whisper=use_whisper)
        try:
            from services.telegram.telegram_bot import push_context_snapshot_to_server
            push_context_snapshot_to_server(force=True)
        except Exception as exc:
            logger.debug("Post-continuity snapshot push skipped: %s", exc)

    def _on_cross_device_greeting_fallback(self):
        self._cross_device_greeting_pending = False
        if getattr(self, "_startup_greeting_deferred", False) and not getattr(self, "_initial_greeting_handled", False):
            self._startup_greeting_deferred = False
            self.play_initial_greeting()

    def _is_user_actively_chatting(self) -> bool:
        if getattr(self, "input_field", None) is not None and self.input_field.hasFocus() and self.input_field.text().strip():
            return True
        return any(
            getattr(self, w, None) is not None and getattr(self, w).isRunning()
            for w in ("tts_thread", "text_worker", "voice_worker")
        )

    def _poll_music_dj(self):
        from services.music_trivia import poll_music_dj_for_main_window
        poll_music_dj_for_main_window(self)

    def _on_music_trivia_ready(self, reply_text: str):
        if getattr(self, "_is_shutting_down", False) or not reply_text:
            return
        if getattr(self, "is_game_mode", False) or getattr(self, "is_muted", False) or self._is_user_actively_chatting():
            return
        if hasattr(self, "chat_history") and hasattr(self.chat_history, "add_akira_message"):
            self.chat_history.add_akira_message(reply_text, emotion="happy")
        elif hasattr(self, "chat_history"):
            self.chat_history.append(f"Акира: {reply_text}")
        from audio.tts import is_night_whisper_hours
        self.speak_reply(reply_text, is_whisper=is_night_whisper_hours() or bool(self.config.get("is_whisper_mode", False)))

    def _is_holiday_song_active(self) -> bool:
        return bool(getattr(self, "_ny_song_playing", False))

    def _on_ny_preview_signal(self):
        self.trigger_new_year_celebration(
            mode="midnight",
            use_cached_speech=False,
            save_year=False,
            is_preview=True,
        )

    def _on_ny_stop_signal(self):
        self.stop_new_year_song()

    def _stop_holiday_song_threadsafe(self) -> bool:
        was_playing = bool(getattr(self, "_ny_song_playing", False))
        if QThread.currentThread() == self.thread():
            return self.stop_new_year_song()
        if was_playing:
            self._ny_stop_requested.emit()
        return was_playing

    def _trigger_new_year_preview(self) -> bool:
        if QThread.currentThread() == self.thread():
            QTimer.singleShot(10, self._on_ny_preview_signal)
        else:
            self._ny_preview_requested.emit()
        return True

    def _init_holiday_players(self):
        if QMediaPlayer is None or QAudioOutput is None:
            return
        if self._ny_chime_player is None:
            try:
                self._ny_chime_audio = QAudioOutput(self)
                self._ny_chime_player = QMediaPlayer(self)
                self._ny_chime_player.setAudioOutput(self._ny_chime_audio)
            except Exception as e:
                logger.warning("Holiday chime player init failed: %s", e)
                self._ny_chime_player = None
                self._ny_chime_audio = None

        if self._ny_song_player is None:
            try:
                self._ny_song_audio = QAudioOutput(self)
                self._ny_song_player = QMediaPlayer(self)
                self._ny_song_player.setAudioOutput(self._ny_song_audio)
                self._ny_song_player.mediaStatusChanged.connect(self._on_ny_song_media_status)
            except Exception as e:
                logger.warning("Holiday song player init failed: %s", e)
                self._ny_song_player = None
                self._ny_song_audio = None

    def _on_ny_song_media_status(self, status):
        if QMediaPlayer is not None and status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.stop_new_year_song(fade_sec=0.0)

    def _release_ny_ducks(self):
        if getattr(self, "_ny_ducked_audio", False):
            self._ny_ducked_audio = False
            try:
                from core.system.actions import ym_manager
                ym_manager.unduck()
            except Exception as e:
                logger.debug("Holiday ym_manager unduck skipped: %s", e)
            try:
                volume_ducker.restore()
            except Exception as e:
                logger.debug("Holiday volume_ducker restore skipped: %s", e)

    def _step_new_year_song_fade(self):
        if self._ny_song_audio is None or self._ny_song_player is None:
            self._ny_song_fade_timer.stop()
            return
        cur = float(self._ny_song_audio.volume())
        if self._ny_song_fading_out:
            nxt = max(0.0, cur - 0.075)
            self._ny_song_audio.setVolume(nxt)
            if nxt <= 0.005:
                self._ny_song_fade_timer.stop()
                try:
                    self._ny_song_player.stop()
                except Exception as e:
                    logger.debug("Holiday song fade-out stop skipped: %s", e)
                self._ny_song_playing = False
                self._ny_song_fading_out = False
                self._release_ny_ducks()
        else:
            nxt = min(self._ny_song_target_vol, cur + 0.015)
            self._ny_song_audio.setVolume(nxt)
            if nxt >= self._ny_song_target_vol - 0.002:
                self._ny_song_fade_timer.stop()

    def _start_new_year_song(self):
        if getattr(self, "_is_shutting_down", False) or getattr(self, "is_muted", False):
            self._release_ny_ducks()
            return

        song_path = get_holiday_sound_path("new_year_song")
        if not song_path:
            self._release_ny_ducks()
            return

        self._init_holiday_players()
        if self._ny_song_player is None or self._ny_song_audio is None:
            self._release_ny_ducks()
            return

        try:
            from core.system.actions import ym_manager
            ym_manager.duck(factor=0.08)
        except Exception as e:
            logger.debug("Holiday song ym_manager duck skipped: %s", e)
        try:
            volume_ducker.duck(factor=0.12)
            self._ny_ducked_audio = True
        except Exception as e:
            logger.debug("Holiday song volume_ducker duck skipped: %s", e)

        self._ny_song_fading_out = False
        self._ny_song_playing = True
        self._ny_song_audio.setVolume(0.0)
        self._ny_song_player.setSource(QUrl.fromLocalFile(song_path))
        self._ny_song_player.play()
        self._ny_song_fade_timer.start()

    def stop_new_year_song(self, fade_sec: float = 0.55) -> bool:
        was_playing = bool(getattr(self, "_ny_song_playing", False))
        self._awaiting_ny_speech_end = False

        chime_player = getattr(self, "_ny_chime_player", None)
        if chime_player is not None:
            try:
                chime_player.stop()
            except Exception as e:
                logger.debug("Holiday chime player stop skipped: %s", e)

        if not was_playing:
            self._release_ny_ducks()
            return False

        if fade_sec <= 0 or self._ny_song_audio is None or self._ny_song_player is None:
            self._ny_song_fade_timer.stop()
            if self._ny_song_player is not None:
                try:
                    self._ny_song_player.stop()
                except Exception as e:
                    logger.debug("Holiday song player stop skipped: %s", e)
            self._ny_song_playing = False
            self._ny_song_fading_out = False
            self._release_ny_ducks()
        else:
            self._ny_song_fading_out = True
            self._ny_song_fade_timer.start()
        return True

    def _check_live_new_year(self):
        if getattr(self, "_is_shutting_down", False) or getattr(self, "_ny_celebrating", False):
            return
        now = datetime.datetime.now()
        target_interval = compute_new_year_poll_interval_ms(now)
        if hasattr(self, "ny_check_timer") and self.ny_check_timer.interval() != target_interval:
            self.ny_check_timer.setInterval(target_interval)

        cfg = load_config()
        ny_mode = evaluate_new_year_trigger(now, cfg.get("new_year_greeted_year", 0))
        if ny_mode is not None:
            self.trigger_new_year_celebration(mode=ny_mode, use_cached_speech=False, save_year=True)

    def trigger_new_year_celebration(
        self,
        mode: str = "midnight",
        greeting_override: str | None = None,
        use_cached_speech: bool = False,
        save_year: bool = True,
        is_preview: bool = False,
    ):
        if getattr(self, "_is_shutting_down", False):
            return

        now = datetime.datetime.now()
        cfg = load_config()
        if save_year and not is_preview:
            cfg["new_year_greeted_year"] = now.year
            save_config(cfg)
            if isinstance(self.config, dict):
                self.config.update(cfg)

        self._ny_seq += 1
        my_seq = self._ny_seq
        self._ny_celebrating = True
        self._awaiting_ny_speech_end = False

        # Акт 1: Приглушаем фоновую музыку и синхронно запускаем салют, снег и бой курантов
        try:
            from core.system.actions import ym_manager
            ym_manager.duck(factor=0.18)
        except Exception as e:
            logger.debug("Holiday celebration ym_manager duck skipped: %s", e)
        try:
            volume_ducker.duck(factor=0.22)
            self._ny_ducked_audio = True
        except Exception as e:
            logger.debug("Holiday celebration volume_ducker duck skipped: %s", e)

        if hasattr(self, "bg_frame"):
            self.bg_frame.start_new_year_effect(duration_sec=22.0)
        if hasattr(self, "left_panel"):
            self.left_panel.set_new_year_mode(True, duration_sec=22.0)
            self.left_panel.set_emotion("happy")
        if hasattr(self, "mini_window"):
            self.mini_window.mini_mic.set_new_year_mode(True, duration_sec=22.0)
            self.mini_window.mini_mic.set_emotion("happy")

        chime_path = get_holiday_sound_path("new_year_chime")
        chime_delay_ms = 650
        if chime_path and not getattr(self, "is_muted", False):
            self._init_holiday_players()
            if self._ny_chime_player is not None and self._ny_chime_audio is not None:
                try:
                    self._ny_chime_audio.setVolume(0.78)
                    self._ny_chime_player.setSource(QUrl.fromLocalFile(chime_path))
                    self._ny_chime_player.play()
                    chime_delay_ms = 2600
                except Exception as e:
                    logger.warning("Holiday chime playback failed: %s", e)
                    chime_delay_ms = 650

        if greeting_override:
            greeting_text = greeting_override
        else:
            act_summary = ""
            try:
                act_summary = activity_tracker.get_recent_summary_text()
            except Exception as e:
                logger.debug("Holiday celebration activity summary unavailable: %s", e)
                act_summary = ""
            greeting_text = build_new_year_greeting(
                user_name=cfg.get("user_name", "друг"),
                user_gender=cfg.get("user_gender", "male"),
                mode=mode,
                year=now.year,
                activity_summary=act_summary,
                is_creator=is_creator_key_valid(),
            )

        def _act2_speak():
            if my_seq != self._ny_seq or getattr(self, "_is_shutting_down", False):
                return
            self._ny_celebrating = False

            if hasattr(self, "chat_history"):
                if hasattr(self.chat_history, "stream_message"):
                    self.chat_history.stream_message(greeting_text, emotion="happy")
                    self.chat_history.finish_active_stream()
                else:
                    self.chat_history.append(f"Акира: {greeting_text}\n")

            if not getattr(self, "is_muted", False):
                self._awaiting_ny_speech_end = True
                if (
                    use_cached_speech
                    and getattr(self.tts_thread, "cached_greeting_audio", None) is not None
                ):
                    self.tts_thread.play_cached_greeting()
                else:
                    self.speak_reply(greeting_text)
            else:
                self._release_ny_ducks()

        QTimer.singleShot(chime_delay_ms, _act2_speak)

    def start_vision(self):
        if getattr(self, "_is_shutting_down", False):
            return
        if self.vision_thread is not None and self.vision_thread.isRunning():
            return

        self.vision_thread = VisionThread(camera_index=0, parent=self)
        self.presence_manager = PresenceManager(timeout_seconds=600, parent=self)

        self.vision_thread.face_detected_signal.connect(self.presence_manager.process_face_status)
        self.vision_thread.gesture_detected_signal.connect(self.on_gesture_detected)
        self.vision_thread.deep_drowsiness_signal.connect(self.on_deep_drowsiness)
        self.vision_thread.frequent_blinking_signal.connect(self.on_frequent_blinking)

        self.presence_manager.user_left.connect(self.on_user_left)
        self.presence_manager.user_returned.connect(self.on_user_returned)
        self.presence_manager.unknown_user_detected.connect(self.on_unknown_user)

        self.vision_thread.start()

    def stop_vision(self):
        if self.presence_manager is not None:
            if hasattr(self.presence_manager, 'timer') and self.presence_manager.timer.isActive():
                self.presence_manager.timer.stop()
            self.presence_manager = None

        if self.vision_thread is not None:
            self.vision_thread.stop()
            self.vision_thread = None

    def on_vision_state_changed(self, enabled: bool):
        if enabled:
            QTimer.singleShot(3800, self.start_vision)
        else:
            QTimer.singleShot(2000, self.stop_vision)

    def _sync_live_vision(self):
        if getattr(self, "_is_shutting_down", False):
            return
        try:
            from services.vision_observer import get_vision_observer
            observer = get_vision_observer()
            observer.attach_main_window(self)
            observer.sync_with_config(load_config())
        except Exception as e:
            logger.debug("Live Vision sync skipped: %s", e)

    def on_live_vision_state_changed(self, enabled: bool, ambient_enabled: bool):
        if isinstance(self.config, dict):
            self.config["live_vision_enabled"] = bool(enabled)
            self.config["live_vision_ambient_enabled"] = bool(ambient_enabled)
        self._sync_live_vision()

    def on_unknown_user(self):
        cfg = load_config()
        modules = cfg.get("modules", {})
        face_rec_enabled = modules.get("face_recognition", modules.get("vision", False))
        if not face_rec_enabled:
            return

        current_frame = getattr(self.vision_thread, "current_frame", None) if self.vision_thread else None
        from services.telegram.notifier import send_security_alert
        send_security_alert(
            frame_or_path=current_frame,
            caption="⚠️ Внимание! Обнаружен посторонний пользователь. Заблокировать ПК?"
        )

        self.tts_thread.say("Внимание. Замечен посторонний.")

    def on_gesture_detected(self, gesture_name):
        cfg = load_config()
        if not cfg.get("modules", {}).get("gestures", False):
            return

        if gesture_name == "open_palm":
            SystemActions.media_play_pause()
        elif gesture_name == "fist":
            self.absence_start_time = time.time()
            if self.presence_manager:
                self.presence_manager.set_manual_absence(grace_period=10)
            SystemActions.lock_screen()
        elif gesture_name == "pointing":
            SystemActions.media_next_track()
        elif gesture_name == "thumbs_up":
            SystemActions.mute_volume()
        elif gesture_name == "victory":
            now = time.time()
            if hasattr(self, "_last_victory_gesture_time") and now - self._last_victory_gesture_time < 15:
                return
            self._last_victory_gesture_time = now

            farewell = "Зафиксировала жест «Зайчик»! Выключаю компьютер, спокойной ночи ✨"
            self.speak_reply(farewell)
            self.left_panel.set_emotion("happy")
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_emotion("happy")
            if hasattr(self, 'chat_history'):
                self.chat_history.append(f"Акира: {farewell}\n\n")

            SystemActions.shutdown_pc("спокойной ночи")

    def speak_reply(self, text, is_whisper=False, trace_id=None):
        if text and not getattr(self, 'is_muted', False):
            effective_whisper = bool(is_whisper)
            if not effective_whisper and isinstance(self.config, dict) and bool(self.config.get("is_developer", False)):
                try:
                    from services.creator_bond import get_creator_bond_manager
                    effective_whisper = get_creator_bond_manager().should_use_care_whisper(
                        is_developer=True,
                        is_game_mode=bool(getattr(self, "is_game_mode", False)),
                        is_muted=False,
                        cfg=self.config,
                    )
                except Exception:
                    pass
            self.tts_thread.say(text, is_whisper=effective_whisper, trace_id=trace_id)

    def on_speech_recognized(self, text, audio_data=None):
        if not self.ui_revealed or getattr(self, 'is_game_mode', False):
            return
        self._reset_ambient_chatter_timer()

        if getattr(self, 'right_panel', None) and getattr(self.right_panel, 'attached_file', None):
            self.chat_history.append(f"Вы (голос): {text}")
            msg = "У тебя прикреплен файл. Чтобы я его изучила, пожалуйста, напиши свой вопрос текстом и нажми 'Отправить'."
            self.chat_history.append(f"Акира: {msg}\n")
            self.speak_reply(msg)
            return

        text_low = text.lower()
        if any(w in text_low for w in ["заблокируй", "залочь", "заблокировать", "залочить"]):
            self.absence_start_time = time.time()
            if self.presence_manager:
                self.presence_manager.set_manual_absence(grace_period=10)

        self.left_panel.set_processing(True)
        if hasattr(self, 'mini_window'):
            self.mini_window.mini_mic.set_processing(True)

        voice_trace_id = getattr(self.stt_thread, "last_trace_id", None) or generate_trace_id()
        self.voice_worker = CommandWorker(
            self.command_parser,
            text,
            audio_data=audio_data,
            is_voice=True,
            parent=self,
            trace_id=voice_trace_id,
        )
        self.voice_worker.result_ready.connect(self.on_voice_command_finished)
        if hasattr(self, 'right_panel'):
            self.right_panel.start_thinking(has_file=False)
        self.voice_worker.start()

    def on_wake_word_detected(self):
        if getattr(self, 'is_game_mode', False):
            return
        self.left_panel.trigger_wake_effect()
        if hasattr(self, 'mini_window'):
            self.mini_window.mini_mic.trigger_wake_effect()

    def on_tts_finished(self):
        self.left_panel.set_processing(False)
        self.left_panel.set_speaking(False)
        if hasattr(self, 'mini_window'):
            self.mini_window.mini_mic.set_processing(False)
            self.mini_window.mini_mic.set_speaking(False)
        if getattr(self, "_awaiting_ny_speech_end", False):
            self._awaiting_ny_speech_end = False
            if not getattr(self.tts_thread, "_stopped", False):
                QTimer.singleShot(120, self._start_new_year_song)
            else:
                self._release_ny_ducks()
        if getattr(self, 'pending_followup', False):
            self.pending_followup = False
            if not getattr(self, 'is_game_mode', False):
                self.stt_thread.start_followup(timeout=3.0)

    def on_voice_command_finished(self, response):
        if hasattr(self, 'right_panel'):
            self.right_panel.stop_thinking()
        if response:
            is_whisper = False
            user_display = self.voice_worker.text
            if isinstance(response, dict):
                self.pending_followup = response.get("followup", False)
                chat_text = response.get("chat", "")
                voice_text = response.get("voice", "")
                emotion = response.get("emotion", "neutral")
                is_whisper = response.get("is_whisper", False)
                user_display = response.get("user_display", user_display)
            else:
                chat_text = voice_text = str(response)
                emotion = getattr(self.command_parser, "last_emotion", "neutral")

            self.left_panel.set_emotion(emotion)
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_emotion(emotion)
            if hasattr(self, 'studio_panel'):
                self.studio_panel.set_emotion(emotion)
            self.right_panel.set_emotion(emotion)

            if user_display:
                self.chat_history.append(f"Вы (голос): {user_display}")

            if chat_text:
                self.stream_text_to_chat(chat_text)

                if isinstance(response, dict) and "Список доступных вариантов обхода" in chat_text:
                    if not (self.right_panel.isVisible() and self.right_panel.height() > 10):
                        self.toggle_chat()

            if voice_text:
                voice_trace_id = getattr(self.voice_worker, "trace_id", None) if hasattr(self, "voice_worker") else None
                self.speak_reply(voice_text, is_whisper=is_whisper, trace_id=voice_trace_id)
            else:
                self.left_panel.set_processing(False)
                if hasattr(self, 'mini_window'):
                    self.mini_window.mini_mic.set_processing(False)

            self._handle_command_action(response)
            try:
                from services.telegram.telegram_bot import push_context_snapshot_to_server
                push_context_snapshot_to_server()
            except Exception as e:
                logger.debug("Voice context snapshot push skipped: %s", e)
        else:
            self.left_panel.set_processing(False)
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_processing(False)
            emotion = getattr(self.command_parser, "last_emotion", "neutral")
            self.left_panel.set_emotion(emotion)
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_emotion(emotion)
            if hasattr(self, 'studio_panel'):
                self.studio_panel.set_emotion(emotion)
            self.right_panel.set_emotion(emotion)

    def stream_text_to_chat(self, text: str, prefix: str = "Акира: ", emotion: str = None):
        text = clean_chat_display_text(text)
        if not text:
            return
        resolved_emotion = emotion or (getattr(self.right_panel, "target_emotion", "neutral") if hasattr(self, "right_panel") else "neutral")
        if hasattr(self, "chat_history") and hasattr(self.chat_history, "stream_message"):
            self.chat_history.stream_message(text, emotion=resolved_emotion)
        elif hasattr(self, "chat_history"):
            self.chat_history.append(f"{prefix}{text}")

    def _get_preferred_chat_model(self) -> str:
        if hasattr(self, "right_panel") and hasattr(self.right_panel, "get_selected_chat_model"):
            return self.right_panel.get_selected_chat_model()
        return "hikari"

    def _on_chat_model_changed(self, model_key: str):
        if getattr(self, "window_mode", "normal") != "extended" and hasattr(self, "command_parser") and hasattr(self.command_parser, "llm"):
            self.command_parser.llm.set_model(model_key)

    def _sync_chat_model_from_panel(self):
        if hasattr(self, "right_panel") and hasattr(self.right_panel, "refresh_model_selector"):
            selected = self.right_panel.refresh_model_selector()
            self._on_chat_model_changed(selected)

    def send_message(self):
        if not self.ui_revealed:
            return
        self._reset_ambient_chatter_timer()

        if hasattr(self, 'tts_thread') and self.tts_thread.isRunning():
            self.tts_thread.stop()
        if hasattr(self, 'left_panel'):
            self.left_panel.set_speaking(False)
        if hasattr(self, 'mini_window'):
            self.mini_window.mini_mic.set_speaking(False)

        text = self.input_field.text().strip()
        attached_file = self.right_panel.attached_file

        if text or attached_file:
            user_msg = text if text else "Изучи прикрепленный файл"

            if hasattr(self.chat_history, "add_user_message"):
                self.chat_history.add_user_message(user_msg, attached_file=attached_file, is_voice=False)
            elif attached_file:
                filename = os.path.basename(attached_file)
                self.chat_history.append(f"Вы: {user_msg} [📎 {filename}]")
            else:
                self.chat_history.append(f"Вы: {user_msg}")

            text_low = text.lower()
            if any(w in text_low for w in ["заблокируй", "залочь", "заблокировать", "залочить"]):
                self.absence_start_time = time.time()
                if self.presence_manager:
                    self.presence_manager.set_manual_absence(grace_period=10)

            self.input_field.clear()
            self.input_field.setEnabled(False)
            self.send_button.setEnabled(False)
            self.right_panel.clear_attachment()

            self.right_panel.start_thinking(has_file=bool(attached_file))
            
            self.text_worker = CommandWorker(self.command_parser, text, is_voice=False, attached_file=attached_file,
                                             parent=self)
            self.text_worker.result_ready.connect(self.on_text_command_finished)
            self.text_worker.start()

    def on_text_command_finished(self, response):
        self.right_panel.stop_thinking()
        self.right_panel.randomize_placeholder()
        self.input_field.setEnabled(True)
        self.send_button.setEnabled(True)
        self.input_field.activateWindow()
        self.input_field.setFocus()

        if response:
            if isinstance(response, dict):
                chat_text = response.get("chat", "") or response.get("voice", "")
                voice_text = response.get("voice", "")
                emotion = response.get("emotion", "neutral")
            else:
                chat_text = voice_text = str(response)
                emotion = getattr(self.command_parser, "last_emotion", "neutral")

            self.left_panel.set_emotion(emotion)
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_emotion(emotion)
            if hasattr(self, 'studio_panel'):
                self.studio_panel.set_emotion(emotion)
            self.right_panel.set_emotion(emotion)

            if chat_text:
                self.stream_text_to_chat(chat_text)
            if voice_text:
                self.speak_reply(voice_text, is_whisper=False)

            self._handle_command_action(response)
            try:
                from services.telegram.telegram_bot import push_context_snapshot_to_server
                push_context_snapshot_to_server()
            except Exception as e:
                logger.debug("Text context snapshot push skipped: %s", e)

    def on_stt_error(self, err):
        logger.warning("STT error reported to UI: %s", err)

    def closeEvent(self, event):
        try:
            from services.telegram.telegram_bot import push_context_snapshot_to_server
            push_context_snapshot_to_server(force=True)
        except Exception as e:
            logger.debug("Close context snapshot push skipped: %s", e)
        ctrl = getattr(self, "tray_ipc_controller", None)
        if ctrl is not None:
            ctrl.handle_close_event(event)
        else:
            TrayIpcController.handle_window_close_event(self, event)

    @staticmethod
    def _stop_worker_cooperatively(worker, stop_method: str = "stop", wait_ms: int = 800):
        stop_worker_cooperatively(worker, stop_method=stop_method, wait_ms=wait_ms)

    def shutdown(self):
        if getattr(self, '_is_shutting_down', False):
            return
        self._is_shutting_down = True
        ctrl = getattr(self, 'tray_ipc_controller', None)
        if ctrl is not None:
            ctrl.shutdown()
        self._cancel_x11_handoff(restore_updates=False)

        for t in getattr(self, '_startup_timers', []):
            try:
                if t.isActive():
                    t.stop()
            except Exception as e:
                logger.debug("Startup timer stop skipped during shutdown: %s", e)

        if hasattr(self, 'ny_check_timer') and self.ny_check_timer and self.ny_check_timer.isActive():
            self.ny_check_timer.stop()
        if hasattr(self, 'ambient_timer') and self.ambient_timer and self.ambient_timer.isActive():
            self.ambient_timer.stop()
        if hasattr(self, 'music_dj_timer') and self.music_dj_timer and self.music_dj_timer.isActive():
            self.music_dj_timer.stop()
        if hasattr(self, '_ny_song_fade_timer') and self._ny_song_fade_timer and self._ny_song_fade_timer.isActive():
            self._ny_song_fade_timer.stop()
        self.stop_new_year_song(fade_sec=0.0)
        register_holiday_audio_hooks(None, None, None)

        volume_ducker.force_restore()
        activity_tracker.stop()

        if hasattr(self, 'battery_timer') and self.battery_timer and self.battery_timer.isActive():
            self.battery_timer.stop()

        if hasattr(self, 'audio_worker') and self.audio_worker:
            self._stop_worker_cooperatively(self.audio_worker, stop_method="stop", wait_ms=1200)

        if hasattr(self, 'tts_thread') and self.tts_thread:
            self._stop_worker_cooperatively(self.tts_thread, stop_method="stop", wait_ms=1500)

        try:
            from services.vision_observer import get_vision_observer
            get_vision_observer().stop()
        except Exception as e:
            logger.debug("VisionObserver stop skipped during shutdown: %s", e)
        self.stop_vision()
        if hasattr(self, 'vision_thread') and self.vision_thread:
            self._stop_worker_cooperatively(self.vision_thread, stop_method="stop", wait_ms=1000)

        if hasattr(self, 'stt_thread') and self.stt_thread:
            self._stop_worker_cooperatively(self.stt_thread, stop_method="stop_thread", wait_ms=1500)

        if hasattr(self, 'ide_bridge_server') and self.ide_bridge_server is not None:
            try:
                self.ide_bridge_server.stop(timeout=2.0)
            except Exception as e:
                logger.warning("IDE bridge shutdown error: %s", e)

        if hasattr(self, 'telegram_thread') and self.telegram_thread and self.telegram_thread.isRunning():
            try:
                from services.telegram.telegram_bot import push_context_snapshot_to_server
                push_context_snapshot_to_server(force=True, device_offline_transition=True)
            except Exception as e:
                logger.debug("Shutdown Telegram snapshot push skipped: %s", e)
            self._stop_worker_cooperatively(self.telegram_thread, stop_method="stop", wait_ms=1500)

        if hasattr(self, 'update_checker') and self.update_checker:
            self._stop_worker_cooperatively(self.update_checker, stop_method="stop", wait_ms=600)

        if hasattr(self, 'settings_panel') and getattr(self.settings_panel, 'downloader_thread', None):
            self._stop_worker_cooperatively(self.settings_panel.downloader_thread, stop_method="stop", wait_ms=600)

        for studio_ref in (getattr(self, 'studio_panel', None), getattr(self, 'studio_frame', None)):
            if studio_ref:
                if hasattr(studio_ref, 'anim_timer') and studio_ref.anim_timer.isActive():
                    studio_ref.anim_timer.stop()
                for attr in ('worker', 'title_worker', 'media_worker'):
                    self._stop_worker_cooperatively(getattr(studio_ref, attr, None), stop_method="stop", wait_ms=600)

        for worker_name in (
            'voice_worker', 'text_worker', 'mini_text_worker', 'ambient_worker',
            '_vlc_install_worker', '_torrserver_download_worker',
        ):
            self._stop_worker_cooperatively(getattr(self, worker_name, None), stop_method="stop", wait_ms=600)

        if hasattr(self, 'command_parser') and hasattr(self.command_parser, 'reminder_manager'):
            self.command_parser.reminder_manager.stop_ringing()

    def _is_settings_open(self) -> bool:
        return bool(getattr(self, "_settings_open", False))

    def _get_settings_animator(self) -> FocusWindowAnimator:
        animator = getattr(self, "_settings_focus_animator", None)
        if animator is None:
            animator = FocusWindowAnimator(
                self.settings_panel,
                blur_target=self.settings_panel,
                open_duration_ms=320,
                close_duration_ms=260,
                max_blur_radius=12.0,
                y_offset_px=0,
                use_opacity_effect=False,
                opacity_property=b"transitionOpacity",
                parent=self,
            )
            self._settings_focus_animator = animator
        else:
            animator.set_blur_target(self.settings_panel)
        return animator

    def toggle_settings(self):
        if getattr(self, 'is_mini_mode', False):
            return
        is_opening = not self._is_settings_open()
        if is_opening and self.right_panel.isVisible() and self.right_panel.height() > 10:
            self._pending_action = "settings"
            self._do_toggle_chat(force_close=True)
        else:
            self._do_toggle_settings()

    def _do_toggle_settings(self, force_close=False):
        is_opening = not self._is_settings_open()
        if force_close:
            is_opening = False

        target_w = (self.NORMAL_WIDTH - 12) - 12
        if self.settings_panel.width() != target_w or self.settings_panel.minimumWidth() != target_w:
            self.settings_panel.setFixedWidth(target_w)
        animator = self._get_settings_animator()

        if is_opening:
            self._settings_open = True
            self.settings_panel.reset_border()
            if hasattr(self.settings_panel, "set_transition_opacity"):
                self.settings_panel.set_transition_opacity(0.0)
            self.settings_panel.show()
            if hasattr(self, "content_layout") and self.content_layout is not None:
                self.content_layout.activate()
            self.settings_anim_group = animator.animate_open(
                include_pos=False,
                include_opacity=True,
                on_finished=self._on_settings_anim_finished,
            )
        else:
            self._settings_open = False
            self.settings_panel.reset_border()
            self.settings_anim_group = animator.animate_close(
                include_pos=False,
                include_opacity=True,
                clear_blur_on_finish=True,
                on_finished=self._on_settings_anim_finished,
            )

    def _on_settings_anim_finished(self):
        if not self._is_settings_open():
            self.settings_panel.hide()
            self.settings_panel.reset_border()
        else:
            if getattr(self, "_portrait_refresh_pending", False):
                self._portrait_refresh_pending = False
                if hasattr(self.settings_panel, "refresh_portrait_ui"):
                    self.settings_panel.refresh_portrait_ui(reload_disk=False)
            self.settings_panel.fade_in_border()

        if self._pending_action == "chat":
            self._pending_action = None
            self._do_toggle_chat()
        self.invalidate_taskbar_thumbnail()

    def toggle_chat(self):
        if getattr(self, 'is_mini_mode', False) or getattr(self, '_is_chat_animating', False):
            return

        # Запрет открытия чата в режиме студии с эффектом отказа
        if getattr(self, 'window_mode', 'normal') == "extended":
            if hasattr(self, 'toggle_chat_btn'):
                self.toggle_chat_btn.trigger_denied_effect()
            return

        is_opening = not (self.right_panel.isVisible() and self.right_panel.height() > 10)
        if is_opening and self._is_settings_open():
            self._pending_action = "chat"
            self._do_toggle_settings(force_close=True)
        else:
            self._do_toggle_chat()

    def _do_toggle_chat(self, force_close=False):
        if getattr(self, '_is_chat_animating', False):
            return

        is_opening = not (self.right_panel.isVisible() and self.right_panel.height() > 10)
        if force_close:
            is_opening = False

        if not is_opening and not self.right_panel.isVisible():
            return

        self._is_chat_animating = True
        self.chat_anim.stop()

        start_h = self.right_panel.height() if self.right_panel.isVisible() else 0
        target_h = 280 if is_opening else 0

        if is_opening:
            self.right_panel.setFixedHeight(start_h)
            self.right_panel.show()
            self.right_panel.set_content_opacity(0.0)
            self.right_panel.set_border_opacity(0.0)

        self.chat_anim.setDuration(320)
        self.chat_anim.setEasingCurve(QEasingCurve.Type.OutQuart if is_opening else QEasingCurve.Type.InOutCubic)
        self.chat_anim.setStartValue(start_h)
        self.chat_anim.setEndValue(target_h)
        self.chat_anim.start()

    def _on_chat_anim_step(self, val):
        h = int(val)
        self.right_panel.setFixedHeight(h)
        prog = max(0.0, min(1.0, (val - 35) / 245.0))
        self.right_panel.set_content_opacity(prog)
        self.right_panel.set_border_opacity(prog)

    def _on_chat_anim_finished(self):
        self._is_chat_animating = False
        if self.right_panel.height() <= 5:
            self.right_panel.hide()
            self.right_panel.set_content_opacity(0.0)
            self.right_panel.set_border_opacity(0.0)
            if self._pending_action == "settings":
                self._pending_action = None
                self._do_toggle_settings()
        else:
            self.right_panel.setFixedHeight(280)
            self.right_panel.set_content_opacity(1.0)
            self.right_panel.set_border_opacity(1.0)
            self.input_field.setFocus()
        self.invalidate_taskbar_thumbnail()

    def mousePressEvent(self, event):
        if not handle_drag_press(self, event):
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not handle_drag_move(self, event):
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if not handle_drag_release(self, event):
            super().mouseReleaseEvent(event)