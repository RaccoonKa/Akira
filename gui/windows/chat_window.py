import os
import sys
import math
import time
import random
import atexit
import warnings
import re
import datetime
import ctypes
import struct
import threading
import numpy as np
import psutil
from core.logger import generate_trace_id, get_logger, trace_context
from services.telegram.telegram_bot import TelegramBotThread

logger = get_logger("chat_window")
from services.ide_bridge_server import DEFAULT_IDE_BRIDGE_PORT, IdeBridgeServer
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QFrame, QGridLayout,
    QGraphicsOpacityEffect, QApplication
)
from PyQt6.QtCore import (
    Qt, QPoint, QRect, QRectF, QTimer, QPropertyAnimation, QVariantAnimation,
    QEasingCurve, QParallelAnimationGroup, QThread, pyqtSignal, QEvent,
    QSize, QPointF, QByteArray, QAbstractNativeEventFilter, QCoreApplication, QUrl
)
try:
    from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
except Exception as e:
    logger.debug("QtMultimedia unavailable for holiday players: %s", e)
    QMediaPlayer = QAudioOutput = None
from PyQt6.QtGui import (
    QPainter, QPen, QColor, QLinearGradient, QRadialGradient, QGradient,
    QBrush, QPainterPath, QFont, QFontDatabase, QGuiApplication,
    QIcon, QPixmap
)
from PyQt6.QtSvg import QSvgRenderer
from gui.styles import get_main_style
from gui.windows.settings_window import SettingsFrame
from gui.windows.studio_frame import (
    StudioFrame,
    SmoothScrollArea,
    StudioUserMessage,
    StudioAkiraStream,
    get_studio_emotion_color,
)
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
if sys.platform == "win32":
    try:
        from comtypes import CoInitialize, CoUninitialize
    except ImportError:
        CoInitialize = CoUninitialize = None
else:
    CoInitialize = CoUninitialize = None
from core.system.volume_ducker import volume_ducker
from core.system.activity_tracker import activity_tracker

from core.utils.platform_utils import is_wayland
from gui.ui_helpers import (
    get_ui_fallback_font,
    handle_drag_press,
    handle_drag_move,
    handle_drag_release,
    open_file_dialog,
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

SVG_CLOSE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>
</svg>"""

SVG_MINIMIZE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<line x1="5" y1="12" x2="19" y2="12"/>
</svg>"""

SVG_POWER = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/>
</svg>"""

SVG_SETTINGS = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/>
</svg>"""

SVG_MINI = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/>
</svg>"""

SVG_RESTORE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/>
</svg>"""

SVG_CHAT = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>
</svg>"""

SVG_UPDATE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>
</svg>"""

SVG_VOLUME = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>
</svg>"""

SVG_MUTE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/>
</svg>"""

SVG_LOUD = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<path d="m3 11 18-5v12L3 14v-3z"/><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6"/>
</svg>"""

SVG_PAPERCLIP = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/>
</svg>"""

SVG_STUDIO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<rect x="3" y="3" width="18" height="18" rx="2"/><line x1="15" y1="3" x2="15" y2="21"/>
</svg>"""

SVG_STUDIO_COLLAPSE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<rect x="3" y="3" width="18" height="18" rx="2"/><polyline points="10 9 7 12 10 15"/><polyline points="14 9 17 12 14 15"/>
</svg>"""

SVG_SEND = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>
</svg>"""

SVG_GAMEPAD = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<line x1="6" y1="12" x2="10" y2="12"/><line x1="8" y1="10" x2="8" y2="14"/>
<line x1="15" y1="13" x2="15.01" y2="13"/><line x1="18" y1="11" x2="18.01" y2="11"/>
<rect x="2" y="6" width="20" height="12" rx="3"/>
</svg>"""

SVG_CHATTER_ON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<path d="M12 3l1.6 4.2L18 8.8l-4.4 1.6L12 14.6l-1.6-4.2L6 8.8l4.4-1.6L12 3z"/>
<path d="M5 17l.9 2.1L8 20l-2.1.9L5 23l-.9-2.1L2 20l2.1-.9L5 17z"/>
<path d="M19 14l.9 2.1L22 17l-2.1.9L19 20l-.9-2.1L16 17l2.1-.9L19 14z"/>
</svg>"""

SVG_CHATTER_OFF = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
<path d="M12 3l1.4 3.6 3.6 1.4-2.5.9"/>
<path d="M10.2 11.2L6 9.8l3.2-1.2"/>
<line x1="3" y1="3" x2="21" y2="21"/>
</svg>"""

def render_svg_icon(svg_xml: str, color: str, size: int = 15) -> QIcon:
    xml = svg_xml.replace("{color}", color)
    renderer = QSvgRenderer(QByteArray(xml.encode("utf-8")))
    scale = 2
    pixmap = QPixmap(size * scale, size * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    return QIcon(pixmap)


class EmotionHoverButton(QPushButton):
    """Кнопка плашки с динамической сменой цветов эмоций и эффектом блокировки."""
    def __init__(self, svg_xml: str = "", main_window=None, parent=None):
        super().__init__(parent)
        self.main_window = main_window
        self.svg_xml = svg_xml
        self.icon_size = 15
        self._is_denied_animating = False
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("TitleBtn")
        self.update_icon()

    def set_svg(self, svg_xml: str):
        self.svg_xml = svg_xml
        self.update_icon()

    def get_default_color(self) -> str:
        theme = getattr(self.main_window, 'current_theme', 'dark')
        return "#111318" if theme == "light" else "#ded7c4"

    def get_locked_color(self) -> str:
        theme = getattr(self.main_window, 'current_theme', 'dark')
        return "#88909e" if theme == "light" else "#6e6958"

    def get_random_emotion_color(self) -> str:
        theme = getattr(self.main_window, 'current_theme', 'dark')
        if theme == "light":
            h, s, v = random.choice([
                (34.0, 245.0, 145.0),   # happy (глубокий янтарный)
                (212.0, 235.0, 140.0),  # sad (лазурный)
                (350.0, 240.0, 145.0),  # angry (рубиновый)
                (276.0, 230.0, 140.0),  # surprise (аметистовый)
                (214.0, 245.0, 140.0),  # weather_rain (сапфировый)
                (26.0, 255.0, 150.0),   # weather_hot (терракотово-оранжевый)
                (190.0, 225.0, 130.0),  # weather_snow (глубокий бирюзовый)
                (282.0, 235.0, 140.0),  # weather_thunder (фиолетовый)
            ])
        else:
            h, s, v = random.choice([
                (45.0, 230.0, 255.0),   # happy (золотой)
                (198.0, 220.0, 255.0),  # sad (голубой)
                (352.0, 235.0, 255.0),  # angry (алый)
                (280.0, 220.0, 255.0),  # surprise (маджента)
                (212.0, 235.0, 255.0),  # weather_rain (аквамарин)
                (45.0, 245.0, 255.0),   # weather_hot (тёплый жёлтый)
                (185.0, 160.0, 255.0),  # weather_snow (ледяной)
                (280.0, 235.0, 255.0),  # weather_thunder (электрик)
            ])
        return QColor.fromHsv(int(h), int(s), int(v)).name()

    def update_icon(self, color: str = None):
        if not self.svg_xml:
            return
        if color is None:
            if self is getattr(self.main_window, 'toggle_chat_btn', None) and getattr(self.main_window, 'window_mode', 'normal') == 'extended':
                color = self.get_locked_color()
            elif self is getattr(self.main_window, 'game_mode_btn', None) and getattr(self.main_window, 'is_game_mode', False):
                theme = getattr(self.main_window, 'current_theme', 'dark')
                color = "#c084fc" if theme == "dark" else "#7e22ce"
            else:
                color = self.get_default_color()

        if self is getattr(self.main_window, 'game_mode_btn', None) and getattr(self.main_window, 'is_game_mode', False):
            theme = getattr(self.main_window, 'current_theme', 'dark')
            if theme == "dark":
                self.setStyleSheet("background-color: rgba(192, 132, 252, 0.25); border: 1px solid rgba(192, 132, 252, 0.45); border-radius: 5px;")
            else:
                self.setStyleSheet("background-color: rgba(126, 34, 206, 0.15); border: 1px solid rgba(126, 34, 206, 0.35); border-radius: 5px;")
        elif self is getattr(self.main_window, 'game_mode_btn', None):
            self.setStyleSheet("")

        self.setIcon(render_svg_icon(self.svg_xml, color, self.icon_size))
        self.setIconSize(QSize(self.icon_size, self.icon_size))

    def trigger_denied_effect(self):
        """Эффект запрета: физическое покачивание (shake) и двойное алое мерцание."""
        if self._is_denied_animating:
            return
        self._is_denied_animating = True

        theme = getattr(self.main_window, 'current_theme', 'dark')
        red_col = "#ff3b30" if theme == "dark" else "#d32f2f"
        locked_col = self.get_locked_color()
        orig_pos = self.pos()

        steps = [
            (0,   -3, red_col,    "background-color: rgba(255, 59, 48, 0.28); border-radius: 6px;"),
            (70,   3, red_col,    "background-color: rgba(255, 59, 48, 0.28); border-radius: 6px;"),
            (140, -2, locked_col, "background: transparent; border: none;"),
            (210,  2, red_col,    "background-color: rgba(255, 59, 48, 0.32); border-radius: 6px;"),
            (290,  0, locked_col, "background: transparent; border: none;")
        ]

        for delay, dx, icon_col, bg_style in steps:
            def _apply(d_x=dx, i_c=icon_col, b_s=bg_style):
                self.move(orig_pos.x() + d_x, orig_pos.y())
                self.update_icon(i_c)
                self.setStyleSheet(b_s)
            QTimer.singleShot(delay, _apply)

        def _finish():
            self.move(orig_pos)
            self.setStyleSheet("")
            self.update_icon(locked_col)
            self._is_denied_animating = False

        QTimer.singleShot(360, _finish)

    def enterEvent(self, event):
        if self is getattr(self.main_window, 'toggle_chat_btn', None) and getattr(self.main_window, 'window_mode', 'normal') == 'extended':
            self.setCursor(Qt.CursorShape.ForbiddenCursor)
            theme = getattr(self.main_window, 'current_theme', 'dark')
            col = "#e05555" if theme == "dark" else "#c62828"
            self.update_icon(col)
            super().enterEvent(event)
            return

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if self is getattr(self.main_window, 'game_mode_btn', None) and getattr(self.main_window, 'is_game_mode', False):
            theme = getattr(self.main_window, 'current_theme', 'dark')
            color = "#e9d5ff" if theme == "dark" else "#6b21a8"
            self.update_icon(color)
            if theme == "dark":
                self.setStyleSheet("background-color: rgba(192, 132, 252, 0.38); border: 1px solid rgba(192, 132, 252, 0.7); border-radius: 5px;")
            else:
                self.setStyleSheet("background-color: rgba(126, 34, 206, 0.25); border: 1px solid rgba(126, 34, 206, 0.55); border-radius: 5px;")
            super().enterEvent(event)
            return

        color = self.get_random_emotion_color()
        self.update_icon(color)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self is getattr(self.main_window, 'toggle_chat_btn', None) and getattr(self.main_window, 'window_mode', 'normal') == 'extended':
            self.update_icon(self.get_locked_color())
            super().leaveEvent(event)
            return
        if self is getattr(self.main_window, 'game_mode_btn', None) and getattr(self.main_window, 'is_game_mode', False):
            self.update_icon()
            super().leaveEvent(event)
            return

        self.update_icon()
        super().leaveEvent(event)
        

class AudioVisualizerWorker(QThread):
    audio_data_signal = pyqtSignal(float, float, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = True
        self._stop_event = threading.Event()
        self.peak_level = 0.02

    def _should_stop(self) -> bool:
        return (not self.running) or self._stop_event.is_set() or self.isInterruptionRequested()

    def run(self):
        if CoInitialize:
            try:
                CoInitialize()
            except Exception as e:
                logger.debug("AudioVisualizer CoInitialize skipped: %s", e)

        try:
            import soundcard as sc
            if hasattr(sc, "SoundcardRuntimeWarning"):
                warnings.filterwarnings("ignore", category=sc.SoundcardRuntimeWarning)
        except Exception as e:
            logger.warning("[Audio Visualizer Warning]: soundcard недоступен: %s", e)
            return

        last_err_ts = 0.0
        while not self._should_stop():
            try:
                default_speaker = sc.default_speaker()
                if not default_speaker:
                    self._stop_event.wait(0.5)
                    continue

                mic = None
                try:
                    mic = sc.get_microphone(default_speaker.id, include_loopback=True)
                except Exception as e:
                    logger.debug("Soundcard get_microphone loopback fallback: %s", e)
                    mic = None

                if not mic:
                    loopbacks = [m for m in sc.all_microphones(include_loopback=True) if m.isloopback]
                    if loopbacks:
                        matching = [m for m in loopbacks if default_speaker.name in m.name or default_speaker.id == m.id]
                        mic = matching[0] if matching else loopbacks[0]

                if not mic:
                    self._stop_event.wait(0.5)
                    continue

                rate_candidates = [48000, 44100] if sys.platform != "win32" else [None, 44100]
                last_open_err = None
                opened = False
                for sr in rate_candidates:
                    try:
                        with mic.recorder(samplerate=sr, blocksize=2048) as recorder:
                            opened = True
                            while not self._should_stop():
                                data = recorder.record(numframes=2048)
                                if self._should_stop():
                                    break

                                samples = data[:, 0] if data.ndim > 1 else data
                                rms = float(np.sqrt(np.mean(samples ** 2)))

                                if rms < 0.002:
                                    self.audio_data_signal.emit(0.0, 45.0, False)
                                    continue

                                fft_vals = np.abs(np.fft.rfft(samples))
                                bass = float(np.sum(fft_vals[1:15]))

                                raw = rms * 2.2 + bass * 0.0045
                                self.peak_level = max(raw, self.peak_level * 0.985, 0.02)

                                normalized = min(1.0, (raw / self.peak_level) ** 1.35)
                                self.audio_data_signal.emit(normalized, 45.0, True)
                        break
                    except Exception as open_err:
                        logger.debug("AudioVisualizer loopback open failed (sr=%s): %s", sr, open_err)
                        last_open_err = open_err
                        if self._should_stop():
                            break
                if not opened and last_open_err is not None and not self._should_stop():
                    raise last_open_err

            except Exception as e:
                now_ts = time.time()
                if now_ts - last_err_ts >= 30.0:
                    logger.warning("[Audio Visualizer Error]: %s", e)
                    last_err_ts = now_ts
                self._stop_event.wait(0.8)

        if CoUninitialize:
            try:
                CoUninitialize()
            except Exception as e:
                logger.debug("AudioVisualizer CoUninitialize skipped: %s", e)

    def stop(self):
        self.running = False
        self._stop_event.set()
        self.requestInterruption()
        if self.isRunning():
            self.wait(1500)


class CommandWorker(QThread):
    result_ready = pyqtSignal(object)

    def __init__(self, parser, text, audio_data=None, is_voice=False, attached_file=None, parent=None, trace_id=None):
        super().__init__(parent)
        self.parser = parser
        self.text = text
        self.audio_data = audio_data
        self.is_voice = is_voice
        self.attached_file = attached_file
        self.trace_id = str(trace_id or "").strip() or generate_trace_id()
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()
        self.requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._stop_event.is_set() or self.isInterruptionRequested()

    def run(self):
        if self._is_cancelled():
            return
        with trace_context(self.trace_id):
            response = self.parser.process_command(
                self.text,
                audio_data=self.audio_data,
                is_voice=self.is_voice,
                attached_file=self.attached_file
            )
        if not self._is_cancelled():
            self.result_ready.emit(response)


class AmbientChatterWorker(QThread):
    phrase_ready = pyqtSignal(str, str)

    def __init__(self, llm, recent_phrases=None, parent=None):
        super().__init__(parent)
        self.llm = llm
        self.recent_phrases = list(recent_phrases or [])
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()
        self.requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._stop_event.is_set() or self.isInterruptionRequested()

    def run(self):
        try:
            if self._is_cancelled():
                return
            from services.ambient_chatter import AmbientChatterGenerator
            from core.system.activity_tracker import activity_tracker

            summary = ""
            try:
                summary = activity_tracker.get_recent_summary_text()
            except Exception as e:
                logger.debug("AmbientChatter activity summary unavailable: %s", e)
                summary = ""

            res = AmbientChatterGenerator.generate_phrase(
                self.llm,
                activity_summary=summary,
                recent_phrases=self.recent_phrases,
            )
            if res and res[0] and not self._is_cancelled():
                self.phrase_ready.emit(res[0], res[1])
        except Exception as e:
            logger.warning("[AmbientChatter Warning]: %s", e)


class TorrServerDownloadWorker(QThread):
    """Фоновая загрузка движка TorrServer на Linux и последующий запуск фильма/сериала в VLC."""
    playback_ready = pyqtSignal(str, str)
    download_failed = pyqtSignal(str)

    def __init__(self, movie_payload: dict, parent=None):
        super().__init__(parent)
        self.movie_payload = movie_payload or {}
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()
        self.requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._stop_event.is_set() or self.isInterruptionRequested()

    def run(self):
        if self._is_cancelled():
            return
        from services.torrent.torrserver_manager import torr_manager

        title = self.movie_payload.get("title", "Видео")
        magnet = self.movie_payload.get("magnet", "")
        is_series = bool(self.movie_payload.get("is_series", False))

        ok, info = torr_manager.download_linux_binary()
        if self._is_cancelled():
            return
        if not ok:
            self.download_failed.emit(f"Не удалось скачать TorrServer: {info}")
            return

        if not torr_manager.start_server():
            if not self._is_cancelled():
                self.download_failed.emit("TorrServer скачался, но не удалось запустить локальный сервер.")
            return

        stream_url = torr_manager.get_stream_url(magnet, is_series=is_series)
        if self._is_cancelled():
            return
        if not stream_url:
            self.download_failed.emit(f"В раздаче «{title}» не нашлось видеофайлов.")
            return

        self.playback_ready.emit(stream_url, title)


class VlcInstallWorker(QThread):
    """Фоновая установка VLC на Linux с последующим переходом к TorrServer или запуску фильма."""
    playback_ready = pyqtSignal(str, str)
    need_torrserver = pyqtSignal(object)
    install_failed = pyqtSignal(str)

    def __init__(self, movie_payload: dict, parent=None):
        super().__init__(parent)
        self.movie_payload = movie_payload or {}
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()
        self.requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._stop_event.is_set() or self.isInterruptionRequested()

    def run(self):
        if self._is_cancelled():
            return
        from core.system.actions import ym_manager
        from services.torrent.torrserver_manager import torr_manager
        from services.torrent.vlc_player import vlc_player

        if not vlc_player.is_available():
            if not vlc_player.install_silent():
                if not self._is_cancelled():
                    self.install_failed.emit("Не удалось установить VLC плеер автоматически. Открываю сайт.")
                return
        if self._is_cancelled():
            return

        try:
            ym_manager.reinit_vlc()
        except Exception as e:
            logger.warning("VlcInstallWorker ym_manager.reinit_vlc failed: %s", e)

        title = self.movie_payload.get("title", "Видео")
        magnet = self.movie_payload.get("magnet", "")
        is_series = bool(self.movie_payload.get("is_series", False))

        if not torr_manager.is_binary_installed():
            if not self._is_cancelled():
                self.need_torrserver.emit(dict(self.movie_payload))
            return

        if not torr_manager.start_server():
            if not self._is_cancelled():
                self.install_failed.emit("VLC установлен, но не удалось запустить локальный сервер TorrServer.")
            return

        stream_url = torr_manager.get_stream_url(magnet, is_series=is_series)
        if self._is_cancelled():
            return
        if not stream_url:
            self.install_failed.emit(f"В раздаче «{title}» не нашлось видеофайлов.")
            return

        self.playback_ready.emit(stream_url, title)


class AkiraMicWidget(QFrame):
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent; border: none;")
        self.setMouseTracking(True)
        self.is_processing = False
        self.music_blend = 0.0
        self.current_theme = "dark"

        self.target_fps = 144
        self.speed_mult = 60.0 / 144.0

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.animate)
        self.timer.start(7)

        self.pulse = 0.0
        self.boost = 0.0
        self.is_listening = False
        self.is_speaking = False

        self.beat_impulse = 0.0
        self.target_impulse = 0.0
        self.music_hue = 45.0
        self.listening_hue = 0.0
        self.music_flow_hue = 0.0
        self.sound_presence = 0.0
        self._ny_mode_until = 0.0

        self.dark_palette = {
            "happy": (45.0, 230.0, 255.0),
            "sad": (198.0, 220.0, 255.0),
            "angry": (352.0, 235.0, 255.0),
            "surprise": (280.0, 220.0, 255.0),
            "neutral": (42.0, 45.0, 250.0),
            "other": (280.0, 220.0, 255.0),
            "weather_rain": (212.0, 235.0, 255.0),
            "weather_hot": (45.0, 245.0, 255.0),
            "weather_snow": (185.0, 160.0, 255.0),
            "weather_thunder": (280.0, 235.0, 255.0),
            "weather_cloudy": (215.0, 60.0, 240.0)
        }

        self.light_palette = {
            "happy": (38.0, 250.0, 230.0),
            "sad": (210.0, 240.0, 230.0),
            "angry": (352.0, 235.0, 230.0),
            "surprise": (278.0, 225.0, 225.0),
            "neutral": (216.0, 70.0, 62.0),
            "other": (278.0, 225.0, 225.0),
            "weather_rain": (214.0, 250.0, 235.0),
            "weather_hot": (30.0, 255.0, 235.0),
            "weather_snow": (190.0, 225.0, 215.0),
            "weather_thunder": (282.0, 235.0, 225.0),
            "weather_cloudy": (215.0, 120.0, 145.0)
        }

        self.emotion_palette = self.dark_palette
        self.target_emotion = "neutral"
        self.current_color_hue, self.current_color_sat, self.current_color_val = self.emotion_palette["neutral"]

        self.reset_emotion_timer = QTimer(self)
        self.reset_emotion_timer.setSingleShot(True)
        self.reset_emotion_timer.timeout.connect(self._reset_to_neutral)

        self.intro_progress = 0.0
        self.morph_scale = 1.0
        self.particles = []
        self.total_particles = 320
        self._init_particles()

    def get_orb_center(self) -> QPointF:
        return QPointF(self.width() / 2.0, self.height() / 2.0)

    def set_theme(self, theme: str):
        self.current_theme = theme
        self.emotion_palette = self.light_palette if theme == "light" else self.dark_palette
        if self.target_emotion in self.emotion_palette:
            self.current_color_hue, self.current_color_sat, self.current_color_val = self.emotion_palette[self.target_emotion]
        self.update()

    def set_framerate(self, fps: int):
        safe_fps = max(1, int(fps))
        self.target_fps = safe_fps
        self.speed_mult = 60.0 / safe_fps
        interval = max(1, round(1000.0 / safe_fps))
        self.timer.setInterval(interval)

    def _init_particles(self):
        self.particles.clear()
        for i in range(self.total_particles):
            r_dist = random.gauss(68, 16)
            if r_dist < 20:
                r_dist = 20 + random.uniform(0, 10)

            angle = random.uniform(0, math.pi * 2)
            speed = random.uniform(0.0015, 0.005) * (1 if random.random() > 0.2 else -0.6)

            x_start = -random.uniform(40, 160)
            y_start_off = random.gauss(0, 45)

            p1_x_off = -random.uniform(40, 100)
            p1_y_off = -random.uniform(30, 80)
            p2_x_off = random.uniform(30, 70)
            p2_y_off = random.uniform(20, 50)

            delay = (i / self.total_particles) * 0.55 + random.uniform(0, 0.04)

            self.particles.append({
                'r': r_dist,
                'accum_angle': angle,
                'speed': speed,
                'x_start': x_start,
                'y_start_off': y_start_off,
                'p1_x_off': p1_x_off,
                'p1_y_off': p1_y_off,
                'p2_x_off': p2_x_off,
                'p2_y_off': p2_y_off,
                'delay': delay,
                'size': random.uniform(0.7, 2.0),
                'alpha': random.randint(140, 255)
            })

    def start_intro_animation(self, duration=3800):
        if hasattr(self, 'intro_anim') and self.intro_anim.state() == QVariantAnimation.State.Running:
            self.intro_anim.stop()
        self.intro_progress = 0.0
        self._init_particles()

        self.intro_anim = QVariantAnimation(self)
        self.intro_anim.setDuration(duration)
        self.intro_anim.setStartValue(0.0)
        self.intro_anim.setEndValue(1.0)
        self.intro_anim.setEasingCurve(QEasingCurve.Type.InOutSine)

        def _on_val(v):
            self.intro_progress = float(v)
            self.update()

        self.intro_anim.valueChanged.connect(_on_val)
        self.intro_anim.start()

    def trigger_morph_bloom(self, start_scale: float = 0.35, duration: int = 480):
        self.intro_progress = 1.0
        self.morph_scale = start_scale
        self.morph_anim = QVariantAnimation(self)
        self.morph_anim.setDuration(duration)
        self.morph_anim.setStartValue(start_scale)
        self.morph_anim.setEndValue(1.0)
        self.morph_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.morph_anim.valueChanged.connect(lambda v: (setattr(self, 'morph_scale', float(v)), self.update()))
        self.morph_anim.start()

    def set_listening(self, state: bool):
        self.is_listening = state
        if not state and self.target_emotion == "neutral":
            self.current_color_hue, self.current_color_sat, self.current_color_val = self.emotion_palette["neutral"]

    def set_processing(self, state: bool):
        self.is_processing = state
        if state:
            self.target_impulse = 0.0

    def set_speaking(self, state: bool):
        self.is_speaking = state
        if state:
            self.reset_emotion_timer.stop()
        else:
            if self.target_emotion != "neutral":
                self.reset_emotion_timer.start(5000)

    def set_emotion(self, emotion: str):
        self.target_emotion = emotion if emotion in self.emotion_palette else "neutral"
        self.reset_emotion_timer.stop()
        if self.target_emotion != "neutral":
            if not self.is_speaking:
                self.reset_emotion_timer.start(5500)

    def _reset_to_neutral(self):
        self.target_emotion = "neutral"

    def trigger_wake_effect(self):
        self.boost = 2.2
        self.target_impulse = 0.6

    def set_new_year_mode(self, enabled: bool, duration_sec: float = 22.0):
        self._ny_mode_until = (time.monotonic() + float(duration_sec)) if enabled else 0.0
        if enabled:
            self.trigger_wake_effect()

    def on_audio_data(self, impulse: float, hue: float, is_music: bool):
        if self.is_speaking or self.is_listening or self.is_processing:
            self.target_impulse = 0.0
            return

        if is_music:
            scaled_impulse = impulse * self.music_blend
            if scaled_impulse > self.target_impulse:
                self.target_impulse = scaled_impulse
            self.music_hue = hue
            if impulse > 0.003:
                self.sound_presence = min(1.0, self.sound_presence + 0.12)
        else:
            self.target_impulse = 0.0
            self.sound_presence = max(0.0, self.sound_presence - 0.02)

    def animate(self):
        self.pulse += 0.015 * self.speed_mult
        self.beat_impulse += (self.target_impulse - self.beat_impulse) * 0.05 * self.speed_mult
        self.target_impulse *= math.pow(0.93, self.speed_mult)
        self.sound_presence = max(0.0, self.sound_presence - 0.003 * self.speed_mult)

        if self.is_listening:
            target_boost = 0.15
            self.music_blend = 0.0
        elif self.is_processing:
            target_boost = 1.6
            self.music_blend = 0.0
        elif self.is_speaking:
            target_boost = 1.3 + math.sin(self.pulse * 4.0) * 0.6
            self.music_blend = 0.0
        else:
            target_boost = 0.0
            self.music_blend = min(1.0, self.music_blend + 0.012 * self.speed_mult)

        self.boost += (target_boost - self.boost) * 0.08 * self.speed_mult
        effective_boost = self.boost if (self.is_listening or self.is_processing) else max(self.boost, self.beat_impulse * 2.8)

        self.music_flow_hue = (self.music_flow_hue + 0.20 * self.speed_mult) % 360.0

        if self.is_listening:
            self.listening_hue = (self.listening_hue + 0.9 * self.speed_mult) % 360.0
            target_h = self.listening_hue
            target_s = 230.0
            target_v = 135.0 if self.current_theme == "light" else 255.0
            color_rate = 0.08 * self.speed_mult
        elif getattr(self, "_ny_mode_until", 0.0) > 0:
            if time.monotonic() < self._ny_mode_until:
                blend = (math.sin(self.pulse * 2.2) + 1.0) * 0.5
                target_h = 42.0 + (190.0 - 42.0) * blend
                target_s = 220.0 if self.current_theme == "light" else 195.0
                target_v = 205.0 if self.current_theme == "light" else 255.0
                color_rate = 0.06 * self.speed_mult
            else:
                self._ny_mode_until = 0.0
                target_h, target_s, target_v = self.emotion_palette.get(self.target_emotion, self.emotion_palette["neutral"])
                color_rate = 0.03 * self.speed_mult
        elif self.target_emotion != "neutral":
            target_h, target_s, target_v = self.emotion_palette[self.target_emotion]
            color_rate = 0.045 * self.speed_mult
        elif self.is_processing:
            target_h = 36.0
            target_s = 210.0 if self.current_theme == "light" else 80.0
            target_v = 130.0 if self.current_theme == "light" else 255.0
            color_rate = 0.05 * self.speed_mult
        elif self.sound_presence > 0.05 or (self.beat_impulse > 0.01 and self.music_blend > 0.1):
            target_h = self.music_flow_hue
            if self.current_theme == "light":
                target_s = 230.0
                target_v = 135.0
            else:
                base_s = 45.0
                max_s = 225.0
                target_s = base_s + (max_s - base_s) * min(1.0, self.sound_presence * 1.5)
                target_v = 255.0
            color_rate = 0.035 * self.speed_mult
        else:
            target_h, target_s, target_v = self.emotion_palette["neutral"]
            color_rate = 0.03 * self.speed_mult

        h_diff = (target_h - self.current_color_hue + 180.0) % 360.0 - 180.0
        self.current_color_hue = (self.current_color_hue + h_diff * color_rate) % 360.0
        self.current_color_sat += (target_s - self.current_color_sat) * color_rate
        self.current_color_val += (target_v - self.current_color_val) * color_rate

        for p in self.particles:
            p['accum_angle'] = (p['accum_angle'] + p['speed'] * (1.0 + effective_boost) * self.speed_mult) % (math.pi * 2)

        self.update()

    def _get_bezier_pt(self, p0, p1, p2, p3, t):
        u = 1.0 - t
        tt = t * t
        uu = u * u
        return (
            uu * u * p0[0] + 3 * uu * t * p1[0] + 3 * u * tt * p2[0] + tt * t * p3[0],
            uu * u * p0[1] + 3 * uu * t * p1[1] + 3 * u * tt * p2[1] + tt * t * p3[1]
        )

    def paintEvent(self, event):
        T = self.intro_progress
        if T <= 0.001:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        orb_center = self.get_orb_center()
        cx = orb_center.x()
        cy = orb_center.y()

        p_val = math.sin(self.pulse * (2.5 if self.is_speaking else 1.0)) * (2.2 if self.is_speaking else 1.2)
        active_impulse = self.beat_impulse

        base_col = QColor.fromHsv(
            int(self.current_color_hue) % 360,
            int(max(0, min(255, self.current_color_sat))),
            int(max(0, min(255, self.current_color_val)))
        )

        painter.setPen(Qt.PenStyle.NoPen)

        if self.current_theme == "light":
            mic_glow = QRadialGradient(cx, cy, 112.0)
            mic_glow.setColorAt(0.0, QColor(255, 255, 255, int(115 * T)))
            mic_glow.setColorAt(0.45, QColor(255, 255, 255, int(75 * T)))
            mic_glow.setColorAt(0.75, QColor(250, 252, 255, int(30 * T)))
            mic_glow.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(QBrush(mic_glow))
            painter.drawEllipse(QPointF(cx, cy), 112.0, 112.0)

        for p in self.particles:
            if T < p['delay']:
                continue

            local_t = min(1.0, (T - p['delay']) / (1.0 - p['delay']))
            u = math.sin(local_t * (math.pi / 2))

            cur_angle = p['accum_angle']
            rad_focus = -8.0 if self.is_processing else 0.0
            target_rad = (p['r'] + rad_focus + (p_val * (1 if p['size'] > 1.2 else -1)) + (active_impulse * 22.0)) * self.morph_scale
            target_x = cx + math.cos(cur_angle) * target_rad
            target_y = cy + math.sin(cur_angle) * target_rad

            if u < 1.0:
                p0 = (p['x_start'], cy + p['y_start_off'])
                p1 = (cx + p['p1_x_off'], cy + p['p1_y_off'])
                p2 = (cx + p['p2_x_off'], cy + p['p2_y_off'])
                p3 = (target_x, target_y)
                px, py = self._get_bezier_pt(p0, p1, p2, p3, u)
            else:
                px, py = target_x, target_y

            col = QColor(base_col)
            base_alpha = p['alpha'] * (0.85 if self.boost < 0.6 and active_impulse < 0.01 else 1.0)
            if self.current_theme == "light":
                alpha = int(min(255, base_alpha * 1.35 * min(1.0, local_t * 2.0)))
            else:
                alpha = int(base_alpha * min(1.0, local_t * 1.8))
            col.setAlpha(alpha)

            painter.setBrush(QBrush(col))
            base_sz = p['size'] * 1.45 if self.current_theme == "light" else p['size']
            sz = base_sz + (active_impulse * 1.8)
            painter.drawEllipse(QRectF(px - sz / 2.0, py - sz / 2.0, sz, sz))

    def mouseMoveEvent(self, event):
        if self.intro_progress < 0.95:
            self.unsetCursor()
            super().mouseMoveEvent(event)
            return

        orb_center = self.get_orb_center()
        dist = math.hypot(event.pos().x() - orb_center.x(), event.pos().y() - orb_center.y())
        if dist <= 95:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if self.intro_progress < 0.95:
            super().mousePressEvent(event)
            return

        if event.button() == Qt.MouseButton.LeftButton:
            orb_center = self.get_orb_center()
            dist = math.hypot(event.pos().x() - orb_center.x(), event.pos().y() - orb_center.y())
            if dist <= 95:
                self.clicked.emit()
                event.accept()
                return
        super().mousePressEvent(event)


class AkiraMiniMicWidget(AkiraMicWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.total_particles = 90
        self._init_particles()

    def get_orb_center(self) -> QPointF:
        return QPointF(self.width() / 2.0, self.height() / 2.0)

    def _init_particles(self):
        self.particles.clear()
        for i in range(self.total_particles):
            r_dist = random.gauss(11, 2.5)
            if r_dist < 5:
                r_dist = 5 + random.uniform(0, 2)

            angle = random.uniform(0, math.pi * 2)
            speed = random.uniform(0.0015, 0.005) * (1 if random.random() > 0.2 else -0.6)

            x_start = -random.uniform(5, 20)
            y_start_off = random.gauss(0, 8)

            p1_x_off = -random.uniform(8, 20)
            p1_y_off = -random.uniform(6, 15)
            p2_x_off = random.uniform(6, 15)
            p2_y_off = random.uniform(4, 10)

            delay = (i / self.total_particles) * 0.55 + random.uniform(0, 0.04)

            self.particles.append({
                'r': r_dist,
                'accum_angle': angle,
                'speed': speed,
                'x_start': x_start,
                'y_start_off': y_start_off,
                'p1_x_off': p1_x_off,
                'p1_y_off': p1_y_off,
                'p2_x_off': p2_x_off,
                'p2_y_off': p2_y_off,
                'delay': delay,
                'size': random.uniform(0.5, 1.2),
                'alpha': random.randint(140, 255)
            })

    def paintEvent(self, event):
        T = self.intro_progress
        if T <= 0.001:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        orb_center = self.get_orb_center()
        cx = orb_center.x()
        cy = orb_center.y()

        painter.setPen(Qt.PenStyle.NoPen)

        if self.current_theme == "light":
            mini_glow = QRadialGradient(cx, cy, 18.0)
            mini_glow.setColorAt(0.0, QColor(255, 255, 255, int(115 * T)))
            mini_glow.setColorAt(0.55, QColor(255, 255, 255, int(55 * T)))
            mini_glow.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(QBrush(mini_glow))
            painter.drawEllipse(QPointF(cx, cy), 18.0, 18.0)

        p_val = math.sin(self.pulse * (2.5 if self.is_speaking else 1.0)) * (0.8 if self.is_speaking else 0.4)
        active_impulse = self.beat_impulse

        base_col = QColor.fromHsv(
            int(self.current_color_hue) % 360,
            int(max(0, min(255, self.current_color_sat))),
            int(max(0, min(255, self.current_color_val)))
        )

        for p in self.particles:
            if T < p['delay']:
                continue

            local_t = min(1.0, (T - p['delay']) / (1.0 - p['delay']))
            u = math.sin(local_t * (math.pi / 2))

            cur_angle = p['accum_angle']
            rad_focus = -3.0 if getattr(self, 'is_processing', False) else 0.0
            target_rad = p['r'] + rad_focus + p_val + (active_impulse * 5.0)
            target_x = cx + math.cos(cur_angle) * target_rad
            target_y = cy + math.sin(cur_angle) * target_rad

            if u < 1.0:
                p0 = (p['x_start'], cy + p['y_start_off'])
                p1 = (cx + p['p1_x_off'], cy + p['p1_y_off'])
                p2 = (cx + p['p2_x_off'], cy + p['p2_y_off'])
                p3 = (target_x, target_y)
                px, py = self._get_bezier_pt(p0, p1, p2, p3, u)
            else:
                px, py = target_x, target_y

            col = QColor(base_col)
            base_alpha = p['alpha'] * (0.85 if self.boost < 0.6 and active_impulse < 0.01 else 1.0)
            if self.current_theme == "light":
                alpha = int(min(255, base_alpha * 1.35 * min(1.0, local_t * 2.0)))
            else:
                alpha = int(base_alpha * min(1.0, local_t * 1.8))
            col.setAlpha(alpha)

            painter.setBrush(QBrush(col))
            base_sz = p['size'] * 1.35 if self.current_theme == "light" else p['size']
            sz = base_sz + (active_impulse * 1.0)
            painter.drawEllipse(QRectF(px - sz / 2.0, py - sz / 2.0, sz, sz))

    def mouseMoveEvent(self, event):
        if self.intro_progress < 0.95:
            self.unsetCursor()
            super().mouseMoveEvent(event)
            return

        orb_center = self.get_orb_center()
        dist = math.hypot(event.pos().x() - orb_center.x(), event.pos().y() - orb_center.y())
        if dist <= 20:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if self.intro_progress < 0.95:
            super().mousePressEvent(event)
            return

        if event.button() == Qt.MouseButton.LeftButton:
            orb_center = self.get_orb_center()
            dist = math.hypot(event.pos().x() - orb_center.x(), event.pos().y() - orb_center.y())
            if dist <= 20:
                self.clicked.emit()
                event.accept()
                return
        super().mousePressEvent(event)

class ThinkingLabel(QLabel):
    """Парящий статус размышлений Акиры с бегущим градиентом в цвет эмоции."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._opacity = 0.0
        self._offset_y = 6.0
        self.current_theme = "dark"
        self._accent_color = QColor("#ded7c4")
        self.setObjectName("ThinkingStatusLabel")
        self.setFixedHeight(20)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent; border: none;")

        self._shimmer_phase = 0.0
        self._shimmer_timer = QTimer(self)
        self._shimmer_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._shimmer_timer.setInterval(7)
        self._shimmer_timer.timeout.connect(self._on_shimmer_tick)

    def _on_shimmer_tick(self):
        self._shimmer_phase = (self._shimmer_phase + 0.004) % 1.0
        if self.isVisible():
            self.update()

    def set_accent_color(self, color: QColor):
        self._accent_color = QColor(color)
        if self.isVisible():
            self.update()

    def set_theme(self, theme: str):
        self.current_theme = theme
        self.update()

    def set_opacity(self, val: float):
        self.set_progress(val)
    
    def get_opacity(self) -> float:
        return self._opacity

    def set_progress(self, val: float):
        self._opacity = max(0.0, min(1.0, float(val)))
        self._offset_y = (1.0 - self._opacity) * 6.0
        if self._opacity > 0.01:
            if not self._shimmer_timer.isActive():
                self._shimmer_timer.start()
        else:
            self._shimmer_timer.stop()
        self.update()

    def paintEvent(self, event):
        if self._opacity <= 0.01 or not self.text():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        painter.translate(0, self._offset_y)

        font = self.font()
        painter.setFont(font)

        fm = painter.fontMetrics()
        text_w = max(40.0, float(fm.horizontalAdvance(self.text())))
        is_light = (self.current_theme == "light")

        # Базовый цвет букв парящий: в темной теме под цвет рамочки chat_window (#ded7c4), в светлой (#111318)
        if is_light:
            base_col = QColor(17, 19, 24, int(155 * self._opacity))
        else:
            base_col = QColor(222, 215, 196, int(150 * self._opacity))

        wave_w = max(90.0, text_w * 0.40)
        cx = -wave_w + self._shimmer_phase * (text_w + 2.0 * wave_w)
        sx = cx - wave_w / 2.0
        ex = cx + wave_w / 2.0

        grad = QLinearGradient(sx, 0, ex, 0)
        grad.setSpread(QGradient.Spread.PadSpread)

        accent = QColor(self._accent_color)
        h = accent.hue()
        s = accent.saturation()
        v = accent.value()
        if is_light:
            if h < 0:
                h = 35
            accent_peak = QColor.fromHsv(h, min(255, s + 35), max(40, int(v * 0.78)), int(255 * self._opacity))
        else:
            if h < 0:
                h = 42
            accent_peak = QColor.fromHsv(h, min(255, int(s * 1.15)), 255, int(255 * self._opacity))

        mid_col = QColor(
            int(base_col.red() * 0.35 + accent_peak.red() * 0.65),
            int(base_col.green() * 0.35 + accent_peak.green() * 0.65),
            int(base_col.blue() * 0.35 + accent_peak.blue() * 0.65),
            int(min(255, (base_col.alpha() + accent_peak.alpha()) * 0.6))
        )

        grad.setColorAt(0.0, base_col)
        grad.setColorAt(0.32, mid_col)
        grad.setColorAt(0.50, accent_peak)
        grad.setColorAt(0.68, mid_col)
        grad.setColorAt(1.0, base_col)

        painter.setPen(QPen(QBrush(grad), 1.0))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.text())
        painter.end()

class ChatHistoryFeed(SmoothScrollArea):
    """Лента основного чата с плавным инерционным скроллом и оформлением в стиле Студии."""
    _append_signal = pyqtSignal(str)

    def __init__(
        self,
        font_family: str = "Arial",
        chat_font_family: str = None,
        theme: str = "dark",
        parent=None,
    ):
        super().__init__(parent)
        self.font_family = font_family
        self.chat_font_family = chat_font_family or font_family
        self.current_theme = theme
        self.current_emotion = "neutral"
        self._active_stream: StudioAkiraStream | None = None
        self._entries: list[str] = []
        self._auto_stick_bottom = True

        self.setObjectName("ChatHistory")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)

        self.feed_widget = QWidget()
        self.feed_widget.setStyleSheet("background: transparent;")
        self.feed_layout = QVBoxLayout(self.feed_widget)
        self.feed_layout.setContentsMargins(2, 4, 6, 8)
        self.feed_layout.setSpacing(10)
        self.feed_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.feed_widget)

        self._append_signal.connect(self._append_on_gui_thread)
        self.verticalScrollBar().rangeChanged.connect(self._on_range_changed)

    def _on_range_changed(self, _min_v: int, max_v: int):
        if self._auto_stick_bottom and not self.user_scrolled_up and max_v > 0 and self.isVisible():
            self.smooth_scroll_to_bottom()

    def wheelEvent(self, event):
        if event.angleDelta().y() > 0 or event.pixelDelta().y() > 0:
            self._auto_stick_bottom = False
        super().wheelEvent(event)
        if not self.user_scrolled_up:
            self._auto_stick_bottom = True

    def showEvent(self, event):
        super().showEvent(event)
        if self._entries:
            self._auto_stick_bottom = True
            self.user_scrolled_up = False
            self._schedule_scroll_bottom()

    def _get_user_name(self) -> str:
        try:
            cfg = load_config()
            name = str(cfg.get("user_name", "")).strip()
            return name or "Вы"
        except Exception as e:
            logger.debug("Chat user_name lookup fallback: %s", e)
            return "Вы"

    def set_fonts(self, font_family: str, chat_font_family: str = None):
        if font_family:
            self.font_family = font_family
        if chat_font_family:
            self.chat_font_family = chat_font_family
        elif font_family:
            self.chat_font_family = font_family

    def setFont(self, font: QFont):
        super().setFont(font)
        if font and font.family():
            self.chat_font_family = font.family()

    def set_emotion(self, emotion: str):
        self.current_emotion = emotion or "neutral"

    def set_theme(self, theme: str):
        self.current_theme = theme
        for i in range(self.feed_layout.count()):
            item = self.feed_layout.itemAt(i)
            w = item.widget() if item else None
            if w and hasattr(w, "set_theme"):
                if isinstance(w, StudioAkiraStream):
                    w.set_theme(theme, get_studio_emotion_color(w.emotion, theme))
                else:
                    w.set_theme(theme)

    def finish_active_stream(self):
        if self._active_stream is not None:
            try:
                self._active_stream.finish_immediately()
            except RuntimeError:
                pass
            self._active_stream = None

    def _schedule_scroll_bottom(self):
        self._auto_stick_bottom = True
        self.user_scrolled_up = False
        QTimer.singleShot(35, lambda: self.smooth_scroll_to_bottom(force=True))

    def add_user_message(self, text: str, attached_file: str = None, is_voice: bool = False):
        clean = (text or "").strip()
        if not clean and not attached_file:
            return
        self.finish_active_stream()
        display_body = clean or "Изучи прикрепленный файл"
        msg_w = StudioUserMessage(
            display_body,
            user_name=self._get_user_name(),
            font_family=self.font_family,
            chat_font_family=self.chat_font_family,
            theme=self.current_theme,
            attached_file=attached_file,
            header_suffix="голос" if is_voice else "",
            parent=self.feed_widget,
        )
        self.feed_layout.addWidget(msg_w)
        self._entries.append(display_body)
        self._schedule_scroll_bottom()

    def add_akira_message(self, text: str, emotion: str = None, animate: bool = False):
        disp = clean_chat_display_text(text) if text else ""
        disp = (disp or text or "").strip()
        if not disp:
            return
        self.finish_active_stream()
        emo = emotion or self.current_emotion or "neutral"
        emo_col = get_studio_emotion_color(emo, self.current_theme)
        stream_w = StudioAkiraStream(
            disp,
            emo_col,
            font_family=self.font_family,
            chat_font_family=self.chat_font_family,
            theme=self.current_theme,
            emotion=emo,
            animate=animate,
            on_stream_tick=self.smooth_scroll_to_bottom,
            max_media_width=300,
            parent=self.feed_widget,
        )
        self._active_stream = stream_w if animate else None
        self.feed_layout.addWidget(stream_w)
        self._entries.append(disp)
        self._schedule_scroll_bottom()

    def stream_message(self, text: str, emotion: str = None):
        self.add_akira_message(text, emotion=emotion, animate=True)

    def append(self, raw_text: str):
        if not raw_text:
            return
        if QThread.currentThread() != self.thread():
            self._append_signal.emit(str(raw_text))
            return
        self._append_on_gui_thread(str(raw_text))

    def _append_on_gui_thread(self, raw_text: str):
        clean = (raw_text or "").strip()
        if not clean:
            return
        if clean.startswith("Вы (голос):"):
            body = clean[len("Вы (голос):"):].strip()
            self.add_user_message(body, is_voice=True)
        elif clean.startswith("Вы:"):
            body = clean[len("Вы:"):].strip()
            attached = None
            m = re.search(r"\s*\[📎\s*([^\]]+)\]\s*$", body)
            if m:
                attached = m.group(1).strip()
                body = body[:m.start()].strip()
            self.add_user_message(body, attached_file=attached, is_voice=False)
        elif clean.startswith("Акира:"):
            body = clean[len("Акира:"):].strip()
            self.add_akira_message(body, emotion=self.current_emotion, animate=False)
        else:
            self.add_akira_message(clean, emotion=self.current_emotion, animate=False)

    def toPlainText(self) -> str:
        return "\n\n".join(self._entries)

    def clear(self):
        self.finish_active_stream()
        self._entries.clear()
        while self.feed_layout.count():
            item = self.feed_layout.takeAt(0)
            w = item.widget() if item else None
            if w:
                w.deleteLater()


class ChatFrame(QFrame):

    CHAT_PLACEHOLDERS = [
        "Доверься мне...",
        "Какие мысли на сегодня?..",
        "Напиши мне что-нибудь...",
        "Рассказывай, я на связи...",
        "Жду твоих указаний...",
        "Чем займемся прямо сейчас?..",
        "Спроси меня о чем угодно...",
        "Внимательно слушаю...",
        "Шепни мне задачу...",
        "Давай сотворим что-то крутое..."
    ]
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.current_theme = "dark"
        self.border_phase = 0.0
        self.border_opacity = 0.0
        self.target_fps = 144
        self.speed_mult = 60.0 / 144.0
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(7)
        self.timer.timeout.connect(self.animate_border)

        self.dark_palette = {
            "happy": (45.0, 220.0, 255.0),
            "sad": (200.0, 210.0, 255.0),
            "angry": (352.0, 230.0, 255.0),
            "surprise": (280.0, 220.0, 255.0),
            "neutral": (42.0, 60.0, 160.0),
            "other": (280.0, 220.0, 255.0),
            "weather_rain": (212.0, 220.0, 255.0),
            "weather_hot": (45.0, 240.0, 255.0),
            "weather_snow": (185.0, 160.0, 255.0),
            "weather_thunder": (280.0, 230.0, 255.0),
            "weather_cloudy": (215.0, 60.0, 220.0)
        }

        self.light_palette = {
            "happy": (34.0, 245.0, 145.0),
            "sad": (212.0, 235.0, 140.0),
            "angry": (350.0, 240.0, 145.0),
            "surprise": (276.0, 230.0, 140.0),
            "neutral": (215.0, 55.0, 42.0),
            "other": (276.0, 230.0, 140.0),
            "weather_rain": (214.0, 245.0, 140.0),
            "weather_hot": (26.0, 255.0, 150.0),
            "weather_snow": (190.0, 225.0, 130.0),
            "weather_thunder": (282.0, 235.0, 140.0),
            "weather_cloudy": (215.0, 90.0, 85.0)
        }

        self.emotion_palette = self.dark_palette
        self.target_emotion = "neutral"
        self.cur_h, self.cur_s, self.cur_v = self.emotion_palette["neutral"]
        self.target_h, self.target_s, self.target_v = self.emotion_palette["neutral"]

        self.reset_emotion_timer = QTimer(self)
        self.reset_emotion_timer.setSingleShot(True)
        self.reset_emotion_timer.timeout.connect(self._reset_to_neutral)

        self.content_widget = QWidget(self)
        self.content_widget.setFixedHeight(280)
        self.content_widget.setStyleSheet("background: transparent;")

        self.content_opacity_effect = QGraphicsOpacityEffect(self.content_widget)
        self.content_opacity_effect.setOpacity(1.0)
        self.content_widget.setGraphicsEffect(self.content_opacity_effect)

        layout = QVBoxLayout(self.content_widget)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(6)

        self.chat_history = ChatHistoryFeed(theme=self.current_theme, parent=self.content_widget)
        layout.addWidget(self.chat_history, 1)

        self.attached_file = None

        self.file_container = QWidget()
        file_layout = QHBoxLayout(self.file_container)
        file_layout.setContentsMargins(0, 0, 0, 4)
        file_layout.setSpacing(6)

        self.file_label = QLabel("")
        self.file_label.setObjectName("FileLabel")
        file_layout.addWidget(self.file_label)

        self.remove_file_btn = QPushButton("✕")
        self.remove_file_btn.setObjectName("RemoveFileBtn")
        self.remove_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.remove_file_btn.setFixedSize(16, 16)
        self.remove_file_btn.clicked.connect(self.clear_attachment)
        file_layout.addWidget(self.remove_file_btn)
        file_layout.addStretch()

        self.file_container.hide()
        layout.addWidget(self.file_container, 0)

        self.thinking_label = ThinkingLabel(self)
        self.thinking_label.hide()
        layout.addWidget(self.thinking_label, 0)

        self.thinking_anim = QVariantAnimation(self)
        self.thinking_anim.setDuration(260)
        self.thinking_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.thinking_anim.valueChanged.connect(self.thinking_label.set_progress)

        self.thinking_cycle_timer = QTimer(self)
        self.thinking_cycle_timer.setInterval(2800)
        self.thinking_cycle_timer.timeout.connect(self._cycle_thinking_phrase)

        self.input_container = QWidget()
        self.input_container.setObjectName("InputContainer")
        self.input_container.setStyleSheet("background: transparent;")
        input_layout = QHBoxLayout(self.input_container)
        input_layout.setContentsMargins(0, 0, 0, 0)
        input_layout.setSpacing(6)

        self.attach_button = QPushButton()
        self.attach_button.setObjectName("AttachBtn")
        self.attach_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.attach_button.setFixedSize(32, 32)
        self.attach_button.clicked.connect(self.select_file)
        input_layout.addWidget(self.attach_button)

        self.input_field = QLineEdit()
        self.input_field.setObjectName("InputField")
        self.input_field.setFixedHeight(35)
        self.randomize_placeholder()
        input_layout.addWidget(self.input_field, 1)

        self.send_button = QPushButton()
        self.send_button.setObjectName("AttachBtn")
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.setFixedSize(32, 32)
        input_layout.addWidget(self.send_button)

        layout.addWidget(self.input_container, 0)

        self.update_icons()

    def set_content_opacity(self, opacity: float):
        self.content_opacity_effect.setOpacity(max(0.0, min(1.0, opacity)))
        self.content_widget.setVisible(opacity > 0.01)

    def set_border_opacity(self, opacity: float):
        self.border_opacity = max(0.0, min(1.0, opacity))
        self.update()

    def update_icons(self):
        icon_color = "#111318" if self.current_theme == "light" else "#ded7c4"
        self.attach_button.setText("")
        self.attach_button.setIcon(render_svg_icon(SVG_PAPERCLIP, icon_color, 16))
        self.attach_button.setIconSize(QSize(16, 16))

        self.send_button.setText("")
        self.send_button.setIcon(render_svg_icon(SVG_SEND, icon_color, 16))
        self.send_button.setIconSize(QSize(16, 16))

    def set_fonts(self, font_family: str, chat_font_family: str = None):
        if hasattr(self, 'chat_history'):
            self.chat_history.set_fonts(font_family, chat_font_family)
        if hasattr(self, 'thinking_label') and font_family:
            self.thinking_label.setFont(QFont(font_family, 9))

    def set_theme(self, theme: str):
        self.current_theme = theme
        if hasattr(self, 'chat_history'):
            self.chat_history.set_theme(theme)
        if hasattr(self, 'thinking_label'):
            self.thinking_label.set_theme(theme)
        self.emotion_palette = self.light_palette if theme == "light" else self.dark_palette
        if self.target_emotion in self.emotion_palette:
            self.target_h, self.target_s, self.target_v = self.emotion_palette[self.target_emotion]
            self.cur_h, self.cur_s, self.cur_v = self.emotion_palette[self.target_emotion]
        self.update_icons()
        self.update()

    def set_emotion(self, emotion: str):
        emo = emotion if emotion in self.emotion_palette else "neutral"
        self.target_emotion = emo
        if hasattr(self, 'chat_history'):
            self.chat_history.set_emotion(emo)
        self.target_h, self.target_s, self.target_v = self.emotion_palette[emo]
        self.reset_emotion_timer.stop()
        if emo != "neutral":
            self.reset_emotion_timer.start(12000)

    def _reset_to_neutral(self):
        self.target_emotion = "neutral"
        self.target_h, self.target_s, self.target_v = self.emotion_palette["neutral"]

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'theme_overlay'):
            self.theme_overlay.setGeometry(self.rect())
        w = self.width()
        h = self.height()
        self.content_widget.setGeometry(0, 0, w, 280)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, 'timer') and not self.timer.isActive():
            safe_fps = max(1, int(getattr(self, 'target_fps', 144)))
            self.timer.start(max(1, round(1000.0 / safe_fps)))

    def set_framerate(self, fps: int):
        safe_fps = max(1, int(fps))
        self.target_fps = safe_fps
        self.speed_mult = 60.0 / safe_fps
        self.timer.setInterval(max(1, round(1000.0 / safe_fps)))

    def hideEvent(self, event):
        super().hideEvent(event)
        if hasattr(self, 'timer') and self.timer.isActive():
            self.timer.stop()

    def mousePressEvent(self, event):
        event.accept()

    THINKING_PHRASES = [
        "Варю мысли под синтвейв...",
        "Перебираю полочки в памяти...",
        "Секунду, шезлонг видеокарты нагревается...",
        "Строю дерево вероятностей...",
        "Ищу красивое решение без костылей...",
        "Разгоняю кулеры ради ответа...",
        "Проверяю гипотезы в фоновом потоке...",
        "Вчитываюсь в суть вопроса...",
        "Пересобираю логику на лету..."
    ]

    THINKING_FILE_PHRASES = [
        "Сканирую прикрепленный документ...",
        "Вчитываюсь в строки файла...",
        "Разбираю структуру данных...",
        "Выделяю главное из документа..."
    ]

    def randomize_placeholder(self):
        phrase = random.choice(self.CHAT_PLACEHOLDERS)
        self.input_field.setPlaceholderText(phrase)

    def start_thinking(self, has_file=False):
        pool = self.THINKING_FILE_PHRASES if has_file else self.THINKING_PHRASES
        self._current_thinking_pool = pool
        self._last_phrase = random.choice(pool)
        self.thinking_label.setText(self._last_phrase)
        self.thinking_label.set_theme(self.current_theme)
        self.thinking_label.set_accent_color(
            QColor.fromHsv(int(self.cur_h) % 360, int(self.cur_s), int(self.cur_v))
        )
        self.thinking_label.set_progress(0.0)
        self.thinking_label.show()

        if hasattr(self, 'thinking_anim'):
            self.thinking_anim.stop()

        self.thinking_anim = QVariantAnimation(self)
        self.thinking_anim.setDuration(480)
        self.thinking_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.thinking_anim.setStartValue(self.thinking_label.get_opacity())
        self.thinking_anim.setEndValue(1.0)
        self.thinking_anim.valueChanged.connect(self.thinking_label.set_progress)
        self.thinking_anim.start()

        self.thinking_cycle_timer.start()

    def _cycle_thinking_phrase(self):
        pool = getattr(self, '_current_thinking_pool', self.THINKING_PHRASES)
        candidates = [p for p in pool if p != self._last_phrase]
        new_phrase = random.choice(candidates) if candidates else pool[0]
        self._last_phrase = new_phrase

        fade_out = QVariantAnimation(self)
        fade_out.setDuration(280)
        fade_out.setEasingCurve(QEasingCurve.Type.InQuad)
        fade_out.setStartValue(self.thinking_label.get_opacity())
        fade_out.setEndValue(0.05)
        fade_out.valueChanged.connect(self.thinking_label.set_progress)

        def _on_faded():
            self.thinking_label.setText(new_phrase)
            fade_in = QVariantAnimation(self)
            fade_in.setDuration(360)
            fade_in.setEasingCurve(QEasingCurve.Type.OutQuad)
            fade_in.setStartValue(0.05)
            fade_in.setEndValue(1.0)
            fade_in.valueChanged.connect(self.thinking_label.set_progress)
            fade_in.start()
            self._fade_in_sub = fade_in

        fade_out.finished.connect(_on_faded)
        fade_out.start()
        self._fade_out_sub = fade_out

    def stop_thinking(self):
        self.thinking_cycle_timer.stop()
        if hasattr(self, 'thinking_anim'):
            self.thinking_anim.stop()

        self.thinking_anim = QVariantAnimation(self)
        self.thinking_anim.setDuration(420)
        self.thinking_anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self.thinking_anim.setStartValue(self.thinking_label.get_opacity())
        self.thinking_anim.setEndValue(0.0)
        self.thinking_anim.valueChanged.connect(self.thinking_label.set_progress)

        def _on_hide():
            if self.thinking_label.get_opacity() <= 0.02:
                self.thinking_label.hide()
                self.thinking_label.setText("")

        self.thinking_anim.finished.connect(_on_hide)
        self.thinking_anim.start()

    def select_file(self):
        path = open_file_dialog(
            self,
            "Выберите файл для Акиры",
            "",
            "Все поддерживаемые файлы (*.txt *.pdf *.docx *.png *.jpg *.jpeg *.bmp *.webp *.md *.py *.json *.csv *.log);;Изображения (*.png *.jpg *.jpeg *.bmp *.webp);;Тексты и Документы (*.txt *.pdf *.docx *.md *.py *.json *.csv *.log);;Все файлы (*)"
        )
        if path:
            self.attached_file = path
            self.file_label.setText(f"📎 {os.path.basename(path)}")
            self.file_container.show()

    def clear_attachment(self):
        self.attached_file = None
        self.file_label.clear()
        self.file_container.hide()

    def animate_border(self):
        mult = getattr(self, "speed_mult", 1.0)
        self.border_phase += 0.012 * mult
        rate = min(1.0, 0.06 * mult)
        self.cur_h += (self.target_h - self.cur_h) * rate
        self.cur_s += (self.target_s - self.cur_s) * rate
        self.cur_v += (self.target_v - self.cur_v) * rate
        if hasattr(self, 'thinking_label') and self.thinking_label.isVisible():
            self.thinking_label.set_accent_color(
                QColor.fromHsv(int(self.cur_h) % 360, int(self.cur_s), int(self.cur_v))
            )
        self.update()

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if w < 20 or h < 8:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)

        fill_col = QColor(238, 242, 248, 215) if self.current_theme == "light" else QColor(8, 8, 5, 235)
        painter.fillPath(path, fill_col)

        if self.border_opacity > 0.01:
            cx, cy = w / 2.0, h / 2.0
            diag = math.hypot(w, 280) / 2.0
            dx = math.cos(self.border_phase) * diag
            dy = math.sin(self.border_phase) * diag

            h_val = int(self.cur_h) % 360
            s_val = int(max(0, min(255, self.cur_s)))
            v_val = int(max(0, min(255, self.cur_v)))

            op = self.border_opacity

            if self.current_theme == "light":
                c_bright = QColor.fromHsv(h_val, min(255, int(s_val * 1.05)), int(v_val), int(255 * op))
                c_mid = QColor.fromHsv(h_val, int(s_val), int(v_val * 0.95), int(150 * op))
                c_dark = QColor.fromHsv(h_val, max(30, int(s_val * 0.7)), int(v_val), int(30 * op))
                border_width = 2.0
            else:
                c_bright = QColor.fromHsv(h_val, s_val, v_val, int(230 * op))
                c_mid = QColor.fromHsv(h_val, min(255, s_val + 20), max(20, int(v_val * 0.55)), int(140 * op))
                c_dark = QColor.fromHsv(h_val, min(255, s_val + 40), max(10, int(v_val * 0.22)), int(50 * op))
                border_width = 1.5

            border_grad = QLinearGradient(cx - dx, cy - dy, cx + dx, cy + dy)
            border_grad.setColorAt(0.0, c_dark)
            border_grad.setColorAt(0.35, c_mid)
            border_grad.setColorAt(0.5, c_bright)
            border_grad.setColorAt(0.65, c_mid)
            border_grad.setColorAt(1.0, c_dark)

            border_width = 2.5 if self.current_theme == "light" else 1.5
            pen_border = QPen(QBrush(border_grad), border_width)
            painter.setPen(pen_border)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)


class BackgroundFrame(QFrame):
    def __init__(self, parent=None, star_count: int = 70, dust_count: int = 900):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.current_theme = "dark"
        self.mic_widget = None
        self.wave_phase = 0.0
        self.speed_mult = 60.0 / 144.0
        self._reveal_width = None
        self._reveal_anchor_right = True
        self._ny_active = False
        self._ny_start_time = 0.0
        self._ny_end_time = 0.0
        self._ny_snowflakes = []
        self._ny_fireworks = []
        self._ny_next_burst_time = 0.0
        self._ny_bursts_left = 0
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.animate_bg)
        self.timer.start(7)

        self.dust_palettes = {
            "dark": ["#ffffff", "#f7f5ef", "#ded7c4", "#c7c0ac", "#aba48f", "#9e9780", "#78735f", "#545041"],
            "light": ["#111318", "#171a22", "#1f242e", "#282f3c", "#0d0e13", "#1b1f28", "#222733"]
        }

        self.stars = []
        for _ in range(int(star_count)):
            self.stars.append({
                'offset_right': random.uniform(10, 870),
                'ry': random.uniform(0.01, 0.99),
                'size': random.uniform(0.6, 1.3),
                'phase': random.uniform(0, math.pi * 2),
                'speed': random.uniform(0.015, 0.035)
            })

        self.dust_cloud = []
        for _ in range(int(dust_count)):
            curve = random.choice([0, 0, 0, 1, 1, 2])
            spread = random.gauss(0, 12) if random.random() < 0.7 else random.gauss(0, 26)
            self.dust_cloud.append({
                'curve_idx': curve,
                't': random.uniform(0.0, 1.0),
                'offset_x': random.gauss(0, 14),
                'offset_y': spread,
                'size': random.uniform(0.6, 1.6),
                'palette_idx': random.randint(0, len(self.dust_palettes["dark"]) - 1),
                'alpha': random.randint(35, 200),
                'twinkle_speed': random.uniform(0.02, 0.06),
                'twinkle_phase': random.uniform(0, math.pi * 2)
            })

    def set_reveal_width(self, width: int | None, anchor_right: bool = True):
        """Ограничивает отрисовку корпуса шириной `width` без перестановки дочерних виджетов."""
        self._reveal_width = None if width is None else int(width)
        self._reveal_anchor_right = bool(anchor_right)
        self.update()

    def visible_rect(self) -> QRect:
        full_w = self.width()
        h = self.height()
        if self._reveal_width is None:
            return QRect(0, 0, full_w, h)
        vw = max(0, min(full_w, int(self._reveal_width)))
        vx = (full_w - vw) if self._reveal_anchor_right else 0
        return QRect(vx, 0, vw, h)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "timer") and not self.timer.isActive():
            fps = max(1, int(round(60.0 / max(0.1, self.speed_mult))))
            self.timer.start(max(1, round(1000.0 / fps)))

    def hideEvent(self, event):
        super().hideEvent(event)
        if hasattr(self, "timer") and self.timer.isActive():
            self.timer.stop()

    def set_mic_widget(self, widget):
        self.mic_widget = widget
        self.update()

    def set_theme(self, theme: str):
        self.current_theme = theme
        self.update()

    def set_framerate(self, fps: int):
        safe_fps = max(1, int(fps))
        self.speed_mult = 60.0 / safe_fps
        interval = max(1, round(1000.0 / safe_fps))
        self.timer.setInterval(interval)

    def _spawn_firework_burst(self):
        vr = self.visible_rect()
        vw = max(120, vr.width())
        vh = max(120, self.height())
        cx = vr.x() + random.uniform(vw * 0.20, vw * 0.80)
        cy = random.uniform(vh * 0.14, vh * 0.48)
        palette = (
            ("#d97706", "#0284c7", "#e11d48", "#f59e0b")
            if self.current_theme == "light"
            else ("#ffe082", "#80deea", "#ffab91", "#ffffff")
        )
        main_hex = random.choice(palette)
        accent_hex = random.choice(palette)
        sparks = []
        count = 26
        for idx in range(count):
            angle = (2.0 * math.pi * idx / count) + random.uniform(-0.12, 0.12)
            speed = random.uniform(1.4, 3.6)
            sparks.append({
                "x": cx,
                "y": cy,
                "vx": math.cos(angle) * speed,
                "vy": math.sin(angle) * speed,
                "life": 1.0,
                "decay": random.uniform(0.014, 0.024),
                "size": random.uniform(1.6, 3.0),
                "color": main_hex if idx % 2 == 0 else accent_hex,
            })
        self._ny_fireworks.append(sparks)

    def start_new_year_effect(self, duration_sec: float = 22.0):
        now_m = time.monotonic()
        self._ny_active = True
        self._ny_start_time = now_m
        self._ny_end_time = now_m + max(4.0, float(duration_sec))
        self._ny_bursts_left = 5
        self._ny_next_burst_time = now_m + 1.15
        self._ny_fireworks.clear()
        self._ny_snowflakes.clear()

        vr = self.visible_rect()
        vw = max(160, vr.width())
        vh = max(160, self.height())
        for _ in range(44):
            self._ny_snowflakes.append({
                "x": vr.x() + random.uniform(8, vw - 8),
                "y": random.uniform(-40, vh),
                "vy": random.uniform(0.55, 1.45),
                "phase": random.uniform(0.0, math.pi * 2.0),
                "sway_speed": random.uniform(0.025, 0.055),
                "size": random.uniform(1.6, 3.4),
                "alpha": random.randint(90, 210),
            })

        self._spawn_firework_burst()
        self._spawn_firework_burst()
        self.update()

    def stop_new_year_effect(self):
        self._ny_active = False
        self._ny_bursts_left = 0
        self._ny_fireworks.clear()
        self._ny_snowflakes.clear()
        self.update()

    def animate_bg(self):
        self.wave_phase += 0.005 * self.speed_mult
        for star in self.stars:
            star['phase'] += star['speed'] * self.speed_mult
        for d in self.dust_cloud:
            d['twinkle_phase'] += d['twinkle_speed'] * self.speed_mult

        if self._ny_active:
            now_m = time.monotonic()
            vr = self.visible_rect()
            vw = max(160, vr.width())
            vh = max(160, self.height())

            if self._ny_bursts_left > 0 and now_m >= self._ny_next_burst_time:
                self._spawn_firework_burst()
                self._ny_bursts_left -= 1
                self._ny_next_burst_time = now_m + random.uniform(1.1, 1.9)

            remaining = self._ny_end_time - now_m
            fading_out = remaining <= 2.5

            alive_flakes = []
            for fl in self._ny_snowflakes:
                fl["phase"] += fl["sway_speed"] * self.speed_mult
                fl["y"] += fl["vy"] * self.speed_mult
                fl["x"] += math.sin(fl["phase"]) * 0.45 * self.speed_mult
                if fl["y"] > vh + 8:
                    if fading_out:
                        continue
                    fl["y"] = -6.0
                    fl["x"] = vr.x() + random.uniform(8, vw - 8)
                alive_flakes.append(fl)
            self._ny_snowflakes = alive_flakes

            alive_bursts = []
            for burst in self._ny_fireworks:
                alive_sparks = []
                for sp in burst:
                    sp["x"] += sp["vx"] * self.speed_mult
                    sp["y"] += sp["vy"] * self.speed_mult
                    sp["vx"] *= math.pow(0.975, self.speed_mult)
                    sp["vy"] = sp["vy"] * math.pow(0.975, self.speed_mult) + 0.032 * self.speed_mult
                    sp["life"] -= sp["decay"] * self.speed_mult
                    if sp["life"] > 0.02:
                        alive_sparks.append(sp)
                if alive_sparks:
                    alive_bursts.append(alive_sparks)
            self._ny_fireworks = alive_bursts

            if now_m >= self._ny_end_time and not self._ny_fireworks:
                self._ny_active = False
                self._ny_snowflakes.clear()

        self.update()

    def _get_bezier_point(self, p0, p1, p2, p3, t):
        u = 1 - t
        tt = t * t
        uu = u * u
        uuu = uu * u
        ttt = tt * t
        x = uuu * p0[0] + 3 * uu * t * p1[0] + 3 * u * tt * p2[0] + ttt * p3[0]
        y = uuu * p0[1] + 3 * uu * t * p1[1] + 3 * u * tt * p2[1] + ttt * p3[1]
        return x, y

    def paintEvent(self, event):
        full_w, h = self.width(), self.height()
        vw = full_w if self._reveal_width is None else max(0, min(full_w, int(self._reveal_width)))
        if vw <= 2 or h <= 2:
            return
        vx = (full_w - vw) if self._reveal_anchor_right else 0
        vr_x = float(vx)
        vr_w = float(vw)
        vr_h = float(h)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        clip_path = QPainterPath()
        clip_path.addRoundedRect(QRectF(vr_x, 0.0, vr_w, vr_h), 16, 16)

        if self.current_theme == "light":
            bg_grad = QLinearGradient(vr_x, 0, vr_x + vr_w, vr_h)
            bg_grad.setColorAt(0.0, QColor(234, 238, 245, 205))
            bg_grad.setColorAt(0.5, QColor(222, 228, 238, 215))
            bg_grad.setColorAt(1.0, QColor(208, 217, 230, 220))
            painter.fillPath(clip_path, bg_grad)
        else:
            painter.fillPath(clip_path, QColor(6, 6, 4, 240))
        painter.setClipPath(clip_path)

        shift1 = math.sin(self.wave_phase) * 20
        shift2 = math.cos(self.wave_phase * 0.6) * 24

        curves = [
            (
                (vr_x + vr_w * 0.02, vr_h + 80),
                (vr_x + vr_w * 0.35 + shift1, vr_h * 0.42 + shift2),
                (vr_x + vr_w * 0.68 - shift2, vr_h * 0.82 + shift1),
                (vr_x + vr_w + 80, vr_h * 0.18)
            ),
            (
                (vr_x + vr_w * 0.15, vr_h + 80),
                (vr_x + vr_w * 0.48 - shift2, vr_h * 0.52 + shift1),
                (vr_x + vr_w * 0.78 + shift1, vr_h * 0.78 - shift2),
                (vr_x + vr_w + 80, vr_h * 0.42)
            ),
            (
                (vr_x + vr_w * 0.32, vr_h + 80),
                (vr_x + vr_w * 0.62 + shift1, vr_h * 0.65 - shift2),
                (vr_x + vr_w * 0.88 - shift1, vr_h * 0.86 + shift2),
                (vr_x + vr_w + 80, vr_h * 0.68)
            )
        ]

        right_edge = vr_x + vr_w
        for star in self.stars:
            sx = right_edge - star['offset_right']
            if sx < vr_x:
                continue
            sy = star['ry'] * vr_h
            twinkle = (math.sin(star['phase']) + 1) / 2
            sz = star['size']

            painter.setPen(Qt.PenStyle.NoPen)
            if self.current_theme == "light":
                alpha = int(25 + twinkle * 130)
                star_col = QColor(17, 19, 24, alpha)
            else:
                alpha = int(20 + twinkle * 210)
                star_col = QColor(222, 215, 196, alpha)

            painter.setBrush(QBrush(star_col))
            painter.drawEllipse(QRectF(sx - sz, sy - sz, sz * 2, sz * 2))

        palette = self.dust_palettes.get(self.current_theme, self.dust_palettes["dark"])

        painter.setPen(Qt.PenStyle.NoPen)
        for d in self.dust_cloud:
            p0, p1, p2, p3 = curves[d['curve_idx']]
            bx, by = self._get_bezier_point(p0, p1, p2, p3, d['t'])
            px = bx + d['offset_x']
            py = by + d['offset_y']

            twinkle = (math.sin(d['twinkle_phase']) + 1) / 2
            alpha = int(d['alpha'] * (0.5 + 0.5 * twinkle))

            color_hex = palette[d['palette_idx'] % len(palette)]
            col = QColor(color_hex)
            col.setAlpha(alpha)

            sz = d['size']

            painter.setBrush(QBrush(col))
            painter.drawEllipse(QRectF(px - sz / 2.0, py - sz / 2.0, sz, sz))

        if self._ny_active:
            now_m = time.monotonic()
            fade_mult = 1.0
            if now_m > (self._ny_end_time - 2.5):
                fade_mult = max(0.0, min(1.0, (self._ny_end_time - now_m) / 2.5))

            for fl in self._ny_snowflakes:
                if fl["x"] < vr_x - 8 or fl["x"] > vr_x + vr_w + 8:
                    continue
                alpha = int(fl["alpha"] * fade_mult)
                if alpha <= 2:
                    continue
                snow_col = (
                    QColor(96, 165, 250, alpha)
                    if self.current_theme == "light"
                    else QColor(240, 249, 255, alpha)
                )
                painter.setBrush(QBrush(snow_col))
                s = fl["size"]
                painter.drawEllipse(QRectF(fl["x"] - s / 2.0, fl["y"] - s / 2.0, s, s))

            for burst in self._ny_fireworks:
                for sp in burst:
                    if sp["x"] < vr_x - 8 or sp["x"] > vr_x + vr_w + 8:
                        continue
                    sp_col = QColor(sp["color"])
                    sp_col.setAlpha(int(max(0, min(255, 245 * sp["life"] * fade_mult))))
                    painter.setBrush(QBrush(sp_col))
                    sz_s = sp["size"] * (0.55 + 0.45 * sp["life"])
                    painter.drawEllipse(QRectF(sp["x"] - sz_s / 2.0, sp["y"] - sz_s / 2.0, sz_s, sz_s))

        glass_pen = QPen(
            QColor(255, 255, 255, 140) if self.current_theme == "light" else QColor(222, 215, 196, 35),
            1.0
        )
        painter.setPen(glass_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(vr_x + 0.5, 0.5, max(1.0, vr_w - 1.0), vr_h - 1.0), 16, 16)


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


class ThemeRevealOverlay(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.old_pixmap = None
        self.radius = 0.0
        self.center_pt = QPointF(0, 0)
        self.max_radius = 1.0

        self.anim = QVariantAnimation(self)
        self.anim.setDuration(420)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.anim.valueChanged.connect(self._on_anim_step)
        self.anim.finished.connect(self._on_anim_finished)
        self.hide()

    def start_reveal(self, old_pixmap: QPixmap, center: QPoint):
        self.old_pixmap = old_pixmap
        self.center_pt = QPointF(center)
        w, h = self.parent().width(), self.parent().height()
        self.setGeometry(0, 0, w, h)

        corners = [QPointF(0, 0), QPointF(w, 0), QPointF(0, h), QPointF(w, h)]
        self.max_radius = max(math.hypot(c.x() - self.center_pt.x(), c.y() - self.center_pt.y()) for c in corners) + 20.0

        self.radius = 0.0
        self.show()
        self.raise_()

        self.anim.stop()
        self.anim.setStartValue(0.0)
        self.anim.setEndValue(self.max_radius)
        self.anim.start()

    def _on_anim_step(self, val):
        self.radius = float(val)
        self.update()

    def _on_anim_finished(self):
        self.hide()
        self.old_pixmap = None

    def paintEvent(self, event):
        if not self.old_pixmap or self.radius >= self.max_radius:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        path = QPainterPath()
        path.setFillRule(Qt.FillRule.OddEvenFill)
        path.addRoundedRect(QRectF(0, 0, self.width(), self.height()), 16, 16)
        path.addEllipse(self.center_pt, self.radius, self.radius)

        painter.setClipPath(path)
        painter.drawPixmap(self.rect(), self.old_pixmap)


class MainWindow(QWidget):
    _ny_preview_requested = pyqtSignal()
    _ny_stop_requested = pyqtSignal()
    _budget_alert_requested = pyqtSignal(str)

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.drag_position = QPoint()
        self.ui_revealed = False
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
        self.is_ambient_chatter_enabled = bool(self.config.get("is_ambient_chatter_enabled", True)) if isinstance(self.config, dict) else True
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
        raw_hz = int(round(screen.refreshRate())) if screen else 144
        auto_fps = max(120, min(144, raw_hz)) if raw_hz > 0 else 144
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

        if hasattr(self, 'chatter_btn'):
            chatter_on = getattr(self, 'is_ambient_chatter_enabled', True)
            self.chatter_btn.set_svg(SVG_CHATTER_ON if chatter_on else SVG_CHATTER_OFF)
            if chatter_on:
                self.chatter_btn.setToolTip("Живые реплики вслух: включены (нажмите, чтобы отключить)")
            else:
                self.chatter_btn.setToolTip("Живые реплики вслух: отключены (нажмите, чтобы включить)")

        if hasattr(self, 'mute_btn'):
            mute_svg = SVG_MUTE if self.is_muted else SVG_VOLUME
            self.mute_btn.set_svg(mute_svg)

        if hasattr(self, 'update_badge_btn'):
            self.update_badge_btn.update_icon()

        if hasattr(self, 'min_btn'):
            self.min_btn.update_icon()

        if hasattr(self, 'close_btn'):
            self.close_btn.update_icon()

    def apply_theme(self, theme: str, initial: bool = False):
        if not initial and hasattr(self, 'theme_overlay'):
            old_pixmap = self.grab()
            if hasattr(self, 'settings_panel') and hasattr(self.settings_panel, 'theme_combo') and self.settings_panel.isVisible():
                combo = self.settings_panel.theme_combo
                center = combo.mapTo(self, combo.rect().center())
            else:
                center = QPoint(self.width() // 2, self.height() // 2)

        self.current_theme = theme
        self.bg_frame.setStyleSheet(get_main_style(theme))
        self.bg_frame.set_theme(theme)
        self.left_panel.set_theme(theme)
        self.right_panel.set_theme(theme)
        self.settings_panel.set_theme(theme)
        if hasattr(self, 'studio_panel'):
            self.studio_panel.set_theme(theme)

        self.mini_window.setStyleSheet(get_main_style(theme))
        self.mini_window.set_theme(theme)
        self.update_title_icons()

        if sys.platform != "win32" and enable_window_acrylic:
            try:
                tint = "20E8EEF5" if theme == "light" else "25080805"
                enable_window_acrylic(int(self.winId()), tint)
            except Exception as e:
                logger.debug("MainWindow apply_theme acrylic skipped: %s", e)

        if not initial:
            cfg = load_config()
            cfg["theme"] = theme
            if isinstance(self.config, dict):
                self.config["theme"] = theme
            save_config(cfg)
            if hasattr(self, 'theme_overlay'):
                self.theme_overlay.start_reveal(old_pixmap, center)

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
        try:
            from PyQt6.QtWidgets import QSystemTrayIcon
            tray = self.findChild(QSystemTrayIcon)
            if tray is not None and QSystemTrayIcon.supportsMessages():
                tray.showMessage(
                    "Akira — Контроль бюджета",
                    clean_reason,
                    QSystemTrayIcon.MessageIcon.Warning,
                    6000,
                )
        except Exception as e:
            logger.debug("FinOps tray notification skipped: %s", e)
        if hasattr(self, "settings_panel") and hasattr(self.settings_panel, "refresh_finops_ui"):
            self.settings_panel.refresh_finops_ui()
        if "IDE Bridge" in clean_reason and hasattr(self, "chat_history"):
            self.chat_history.append(f"Акира (FinOps): {clean_reason}\n")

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

    def bring_to_front(self):
        if getattr(self, "is_mini_mode", False) and hasattr(self, "mini_window") and self.mini_window is not None:
            if not self.mini_window.isVisible() or self.mini_window.isMinimized():
                self.show_animated()
            self.mini_window.setWindowState(
                (self.mini_window.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
            )
            self.mini_window.raise_()
            self.mini_window.activateWindow()
            if _user32:
                try:
                    hwnd = int(self.mini_window.winId())
                    _user32.BringWindowToTop(hwnd)
                    _user32.SetForegroundWindow(hwnd)
                except Exception as e:
                    logger.debug("Win32 mini_window bring_to_front skipped: %s", e)
            return

        if not self.isVisible() or self.isMinimized() or (sys.platform != "win32" and self.windowOpacity() < 0.99):
            self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
            self.showNormal()
        self.raise_()
        self.activateWindow()
        if _user32 and hasattr(self, "winId"):
            try:
                hwnd = int(self.winId())
                _user32.BringWindowToTop(hwnd)
                _user32.SetForegroundWindow(hwnd)
            except Exception as e:
                logger.debug("Win32 main window bring_to_front skipped: %s", e)

    def nativeEvent(self, eventType, message):
        if sys.platform != "win32":
            return False, 0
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
    
    def show_animated(self, from_minimize: bool = False):
        if getattr(self, 'is_mini_mode', False) and hasattr(self, 'mini_window'):
            screen = QGuiApplication.primaryScreen().availableGeometry()
            x = screen.right() - 460 - 20
            y = screen.bottom() - 56 - 20
            self.mini_window.show_at(x, y)
            self._window_ready = True
            self._check_and_reveal()
            return

        if hasattr(self, 'opening_anim') and self.opening_anim.state() == QPropertyAnimation.State.Running:
            return

        if hasattr(self, 'closing_anim') and self.closing_anim.state() == QPropertyAnimation.State.Running:
            self.closing_anim.stop()

        self._is_animating_window = True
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
            if sys.platform != "win32":
                self.setWindowOpacity(1.0)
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

            self.opening_anim = QPropertyAnimation(self, b"windowOpacity")
            self.opening_anim.setDuration(280)
            self.opening_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.opening_anim.setStartValue(float(self.windowOpacity()))
            self.opening_anim.setEndValue(1.0)
            self.opening_anim.finished.connect(_on_opened)
            self.opening_anim.start()
            return

        if sys.platform == "win32":
            start_y = avail.y() + avail.height() + 50
            was_hidden_or_min = not self.isVisible() or self.isMinimized() or from_minimize
            if was_hidden_or_min:
                self.setWindowState(Qt.WindowState.WindowNoState)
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

            self.opening_anim = QPropertyAnimation(self, b"pos")
            self.opening_anim.setDuration(450)
            self.opening_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.opening_anim.setStartValue(anim_start)
            self.opening_anim.setEndValue(QPoint(x, y))
            self.opening_anim.finished.connect(_on_opened)
            self.opening_anim.start()
            return

        # Linux X11 (Cinnamon): стартуем строго внутри рабочей области (не пересекая нижнюю панель WM)
        max_safe_y = max(avail.y(), avail.y() + avail.height() - h)
        start_y = min(y + 20, max_safe_y)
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

        anim_pos = QPropertyAnimation(self, b"pos")
        anim_pos.setDuration(280)
        anim_pos.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim_pos.setStartValue(QPoint(x, start_y))
        anim_pos.setEndValue(QPoint(x, y))

        anim_op = QPropertyAnimation(self, b"windowOpacity")
        anim_op.setDuration(280)
        anim_op.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim_op.setStartValue(start_op)
        anim_op.setEndValue(1.0)

        self.opening_anim = QParallelAnimationGroup(self)
        self.opening_anim.addAnimation(anim_pos)
        self.opening_anim.addAnimation(anim_op)
        self.opening_anim.finished.connect(_on_opened)
        self.opening_anim.start()

    def _animate_down_and_do(self, action_func):
        if hasattr(self, 'closing_anim') and self.closing_anim.state() == QPropertyAnimation.State.Running:
            return

        if hasattr(self, 'opening_anim') and self.opening_anim.state() == QPropertyAnimation.State.Running:
            self.opening_anim.stop()

        self._is_animating_window = True

        def _on_closed():
            try:
                action_func()
                if sys.platform != "win32":
                    # Не возвращаем opacity=1.0 сразу после showMinimized()/hide(): на X11/Cinnamon WM
                    # окно при сворачивании остаётся видимым на экране во время анимации WM,
                    # из-за чего мгновенный сброс opacity создаёт телепортацию обратно и повторное скрытие.
                    self.setWindowOpacity(0.0)
            finally:
                self._is_animating_window = False

        if sys.platform != "win32" and is_wayland():
            self.closing_anim = QPropertyAnimation(self, b"windowOpacity")
            self.closing_anim.setDuration(240)
            self.closing_anim.setEasingCurve(QEasingCurve.Type.InCubic)
            self.closing_anim.setStartValue(float(self.windowOpacity()))
            self.closing_anim.setEndValue(0.0)
            self.closing_anim.finished.connect(_on_closed)
            self.closing_anim.start()
            return

        if sys.platform == "win32":
            full = QGuiApplication.primaryScreen().geometry()
            target_y = full.y() + full.height() + 15

            self.closing_anim = QPropertyAnimation(self, b"pos")
            self.closing_anim.setDuration(450)
            self.closing_anim.setEasingCurve(QEasingCurve.Type.InCubic)
            self.closing_anim.setStartValue(self.pos())
            self.closing_anim.setEndValue(QPoint(self.x(), target_y))
            self.closing_anim.finished.connect(_on_closed)
            self.closing_anim.start()
            return

        avail = QGuiApplication.primaryScreen().availableGeometry()
        win_h = self.height() if self.height() > 0 else self.WINDOW_HEIGHT
        max_safe_y = max(avail.y(), avail.y() + avail.height() - win_h)
        target_y = min(self.y() + 20, max(self.y(), max_safe_y))

        anim_pos = QPropertyAnimation(self, b"pos")
        anim_pos.setDuration(240)
        anim_pos.setEasingCurve(QEasingCurve.Type.InCubic)
        anim_pos.setStartValue(self.pos())
        anim_pos.setEndValue(QPoint(self.x(), target_y))

        anim_op = QPropertyAnimation(self, b"windowOpacity")
        anim_op.setDuration(240)
        anim_op.setEasingCurve(QEasingCurve.Type.InCubic)
        anim_op.setStartValue(float(self.windowOpacity()))
        anim_op.setEndValue(0.0)

        self.closing_anim = QParallelAnimationGroup(self)
        self.closing_anim.addAnimation(anim_pos)
        self.closing_anim.addAnimation(anim_op)
        self.closing_anim.finished.connect(_on_closed)
        self.closing_anim.start()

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

    def _start_telegram_delayed(self):
        if getattr(self, "_is_shutting_down", False):
            return
        if self.telegram_thread is None:
            self.telegram_thread = TelegramBotThread(parent=self)
            self.telegram_thread.start()

    def _check_updates(self):
        if getattr(self, "_is_shutting_down", False):
            return
        self.update_checker = UpdateCheckerThread(parent=self)
        self.update_checker.update_available.connect(self.on_update_found)
        self.update_checker.start()

    def on_update_found(self, new_ver: str, changelog: str, download_url: str):
        self.settings_panel.set_update_available(new_ver, changelog, download_url)
        self.update_badge_btn.update_icon()
        self.update_badge_btn.show()

    def open_settings_for_update(self):
        if not (self.settings_panel.isVisible() and self.settings_panel.maximumWidth() > 0):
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
                self._update_click_mask(w)
                self.bg_frame.repaint()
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
            self._update_click_mask(self.NORMAL_WIDTH)
            self.bg_frame.set_reveal_width(self.NORMAL_WIDTH, anchor_right=True)
            self.bg_frame.repaint()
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
            self.studio_opacity.setOpacity(0.0)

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
                self.studio_opacity.setOpacity(0.0)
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
            self.command_parser.llm.set_model("gigachat")

            try:
                self.studio_fade_anim.finished.disconnect()
            except Exception as e:
                logger.debug("studio_fade_anim collapse disconnect skipped: %s", e)
            self.studio_fade_anim.stop()
            self.studio_fade_anim.setDuration(200)
            self.studio_fade_anim.setEasingCurve(QEasingCurve.Type.InQuad)
            self.studio_fade_anim.setStartValue(self.studio_opacity.opacity())
            self.studio_fade_anim.setEndValue(0.0)

            def on_fade_out_finished():
                self.studio_panel.hide()
                if sys.platform == "win32":
                    self._update_click_mask(self.EXTENDED_WIDTH)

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
        if self.settings_panel.isVisible() and self.settings_panel.maximumWidth() > 0:
            self._do_toggle_settings(force_close=True)

        # Фаза 1: если открыта Студия, сначала растворяем её и сворачиваем корпус
        if self.window_mode == "extended":
            self.window_mode = "normal"
            self.update_title_icons()
            self.command_parser.llm.set_model("gigachat")
            start_w, end_w = self._expand_anim_bounds()

            try:
                self.studio_fade_anim.finished.disconnect()
            except Exception as e:
                logger.debug("studio_fade_anim mini disconnect skipped: %s", e)
            self.studio_fade_anim.stop()
            self.studio_fade_anim.setDuration(170)
            self.studio_fade_anim.setEasingCurve(QEasingCurve.Type.InQuad)
            self.studio_fade_anim.setStartValue(self.studio_opacity.opacity())
            self.studio_fade_anim.setEndValue(0.0)

            def _after_studio_fade():
                self.studio_panel.hide()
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
        self.update_title_icons()

        # Лёгкое стягивание частиц большой сферы к ядру перед растворением
        self.left_panel.set_processing(True)

        # Фаза 2А: большое окно плавно опускается вниз и растворяется
        main_pos_anim = QPropertyAnimation(self, b"pos")
        main_pos_anim.setDuration(290)
        main_pos_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        main_pos_anim.setStartValue(cur_pos)
        main_pos_anim.setEndValue(QPoint(cur_pos.x(), cur_pos.y() + 26))

        main_op_anim = QPropertyAnimation(self, b"windowOpacity")
        main_op_anim.setDuration(270)
        main_op_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        main_op_anim.setStartValue(1.0)
        main_op_anim.setEndValue(0.0)

        def _on_main_faded():
            self.hide()
            self.move(cur_pos)
            self.setWindowOpacity(1.0)
            self.left_panel.set_processing(False)

        main_op_anim.finished.connect(_on_main_faded)

        # Фаза 2Б: с нахлёстом 110 мс снизу вверх выплывает мини-капсула
        def _spawn_mini():
            self.mini_window.mini_mic.set_emotion(self.left_panel.target_emotion)
            self.mini_window.mini_mic.trigger_morph_bloom(start_scale=0.30, duration=420)
            self.mini_window.setWindowOpacity(0.0)
            self.mini_window.show_at(target_x, target_y + 22)

            mini_pos_anim = QPropertyAnimation(self.mini_window, b"pos")
            mini_pos_anim.setDuration(300)
            mini_pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            mini_pos_anim.setStartValue(QPoint(target_x, target_y + 22))
            mini_pos_anim.setEndValue(QPoint(target_x, target_y))

            mini_op_anim = QPropertyAnimation(self.mini_window, b"windowOpacity")
            mini_op_anim.setDuration(280)
            mini_op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            mini_op_anim.setStartValue(0.0)
            mini_op_anim.setEndValue(1.0)

            def _on_mini_shown():
                self.mini_window.setWindowOpacity(1.0)
                self._is_mode_animating = False
                self._mini_transition_refs.clear()

            mini_pos_anim.finished.connect(_on_mini_shown)
            self._mini_transition_refs.extend([mini_pos_anim, mini_op_anim])
            mini_pos_anim.start()
            mini_op_anim.start()

        self._mini_transition_refs = [main_pos_anim, main_op_anim]
        main_pos_anim.start()
        main_op_anim.start()
        QTimer.singleShot(110, _spawn_mini)

        cfg = load_config()
        cfg["is_mini_mode"] = True
        if isinstance(self.config, dict):
            self.config["is_mini_mode"] = True
        save_config(cfg)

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
        self.update_title_icons()

        # Фаза 1: мини-капсула мягко опускается вниз и растворяется
        mini_pos_anim = QPropertyAnimation(self.mini_window, b"pos")
        mini_pos_anim.setDuration(230)
        mini_pos_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        mini_pos_anim.setStartValue(mini_pos)
        mini_pos_anim.setEndValue(QPoint(mini_pos.x(), mini_pos.y() + 20))

        mini_op_anim = QPropertyAnimation(self.mini_window, b"windowOpacity")
        mini_op_anim.setDuration(210)
        mini_op_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        mini_op_anim.setStartValue(1.0)
        mini_op_anim.setEndValue(0.0)

        def _on_mini_hidden():
            self.mini_window.hide()
            self.mini_window.setWindowOpacity(1.0)

        mini_op_anim.finished.connect(_on_mini_hidden)

        # Фаза 2: с нахлёстом 95 мс вверх выплывает основной корпус, а сфера распускается из ядра
        def _spawn_main():
            self._apply_collapsed_geometry()

            self.left_panel.set_emotion(self.mini_window.mini_mic.target_emotion)
            self.left_panel.trigger_morph_bloom(start_scale=0.35, duration=480)

            self.setWindowOpacity(0.0)
            self.move(target_x, target_y + 26)
            QWidget.show(self)
            self.raise_()
            self.activateWindow()

            if sys.platform != "win32" and enable_window_acrylic:
                try:
                    tint = "20E8EEF5" if self.current_theme == "light" else "25080805"
                    enable_window_acrylic(int(self.winId()), tint)
                except Exception as e:
                    logger.debug("restore_from_mini acrylic skipped: %s", e)

            main_pos_anim = QPropertyAnimation(self, b"pos")
            main_pos_anim.setDuration(320)
            main_pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            main_pos_anim.setStartValue(QPoint(target_x, target_y + 26))
            main_pos_anim.setEndValue(QPoint(target_x, target_y))

            main_op_anim = QPropertyAnimation(self, b"windowOpacity")
            main_op_anim.setDuration(300)
            main_op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            main_op_anim.setStartValue(0.0)
            main_op_anim.setEndValue(1.0)

            def _on_main_shown():
                self.setWindowOpacity(1.0)
                self._is_mode_animating = False
                self._mini_transition_refs.clear()

            main_pos_anim.finished.connect(_on_main_shown)
            self._mini_transition_refs.extend([main_pos_anim, main_op_anim])
            main_pos_anim.start()
            main_op_anim.start()

        self._mini_transition_refs = [mini_pos_anim, mini_op_anim]
        mini_pos_anim.start()
        mini_op_anim.start()
        QTimer.singleShot(95, _spawn_main)

        cfg = load_config()
        cfg["is_mini_mode"] = False
        if isinstance(self.config, dict):
            self.config["is_mini_mode"] = False
        save_config(cfg)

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

        self.title_btns_widget = QWidget()
        self.title_btns_widget.setObjectName("TitleBtnsWidget")
        title_btns_layout = QHBoxLayout(self.title_btns_widget)
        title_btns_layout.setContentsMargins(4, 2, 4, 2)
        title_btns_layout.setSpacing(3)

        self.exit_btn = EmotionHoverButton(SVG_POWER, main_window=self)
        self.exit_btn.setObjectName("ExitBtn")
        self.exit_btn.clicked.connect(self.exit_app)
        title_btns_layout.addWidget(self.exit_btn)

        self.settings_btn = EmotionHoverButton(SVG_SETTINGS, main_window=self)
        self.settings_btn.clicked.connect(self.toggle_settings)
        title_btns_layout.addWidget(self.settings_btn)

        self.studio_btn = EmotionHoverButton(SVG_STUDIO, main_window=self)
        self.studio_btn.clicked.connect(self.toggle_extended_mode)
        title_btns_layout.addWidget(self.studio_btn)

        self.mini_mode_btn = EmotionHoverButton(SVG_MINI, main_window=self)
        self.mini_mode_btn.clicked.connect(self.toggle_mini_mode)
        title_btns_layout.addWidget(self.mini_mode_btn)

        self.toggle_chat_btn = EmotionHoverButton(SVG_CHAT, main_window=self)
        self.toggle_chat_btn.clicked.connect(self.toggle_chat)
        title_btns_layout.addWidget(self.toggle_chat_btn)

        self.game_mode_btn = EmotionHoverButton(SVG_GAMEPAD, main_window=self)
        self.game_mode_btn.setToolTip("Игровой режим (отключить реакции на речь)")
        self.game_mode_btn.clicked.connect(lambda: self.toggle_game_mode())
        title_btns_layout.addWidget(self.game_mode_btn)

        self.chatter_btn = EmotionHoverButton(SVG_CHATTER_ON, main_window=self)
        self.chatter_btn.setToolTip("Живые реплики вслух: включены (нажмите, чтобы отключить)")
        self.chatter_btn.clicked.connect(self.toggle_ambient_chatter)
        title_btns_layout.addWidget(self.chatter_btn)

        self.mute_btn = EmotionHoverButton(SVG_VOLUME, main_window=self)
        self.mute_btn.clicked.connect(self.toggle_mute)
        title_btns_layout.addWidget(self.mute_btn)

        self.update_badge_btn = EmotionHoverButton(SVG_UPDATE, main_window=self)
        self.update_badge_btn.setObjectName("UpdateNotificationBadge")
        self.update_badge_btn.clicked.connect(self.open_settings_for_update)
        self.update_badge_btn.hide()
        title_btns_layout.addWidget(self.update_badge_btn)

        self.min_btn = EmotionHoverButton(SVG_MINIMIZE, main_window=self)
        self.min_btn.clicked.connect(self.minimize_animated)
        title_btns_layout.addWidget(self.min_btn)

        self.close_btn = EmotionHoverButton(SVG_CLOSE, main_window=self)
        self.close_btn.clicked.connect(self.close_animated)
        title_btns_layout.addWidget(self.close_btn)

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
        self.settings_panel.setMinimumWidth(0)
        self.settings_panel.setMaximumWidth(0)
        self.settings_panel.hide()
        self.settings_panel.speak_requested.connect(self.speak_reply)
        self.settings_panel.vision_state_changed.connect(self.on_vision_state_changed)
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

        self.title_btns_opacity = QGraphicsOpacityEffect(self.title_btns_widget)
        self.title_btns_opacity.setOpacity(0.0)
        self.title_btns_widget.setGraphicsEffect(self.title_btns_opacity)

        self.title_btns_anim = QPropertyAnimation(self.title_btns_opacity, b"opacity")
        self.title_btns_anim.setDuration(700)
        self.title_btns_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.title_btns_anim.setStartValue(0.0)
        self.title_btns_anim.setEndValue(1.0)

        self.title_btns_widget.hide()
        self.set_ui_interactive(False)

        self.settings_anim_group = QParallelAnimationGroup(self)
        self.settings_anim_group.finished.connect(self._on_settings_anim_finished)

        self.chat_anim = QVariantAnimation(self)
        self.chat_anim.setDuration(340)
        self.chat_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.chat_anim.valueChanged.connect(self._on_chat_anim_step)
        self.chat_anim.finished.connect(self._on_chat_anim_finished)
        self._is_chat_animating = False
        self._pending_action = None

        self.bg_frame.set_mic_widget(self.left_panel)

        self.mini_window = MiniWindow(theme=self.current_theme, font_family=self.font_family)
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

    def on_deep_drowsiness(self):
        cfg = load_config()
        if not cfg.get("modules", {}).get("eye_tracking", False):
            return

        user_name = cfg.get("user_name", "друг")
        msg = f"{user_name}, тебе нужно поспать! Не забывай о своём здоровье!"

        self.chat_history.append(f"Акира: {msg}\n")
        self.speak_reply(msg)

    def on_frequent_blinking(self):
        cfg = load_config()
        if not cfg.get("modules", {}).get("eye_tracking", False):
            return

        user_name = cfg.get("user_name", "друг")
        msg = f"{user_name}, сделай перерыв и отдохни!"

        self.chat_history.append(f"Акира: {msg}\n")
        self.speak_reply(msg)

    def set_ui_interactive(self, enabled: bool):
        if hasattr(self, 'close_btn'):
            self.close_btn.setEnabled(enabled)
        if hasattr(self, 'min_btn'):
            self.min_btn.setEnabled(enabled)
        if hasattr(self, 'exit_btn'):
            self.exit_btn.setEnabled(enabled)
        if hasattr(self, 'settings_btn'):
            self.settings_btn.setEnabled(enabled)
        if hasattr(self, 'studio_btn'):
            self.studio_btn.setEnabled(enabled)
        if hasattr(self, 'mini_mode_btn'):
            self.mini_mode_btn.setEnabled(enabled)
        if hasattr(self, 'toggle_chat_btn'):
            self.toggle_chat_btn.setEnabled(enabled)
        if hasattr(self, 'game_mode_btn'):
            self.game_mode_btn.setEnabled(enabled)
        if hasattr(self, 'mute_btn'):
            self.mute_btn.setEnabled(enabled)
        if hasattr(self, 'update_badge_btn'):
            self.update_badge_btn.setEnabled(enabled)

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

    def toggle_ambient_chatter(self):
        self.is_ambient_chatter_enabled = not getattr(self, 'is_ambient_chatter_enabled', True)
        self.update_title_icons()

        cfg = load_config()
        cfg["is_ambient_chatter_enabled"] = self.is_ambient_chatter_enabled
        if isinstance(self.config, dict):
            self.config["is_ambient_chatter_enabled"] = self.is_ambient_chatter_enabled
        save_config(cfg)

        if self.is_ambient_chatter_enabled:
            self._schedule_ambient_chatter()
        elif hasattr(self, 'ambient_timer') and self.ambient_timer.isActive():
            self.ambient_timer.stop()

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
        if hasattr(self, '_ny_song_fade_timer') and self._ny_song_fade_timer and self._ny_song_fade_timer.isActive():
            self._ny_song_fade_timer.stop()
        self.stop_new_year_song(fade_sec=0.0)
        register_holiday_audio_hooks(None, None, None)

        volume_ducker.force_restore()
        activity_tracker.stop()
        app = QApplication.instance()
        if app:
            app.quit()
        os._exit(0)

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
            if 5 <= hour < 12:
                morning_phrases = [
                    f"Доброе утро, {user_name}! Заваривай кофе, а я пока проверю системы ☕",
                    f"Доброе утро, {user_name}! Готова к новому дню.",
                    f"С добрым утром! Надеюсь, ты отлично спал{end_a} ✨"
                ]
                return random.choice(morning_phrases)
            elif 12 <= hour < 18:
                day_phrases = [
                    f"Привет, {user_name}! Отличный день, чтобы свернуть пару гор.",
                    f"Добрый день, {user_name}! Рада тебя видеть, я вся во внимании.",
                    f"Привет! На связи и готова помогать ✨"
                ]
                return random.choice(day_phrases)
            elif 18 <= hour < 23:
                evening_phrases = [
                    f"Добрый вечер, {user_name}! Как прошёл день? Я на связи.",
                    f"Привет, {user_name}! Вечер обещает быть продуктивным.",
                    f"Добрый вечер! Рада, что ты снова за компьютером ✨"
                ]
                return random.choice(evening_phrases)
            else:
                night_phrases = [
                    f"Привет, полуночник! Не забывай об отдыхе, но если надо поработать — я рядом 🌙",
                    f"Доброй ночи, {user_name}! Надеюсь, ты ненадолго, отдых очень важен 😴",
                    f"Привет! Ночные посиделки? Я готова ассистировать ✨"
                ]
                return random.choice(night_phrases)

        if elapsed_since_exit < 300:
            quick_reboot_phrases = [
                "Быстрый ребут? Я уже в строю!",
                "Опять перезагрузка? Я на месте, продолжаем.",
                "Снова тут! Все системы в норме.",
                f"Не успел{end_a} моргнуть, а я уже снова проснулась 😉"
            ]
            return random.choice(quick_reboot_phrases)

        return_phrases = [
            f"С возвращением! Я уже начала скучать. Продолжим?",
            f"Ты вернулся — и это отличная новость. С чего начнём?",
            f"О, ты вернулся! Я как раз думала о тебе. Чем займёмся?",
            f"Ты снова здесь. Прекрасно — значит, продолжим наше маленькое приключение."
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

    def play_initial_greeting(self):
        if getattr(self, "_is_shutting_down", False):
            return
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
            self.tts_thread.say(text, is_whisper=is_whisper, trace_id=trace_id)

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
            self.left_panel.set_processing(False)
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_processing(False)
            if hasattr(self, 'voice_worker') and self.voice_worker.text:
                self.chat_history.append(f"Вы (голос): {self.voice_worker.text}")
            emotion = getattr(self.command_parser, "last_emotion", "neutral")
            self.left_panel.set_emotion(emotion)
            if hasattr(self, 'mini_window'):
                self.mini_window.mini_mic.set_emotion(emotion)
            if hasattr(self, 'studio_panel'):
                self.studio_panel.set_emotion(emotion)
            self.right_panel.set_emotion(emotion)

    def stream_text_to_chat(self, text: str, prefix: str = "Акира: "):
        text = clean_chat_display_text(text)
        if not text:
            return
        emotion = getattr(self.right_panel, "target_emotion", "neutral") if hasattr(self, "right_panel") else "neutral"
        if hasattr(self, "chat_history") and hasattr(self.chat_history, "stream_message"):
            self.chat_history.stream_message(text, emotion=emotion)
        elif hasattr(self, "chat_history"):
            self.chat_history.append(f"{prefix}{text}")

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
        if not event.spontaneous():
            if not getattr(self, "_is_shutting_down", False) and (
                hasattr(self, "tts_thread")
                or hasattr(self, "stt_thread")
                or hasattr(self, "vision_thread")
                or hasattr(self, "audio_worker")
                or hasattr(self, "telegram_thread")
            ):
                self.shutdown()
            event.accept()
            return
        if getattr(self, "_is_shutting_down", False):
            event.accept()
            return
        event.ignore()
        self.close_animated()

    @staticmethod
    def _stop_worker_cooperatively(worker, stop_method: str = "stop", wait_ms: int = 800):
        if worker is None:
            return
        stopper = getattr(worker, stop_method, None)
        if callable(stopper):
            try:
                stopper()
            except Exception as e:
                logger.debug("Worker %s() raised during shutdown: %s", stop_method, e)
        if hasattr(worker, "requestInterruption"):
            try:
                worker.requestInterruption()
            except Exception as e:
                logger.debug("Worker requestInterruption failed: %s", e)
        if hasattr(worker, "isRunning") and worker.isRunning():
            worker.wait(wait_ms)
        if hasattr(worker, "isRunning") and worker.isRunning():
            detached = globals().setdefault("_SHUTDOWN_DETACHED_WORKERS", [])
            if worker not in detached:
                detached.append(worker)
                try:
                    worker.finished.connect(
                        lambda w=worker: detached.remove(w) if w in detached else None
                    )
                except Exception as e:
                    logger.debug("Detached worker finished hook skipped: %s", e)
                try:
                    if hasattr(worker, "setParent"):
                        worker.setParent(None)
                except Exception as e:
                    logger.debug("Detached worker setParent(None) skipped: %s", e)

    def shutdown(self):
        if getattr(self, '_is_shutting_down', False):
            return
        self._is_shutting_down = True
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
                push_context_snapshot_to_server(force=True)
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

    def toggle_settings(self):
        if getattr(self, 'is_mini_mode', False):
            return
        is_opening = not (self.settings_panel.isVisible() and self.settings_panel.maximumWidth() > 0)
        if is_opening and self.right_panel.isVisible() and self.right_panel.height() > 10:
            self._pending_action = "settings"
            self._do_toggle_chat(force_close=True)
        else:
            self._do_toggle_settings()

    def _do_toggle_settings(self, force_close=False):
        self.settings_anim_group.stop()
        self.settings_anim_group.clear()

        is_opening = not (self.settings_panel.isVisible() and self.settings_panel.maximumWidth() > 0)
        if force_close:
            is_opening = False

        anim_settings_min = QPropertyAnimation(self.settings_panel, b"minimumWidth")
        anim_settings_min.setDuration(380)
        anim_settings_min.setEasingCurve(QEasingCurve.Type.OutQuart)

        anim_settings_max = QPropertyAnimation(self.settings_panel, b"maximumWidth")
        anim_settings_max.setDuration(380)
        anim_settings_max.setEasingCurve(QEasingCurve.Type.OutQuart)

        cur_w = self.settings_panel.width() if self.settings_panel.isVisible() else 0
        target_w = (self.NORMAL_WIDTH - 12) - 12

        scroll = getattr(self.settings_panel, "scroll", None)
        scroll_w = scroll.widget() if scroll is not None else None
        if scroll is not None:
            scroll._lock_content_width = True
            if (not is_opening) and scroll.viewport() is not None and scroll.viewport().width() > 120:
                lock_w = scroll.viewport().width()
            elif getattr(scroll, "_last_vp_w", 0) > 120:
                lock_w = int(scroll._last_vp_w)
            else:
                self.settings_panel.ensurePolished()
                scroll.ensurePolished()
                cm = self.settings_panel.contentsMargins()
                lm = self.settings_panel.layout().contentsMargins() if self.settings_panel.layout() is not None else None
                sc_cm = scroll.contentsMargins()
                sb = scroll.verticalScrollBar()
                if sb is not None:
                    sb.ensurePolished()
                    sb_w = sb.width() if (sb.isVisible() and sb.width() > 0) else max(4, sb.sizeHint().width())
                else:
                    sb_w = 4
                extra_w = (
                    cm.left() + cm.right()
                    + (lm.left() + lm.right() if lm is not None else 0)
                    + sc_cm.left() + sc_cm.right()
                )
                lock_w = max(120, target_w - extra_w - sb_w)
        else:
            lock_w = max(120, target_w - 26)

        if is_opening:
            self.settings_panel.reset_border()
            self.settings_panel.setMinimumWidth(cur_w)
            self.settings_panel.setMaximumWidth(cur_w)
            self.settings_panel.show()
            if scroll_w is not None:
                scroll_w.setFixedWidth(lock_w)
                if scroll_w.layout() is not None:
                    scroll_w.layout().activate()

            anim_settings_min.setStartValue(cur_w)
            anim_settings_min.setEndValue(target_w)
            anim_settings_max.setStartValue(cur_w)
            anim_settings_max.setEndValue(target_w)
        else:
            if scroll_w is not None:
                scroll_w.setFixedWidth(lock_w)
            self.settings_panel.reset_border()
            anim_settings_min.setStartValue(cur_w)
            anim_settings_min.setEndValue(0)
            anim_settings_max.setStartValue(cur_w)
            anim_settings_max.setEndValue(0)

        self.settings_anim_group.addAnimation(anim_settings_min)
        self.settings_anim_group.addAnimation(anim_settings_max)
        self.settings_anim_group.start()

    def _on_settings_anim_finished(self):
        scroll = getattr(self.settings_panel, "scroll", None)
        scroll_w = scroll.widget() if scroll is not None else None
        if scroll is not None:
            scroll._lock_content_width = False
        if scroll_w is not None:
            scroll_w.setMinimumWidth(0)
            vp_w = scroll.viewport().width() if scroll is not None and scroll.viewport() is not None else 0
            if vp_w > 120 and self.settings_panel.maximumWidth() > 0:
                scroll._last_vp_w = vp_w
            scroll_w.setMaximumWidth(vp_w if vp_w > 0 else 16777215)

        if self.settings_panel.maximumWidth() == 0:
            self.settings_panel.hide()
            self.settings_panel.reset_border()
        else:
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
        if is_opening and self.settings_panel.isVisible() and self.settings_panel.maximumWidth() > 0:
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