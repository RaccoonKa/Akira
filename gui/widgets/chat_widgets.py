import math
import os
import random
import re
import sys
import time
from PyQt6.QtCore import (
    QByteArray,
    QEasingCurve,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QGradient,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from core.logger import get_logger
from core.utils.config import get_api_key, load_config, sanitize_user_name, save_config
from core.utils.text_cleaner import clean_chat_display_text
from gui.ui_helpers import open_file_dialog
from gui.windows.studio_frame import (
    SmoothScrollArea,
    StudioAkiraStream,
    StudioUserMessage,
    get_studio_emotion_color,
)

logger = get_logger("chat_widgets")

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

SVG_CHEVRON_LEFT = SVG_MINIMIZE.replace(
    '<line x1="5" y1="12" x2="19" y2="12"/>',
    '<polyline points="15 18 9 12 15 6"/>',
)

SVG_CHEVRON_RIGHT = SVG_MINIMIZE.replace(
    '<line x1="5" y1="12" x2="19" y2="12"/>',
    '<polyline points="9 18 15 12 9 6"/>',
)


_SVG_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}


def render_svg_icon(svg_xml: str, color: str, size: int = 15) -> QIcon:
    cache_key = (svg_xml, color, int(size))
    cached = _SVG_ICON_CACHE.get(cache_key)
    if cached is not None:
        return cached
    xml = svg_xml.replace("{color}", color).replace('viewBox="0 0 24 24"', 'viewBox="-1.5 -1.5 27 27"')
    renderer = QSvgRenderer(QByteArray(xml.encode("utf-8")))
    scale = 2
    pixmap = QPixmap(size * scale, size * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0.0, 0.0, float(size * scale), float(size * scale)))
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    icon = QIcon(pixmap)
    if len(_SVG_ICON_CACHE) >= 256:
        _SVG_ICON_CACHE.clear()
    _SVG_ICON_CACHE[cache_key] = icon
    return icon


class EmotionHoverButton(QPushButton):
    """Кнопка плашки с динамической сменой цветов эмоций и эффектом блокировки."""

    def __init__(self, svg_xml: str = "", main_window=None, parent=None):
        super().__init__(parent)
        self.main_window = main_window
        self.svg_xml = svg_xml
        self.icon_size = 16
        self._is_denied_animating = False
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("TitleBtn")
        self.update_icon()

    def set_svg(self, svg_xml: str):
        self.svg_xml = svg_xml
        self.update_icon()

    def get_default_color(self) -> str:
        theme = getattr(self.main_window, "current_theme", "dark")
        return "#111318" if theme == "light" else "#ded7c4"

    def get_locked_color(self) -> str:
        theme = getattr(self.main_window, "current_theme", "dark")
        return "#88909e" if theme == "light" else "#6e6958"

    def get_random_emotion_color(self) -> str:
        theme = getattr(self.main_window, "current_theme", "dark")
        if theme == "light":
            h, s, v = random.choice([
                (34.0, 245.0, 145.0),
                (212.0, 235.0, 140.0),
                (350.0, 240.0, 145.0),
                (276.0, 230.0, 140.0),
                (214.0, 245.0, 140.0),
                (26.0, 255.0, 150.0),
                (190.0, 225.0, 130.0),
                (282.0, 235.0, 140.0),
            ])
        else:
            h, s, v = random.choice([
                (45.0, 230.0, 255.0),
                (198.0, 220.0, 255.0),
                (352.0, 235.0, 255.0),
                (280.0, 220.0, 255.0),
                (212.0, 235.0, 255.0),
                (45.0, 245.0, 255.0),
                (185.0, 160.0, 255.0),
                (280.0, 235.0, 255.0),
            ])
        return QColor.fromHsv(int(h), int(s), int(v)).name()

    def update_icon(self, color: str = None):
        if not self.svg_xml:
            return
        if color is None:
            if (
                self is getattr(self.main_window, "toggle_chat_btn", None)
                and getattr(self.main_window, "window_mode", "normal") == "extended"
            ):
                color = self.get_locked_color()
            elif (
                self is getattr(self.main_window, "game_mode_btn", None)
                and getattr(self.main_window, "is_game_mode", False)
            ):
                theme = getattr(self.main_window, "current_theme", "dark")
                color = "#c084fc" if theme == "dark" else "#7e22ce"
            else:
                color = self.get_default_color()

        if (
            self is getattr(self.main_window, "game_mode_btn", None)
            and getattr(self.main_window, "is_game_mode", False)
        ):
            theme = getattr(self.main_window, "current_theme", "dark")
            if theme == "dark":
                self.setStyleSheet(
                    "background-color: rgba(192, 132, 252, 0.25); "
                    "border: 1px solid rgba(192, 132, 252, 0.45); border-radius: 5px;"
                )
            else:
                self.setStyleSheet(
                    "background-color: rgba(126, 34, 206, 0.15); "
                    "border: 1px solid rgba(126, 34, 206, 0.35); border-radius: 5px;"
                )
        elif self is getattr(self.main_window, "game_mode_btn", None):
            self.setStyleSheet("")

        self.setIcon(render_svg_icon(self.svg_xml, color, self.icon_size))
        self.setIconSize(QSize(self.icon_size, self.icon_size))

    def trigger_denied_effect(self):
        """Эффект запрета: физическое покачивание (shake) и двойное алое мерцание."""
        if self._is_denied_animating:
            return
        self._is_denied_animating = True

        theme = getattr(self.main_window, "current_theme", "dark")
        red_col = "#ff3b30" if theme == "dark" else "#d32f2f"
        locked_col = self.get_locked_color()
        orig_pos = self.pos()

        steps = [
            (0, -3, red_col, "background-color: rgba(255, 59, 48, 0.28); border-radius: 6px;"),
            (70, 3, red_col, "background-color: rgba(255, 59, 48, 0.28); border-radius: 6px;"),
            (140, -2, locked_col, "background: transparent; border: none;"),
            (210, 2, red_col, "background-color: rgba(255, 59, 48, 0.32); border-radius: 6px;"),
            (290, 0, locked_col, "background: transparent; border: none;"),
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
        if (
            self is getattr(self.main_window, "toggle_chat_btn", None)
            and getattr(self.main_window, "window_mode", "normal") == "extended"
        ):
            self.setCursor(Qt.CursorShape.ForbiddenCursor)
            theme = getattr(self.main_window, "current_theme", "dark")
            col = "#e05555" if theme == "dark" else "#c62828"
            self.update_icon(col)
            super().enterEvent(event)
            return

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if (
            self is getattr(self.main_window, "game_mode_btn", None)
            and getattr(self.main_window, "is_game_mode", False)
        ):
            theme = getattr(self.main_window, "current_theme", "dark")
            color = "#e9d5ff" if theme == "dark" else "#6b21a8"
            self.update_icon(color)
            if theme == "dark":
                self.setStyleSheet(
                    "background-color: rgba(192, 132, 252, 0.38); "
                    "border: 1px solid rgba(192, 132, 252, 0.7); border-radius: 5px;"
                )
            else:
                self.setStyleSheet(
                    "background-color: rgba(126, 34, 206, 0.25); "
                    "border: 1px solid rgba(126, 34, 206, 0.55); border-radius: 5px;"
                )
            super().enterEvent(event)
            return

        color = self.get_random_emotion_color()
        self.update_icon(color)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if (
            self is getattr(self.main_window, "toggle_chat_btn", None)
            and getattr(self.main_window, "window_mode", "normal") == "extended"
        ):
            self.update_icon(self.get_locked_color())
            super().leaveEvent(event)
            return
        if (
            self is getattr(self.main_window, "game_mode_btn", None)
            and getattr(self.main_window, "is_game_mode", False)
        ):
            self.update_icon()
            super().leaveEvent(event)
            return

        self.update_icon()
        super().leaveEvent(event)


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
        self._transition_paused = False
        self._last_anim_mono = time.monotonic()
        self._paint_color = QColor()
        self._paint_brush = QBrush(Qt.BrushStyle.SolidPattern)
        self._paint_rect = QRectF()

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
            "weather_cloudy": (215.0, 60.0, 240.0),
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
            "weather_cloudy": (215.0, 120.0, 145.0),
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
            self.current_color_hue, self.current_color_sat, self.current_color_val = self.emotion_palette[
                self.target_emotion
            ]
        self.update()

    def set_framerate(self, fps: int):
        safe_fps = max(1, int(fps))
        self.target_fps = safe_fps
        self.speed_mult = 60.0 / safe_fps
        interval = max(1, round(1000.0 / safe_fps))
        self.timer.setInterval(interval)

    def set_transition_paused(self, paused: bool):
        self._transition_paused = bool(paused)
        if self._transition_paused:
            if self.timer.isActive():
                self.timer.stop()
        elif self.isVisible() and not self.timer.isActive():
            self._last_anim_mono = time.monotonic()
            interval = max(1, round(1000.0 / max(1, int(self.target_fps))))
            self.timer.start(interval)

    def showEvent(self, event):
        super().showEvent(event)
        self._last_anim_mono = time.monotonic()
        if not getattr(self, "_transition_paused", False) and not self.timer.isActive():
            interval = max(1, round(1000.0 / max(1, int(self.target_fps))))
            self.timer.start(interval)

    def hideEvent(self, event):
        super().hideEvent(event)
        if self.timer.isActive():
            self.timer.stop()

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
                "r": r_dist,
                "accum_angle": angle,
                "speed": speed,
                "x_start": x_start,
                "y_start_off": y_start_off,
                "p1_x_off": p1_x_off,
                "p1_y_off": p1_y_off,
                "p2_x_off": p2_x_off,
                "p2_y_off": p2_y_off,
                "delay": delay,
                "size": random.uniform(0.7, 2.0),
                "alpha": random.randint(140, 255),
            })

    def start_intro_animation(self, duration=3800):
        if hasattr(self, "intro_anim") and self.intro_anim.state() == QVariantAnimation.State.Running:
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
        if hasattr(self, "morph_anim") and self.morph_anim.state() == QVariantAnimation.State.Running:
            self.morph_anim.stop()
        self.intro_progress = 1.0
        self.morph_scale = start_scale
        self.morph_anim = QVariantAnimation(self)
        self.morph_anim.setDuration(duration)
        self.morph_anim.setStartValue(start_scale)
        self.morph_anim.setEndValue(1.0)
        self.morph_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.morph_anim.valueChanged.connect(lambda v: (setattr(self, "morph_scale", float(v)), self.update()))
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
        if not self.isVisible():
            return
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
        now_m = time.monotonic()
        dt = now_m - self._last_anim_mono
        self._last_anim_mono = now_m
        step_mult = min(3.0, max(0.05, dt * 60.0)) if dt > 0.0 else self.speed_mult

        self.pulse += 0.015 * step_mult
        self.beat_impulse += (self.target_impulse - self.beat_impulse) * min(1.0, 0.05 * step_mult)
        self.target_impulse *= math.pow(0.93, step_mult)
        self.sound_presence = max(0.0, self.sound_presence - 0.003 * step_mult)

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
            self.music_blend = min(1.0, self.music_blend + 0.012 * step_mult)

        self.boost += (target_boost - self.boost) * min(1.0, 0.08 * step_mult)
        effective_boost = (
            self.boost
            if (self.is_listening or self.is_processing)
            else max(self.boost, self.beat_impulse * 2.8)
        )

        self.music_flow_hue = (self.music_flow_hue + 0.20 * step_mult) % 360.0

        if self.is_listening:
            self.listening_hue = (self.listening_hue + 0.9 * step_mult) % 360.0
            target_h = self.listening_hue
            target_s = 230.0
            target_v = 135.0 if self.current_theme == "light" else 255.0
            color_rate = min(1.0, 0.08 * step_mult)
        elif getattr(self, "_ny_mode_until", 0.0) > 0:
            if now_m < self._ny_mode_until:
                blend = (math.sin(self.pulse * 2.2) + 1.0) * 0.5
                target_h = 42.0 + (190.0 - 42.0) * blend
                target_s = 220.0 if self.current_theme == "light" else 195.0
                target_v = 205.0 if self.current_theme == "light" else 255.0
                color_rate = min(1.0, 0.06 * step_mult)
            else:
                self._ny_mode_until = 0.0
                target_h, target_s, target_v = self.emotion_palette.get(
                    self.target_emotion, self.emotion_palette["neutral"]
                )
                color_rate = min(1.0, 0.03 * step_mult)
        elif self.target_emotion != "neutral":
            target_h, target_s, target_v = self.emotion_palette[self.target_emotion]
            color_rate = min(1.0, 0.045 * step_mult)
        elif self.is_processing:
            target_h = 36.0
            target_s = 210.0 if self.current_theme == "light" else 80.0
            target_v = 130.0 if self.current_theme == "light" else 255.0
            color_rate = min(1.0, 0.05 * step_mult)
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
            color_rate = min(1.0, 0.035 * step_mult)
        else:
            target_h, target_s, target_v = self.emotion_palette["neutral"]
            color_rate = min(1.0, 0.03 * step_mult)

        h_diff = (target_h - self.current_color_hue + 180.0) % 360.0 - 180.0
        self.current_color_hue = (self.current_color_hue + h_diff * color_rate) % 360.0
        self.current_color_sat += (target_s - self.current_color_sat) * color_rate
        self.current_color_val += (target_v - self.current_color_val) * color_rate

        angle_mult = (1.0 + effective_boost) * step_mult
        two_pi = math.pi * 2.0
        for p in self.particles:
            p["accum_angle"] = (p["accum_angle"] + p["speed"] * angle_mult) % two_pi

        self.update()

    def _get_bezier_pt(self, p0, p1, p2, p3, t):
        u = 1.0 - t
        tt = t * t
        uu = u * u
        return (
            uu * u * p0[0] + 3 * uu * t * p1[0] + 3 * u * tt * p2[0] + tt * t * p3[0],
            uu * u * p0[1] + 3 * uu * t * p1[1] + 3 * u * tt * p2[1] + tt * t * p3[1],
        )

    def paintEvent(self, event):
        t_val = self.intro_progress
        if t_val <= 0.001:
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
            int(max(0, min(255, self.current_color_val))),
        )

        painter.setPen(Qt.PenStyle.NoPen)

        if self.current_theme == "light":
            mic_glow = QRadialGradient(cx, cy, 112.0)
            mic_glow.setColorAt(0.0, QColor(255, 255, 255, int(115 * t_val)))
            mic_glow.setColorAt(0.45, QColor(255, 255, 255, int(75 * t_val)))
            mic_glow.setColorAt(0.75, QColor(250, 252, 255, int(30 * t_val)))
            mic_glow.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(QBrush(mic_glow))
            painter.drawEllipse(QPointF(cx, cy), 112.0, 112.0)

        paint_col = self._paint_color
        paint_brush = self._paint_brush
        paint_rect = self._paint_rect
        base_r, base_g, base_b = base_col.red(), base_col.green(), base_col.blue()
        is_light = self.current_theme == "light"
        rad_focus = -8.0 if self.is_processing else 0.0
        impulse_rad = active_impulse * 22.0
        impulse_sz = active_impulse * 1.8
        alpha_scale = 0.85 if self.boost < 0.6 and active_impulse < 0.01 else 1.0
        morph_scale = self.morph_scale
        half_pi = math.pi * 0.5
        cos_fn = math.cos
        sin_fn = math.sin
        draw_ellipse = painter.drawEllipse
        set_brush = painter.setBrush

        for p in self.particles:
            delay = p["delay"]
            if t_val < delay:
                continue

            local_t = min(1.0, (t_val - delay) / (1.0 - delay))
            cur_angle = p["accum_angle"]
            p_size = p["size"]
            target_rad = (
                p["r"] + rad_focus + (p_val if p_size > 1.2 else -p_val) + impulse_rad
            ) * morph_scale
            target_x = cx + cos_fn(cur_angle) * target_rad
            target_y = cy + sin_fn(cur_angle) * target_rad

            if local_t < 1.0:
                u = sin_fn(local_t * half_pi)
                p0 = (p["x_start"], cy + p["y_start_off"])
                p1 = (cx + p["p1_x_off"], cy + p["p1_y_off"])
                p2 = (cx + p["p2_x_off"], cy + p["p2_y_off"])
                p3 = (target_x, target_y)
                px, py = self._get_bezier_pt(p0, p1, p2, p3, u)
            else:
                px, py = target_x, target_y

            base_alpha = p["alpha"] * alpha_scale
            if is_light:
                alpha = int(min(255.0, base_alpha * 1.35 * min(1.0, local_t * 2.0)))
                sz = p_size * 1.45 + impulse_sz
            else:
                alpha = int(base_alpha * min(1.0, local_t * 1.8))
                sz = p_size + impulse_sz

            paint_col.setRgb(base_r, base_g, base_b, alpha)
            paint_brush.setColor(paint_col)
            set_brush(paint_brush)
            half_sz = sz * 0.5
            paint_rect.setRect(px - half_sz, py - half_sz, sz, sz)
            draw_ellipse(paint_rect)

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
                "r": r_dist,
                "accum_angle": angle,
                "speed": speed,
                "x_start": x_start,
                "y_start_off": y_start_off,
                "p1_x_off": p1_x_off,
                "p1_y_off": p1_y_off,
                "p2_x_off": p2_x_off,
                "p2_y_off": p2_y_off,
                "delay": delay,
                "size": random.uniform(0.5, 1.2),
                "alpha": random.randint(140, 255),
            })

    def paintEvent(self, event):
        t_val = self.intro_progress
        if t_val <= 0.001:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        orb_center = self.get_orb_center()
        cx = orb_center.x()
        cy = orb_center.y()

        painter.setPen(Qt.PenStyle.NoPen)

        if self.current_theme == "light":
            mini_glow = QRadialGradient(cx, cy, 18.0)
            mini_glow.setColorAt(0.0, QColor(255, 255, 255, int(115 * t_val)))
            mini_glow.setColorAt(0.55, QColor(255, 255, 255, int(55 * t_val)))
            mini_glow.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(QBrush(mini_glow))
            painter.drawEllipse(QPointF(cx, cy), 18.0, 18.0)

        p_val = math.sin(self.pulse * (2.5 if self.is_speaking else 1.0)) * (0.8 if self.is_speaking else 0.4)
        active_impulse = self.beat_impulse

        base_col = QColor.fromHsv(
            int(self.current_color_hue) % 360,
            int(max(0, min(255, self.current_color_sat))),
            int(max(0, min(255, self.current_color_val))),
        )

        for p in self.particles:
            if t_val < p["delay"]:
                continue

            local_t = min(1.0, (t_val - p["delay"]) / (1.0 - p["delay"]))
            u = math.sin(local_t * (math.pi / 2))

            cur_angle = p["accum_angle"]
            rad_focus = -3.0 if getattr(self, "is_processing", False) else 0.0
            target_rad = p["r"] + rad_focus + p_val + (active_impulse * 5.0)
            target_x = cx + math.cos(cur_angle) * target_rad
            target_y = cy + math.sin(cur_angle) * target_rad

            if u < 1.0:
                p0 = (p["x_start"], cy + p["y_start_off"])
                p1 = (cx + p["p1_x_off"], cy + p["p1_y_off"])
                p2 = (cx + p["p2_x_off"], cy + p["p2_y_off"])
                p3 = (target_x, target_y)
                px, py = self._get_bezier_pt(p0, p1, p2, p3, u)
            else:
                px, py = target_x, target_y

            col = QColor(base_col)
            base_alpha = p["alpha"] * (0.85 if self.boost < 0.6 and active_impulse < 0.01 else 1.0)
            if self.current_theme == "light":
                alpha = int(min(255, base_alpha * 1.35 * min(1.0, local_t * 2.0)))
            else:
                alpha = int(base_alpha * min(1.0, local_t * 1.8))
            col.setAlpha(alpha)

            painter.setBrush(QBrush(col))
            base_sz = p["size"] * 1.35 if self.current_theme == "light" else p["size"]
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
        is_light = self.current_theme == "light"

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
            int(min(255, (base_col.alpha() + accent_peak.alpha()) * 0.6)),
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
    _batch_append_signal = pyqtSignal(list)

    def __init__(
        self,
        font_family: str = "Arial",
        chat_font_family: str = None,
        theme: str = "dark",
        parent=None,
    ):
        super().__init__(parent)
        self._wheel_step_mult = 0.45
        self._friction = 0.92
        self._max_velocity = 5.5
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
        self.feed_widget.setMinimumWidth(0)
        self.feed_widget.setStyleSheet("background: transparent;")
        self._feed_outer_layout = QVBoxLayout(self.feed_widget)
        self._feed_outer_layout.setContentsMargins(0, 0, 0, 0)
        self._feed_outer_layout.setSpacing(0)

        self._messages_container = QWidget(self.feed_widget)
        self._messages_container.setMinimumWidth(0)
        self._messages_container.setStyleSheet("background: transparent;")
        self.feed_layout = QVBoxLayout(self._messages_container)
        self.feed_layout.setContentsMargins(2, 4, 6, 8)
        self.feed_layout.setSpacing(10)

        self._feed_outer_layout.addWidget(self._messages_container)
        self._feed_outer_layout.addStretch(1)
        self.setWidget(self.feed_widget)

        self._scroll_bottom_timer = QTimer(self)
        self._scroll_bottom_timer.setSingleShot(True)
        self._scroll_bottom_timer.setInterval(35)
        self._scroll_bottom_timer.timeout.connect(lambda: self.smooth_scroll_to_bottom(force=True))

        self._pending_batch_items: list[str] = []
        self._cached_batch_user_name: str | None = None
        self._suppress_batch_scroll = False
        self._batch_timer = QTimer(self)
        self._batch_timer.setInterval(16)
        self._batch_timer.timeout.connect(self._drain_batch_chunk)

        self._append_signal.connect(self._append_on_gui_thread)
        self._batch_append_signal.connect(self._enqueue_batch_on_gui_thread)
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
        self.feed_layout.invalidate()
        self._messages_container.updateGeometry()
        self.feed_widget.updateGeometry()
        if self._entries:
            self._auto_stick_bottom = True
            self.user_scrolled_up = False
            self._schedule_scroll_bottom()

    def _get_user_name(self) -> str:
        cached = getattr(self, "_cached_batch_user_name", None)
        if cached:
            return cached
        try:
            cfg = load_config()
            return sanitize_user_name(cfg.get("user_name", ""), default="Вы")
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
        if getattr(self, "_suppress_batch_scroll", False):
            return
        self._auto_stick_bottom = True
        self.user_scrolled_up = False
        self._scroll_bottom_timer.start()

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
            parent=self._messages_container,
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
            parent=self._messages_container,
        )
        self._active_stream = stream_w if animate else None
        self.feed_layout.addWidget(stream_w)
        self._entries.append(disp)
        self._schedule_scroll_bottom()

    def stream_message(self, text: str, emotion: str = None):
        self.add_akira_message(text, emotion=emotion, animate=True)

    def append_batch(self, raw_items: list[str]):
        cleaned = [str(item) for item in (raw_items or []) if item and str(item).strip()]
        if not cleaned:
            return
        if QThread.currentThread() != self.thread():
            self._batch_append_signal.emit(cleaned)
            return
        self._enqueue_batch_on_gui_thread(cleaned)

    def _enqueue_batch_on_gui_thread(self, raw_items: list):
        if not raw_items:
            return
        self._pending_batch_items.extend(str(x) for x in raw_items if x and str(x).strip())
        if not self._pending_batch_items:
            return
        if self._cached_batch_user_name is None:
            self._cached_batch_user_name = self._get_user_name()
        if not self._batch_timer.isActive():
            self._drain_batch_chunk()
            if self._pending_batch_items:
                self._batch_timer.start()

    def _drain_batch_chunk(self):
        if not self._pending_batch_items:
            self._batch_timer.stop()
            self._cached_batch_user_name = None
            return
        chunk = self._pending_batch_items[:2]
        del self._pending_batch_items[:2]
        self._suppress_batch_scroll = True
        self.feed_widget.setUpdatesEnabled(False)
        try:
            for item in chunk:
                self._append_on_gui_thread(item)
        finally:
            self.feed_widget.setUpdatesEnabled(True)
            self._suppress_batch_scroll = False
        if not self._pending_batch_items:
            self._batch_timer.stop()
            self._cached_batch_user_name = None
            self._schedule_scroll_bottom()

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
        self._pending_batch_items.clear()
        self._batch_timer.stop()
        self._cached_batch_user_name = None
        self.finish_active_stream()
        self._entries.clear()
        while self.feed_layout.count():
            item = self.feed_layout.takeAt(0)
            w = item.widget() if item else None
            if w:
                w.deleteLater()


class CompactModelChipButton(QPushButton):
    def __init__(self, parent=None):
        super().__init__("Hikari", parent)
        self.setObjectName("ChatModelSwitchBtn")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(24)
        self.setFlat(True)
        self.setStyleSheet("QPushButton#ChatModelSwitchBtn { background: transparent; border: none; padding: 0px; }")
        self._slot = "hikari"
        self._theme = "dark"
        self._hovered = False
        self._hover_t = 0.0
        self._font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        self._font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(150)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_step)
        self._sync_width()

    def _on_hover_step(self, val):
        self._hover_t = float(val)
        self.update()

    def _animate_hover(self, active: bool):
        target = 1.0 if active else 0.0
        if abs(self._hover_t - target) < 0.01:
            self._hover_t = target
            self.update()
            return
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_t)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()

    def set_chip_font(self, font_family: str):
        self._font = QFont(font_family, 9, QFont.Weight.DemiBold)
        self._font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self._sync_width()

    def set_slot(self, slot: str):
        key = str(slot or "").strip().lower()
        self._slot = "kasumi" if key == "kasumi" else "hikari"
        label = "Kasumi" if self._slot == "kasumi" else "Hikari"
        self.setText(label)
        self._sync_width()
        self.update()

    def set_theme(self, theme: str):
        self._theme = "light" if str(theme or "").lower() == "light" else "dark"
        self.update()

    def _sync_width(self):
        fm = QFontMetrics(self._font)
        w = max(56, min(80, fm.horizontalAdvance(self.text() or "Kaze") + 26))
        self.setFixedWidth(w)

    def _accent_color(self) -> QColor:
        from gui.widgets.floating_model_lens import DEFAULT_SLOT_META, SLOT_VISUAL_META

        meta = SLOT_VISUAL_META.get(self._slot, DEFAULT_SLOT_META)
        key = "light_accent" if self._theme == "light" else "dark_accent"
        return QColor(meta[key])

    def enterEvent(self, event):
        self._hovered = True
        self._animate_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._animate_hover(False)
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        is_light = self._theme == "light"
        accent = self._accent_color()
        hov = self._hover_t

        rect = QRectF(0.75, 0.75, float(self.width()) - 1.5, float(self.height()) - 1.5)
        radius = rect.height() * 0.5
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        base_bg = (
            QColor(15, 23, 42, int(12 + 12 * hov))
            if is_light
            else QColor(255, 255, 255, int(10 + 14 * hov))
        )
        painter.fillPath(path, base_bg)

        if hov > 0.01:
            tint = QColor(accent)
            tint.setAlpha(int((26 if is_light else 38) * hov))
            painter.fillPath(path, tint)

        border_col = QColor(accent)
        border_col.setAlpha(int((85 if is_light else 95) + (140 if is_light else 135) * hov))
        painter.setPen(QPen(border_col, 1.05 + 0.3 * hov))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        dot_r = 2.8 + 0.5 * hov
        dot_center = QPointF(11.0, rect.center().y())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(dot_center, dot_r, dot_r)

        painter.setFont(self._font)
        txt_col = QColor("#0f172a") if is_light else (QColor("#ffffff") if hov > 0.4 else QColor("#e5dfd0"))
        painter.setPen(txt_col)
        text_rect = QRectF(19.0, 0.0, float(self.width()) - 25.0, float(self.height()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.text())
        painter.end()


class ChatFrame(QFrame):
    chat_model_changed = pyqtSignal(str)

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
        "Давай сотворим что-то крутое...",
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
            "weather_cloudy": (215.0, 60.0, 220.0),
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
            "weather_cloudy": (215.0, 90.0, 85.0),
        }

        self.emotion_palette = self.dark_palette
        self.target_emotion = "neutral"
        self.cur_h, self.cur_s, self.cur_v = self.emotion_palette["neutral"]
        self.target_h, self.target_s, self.target_v = self.emotion_palette["neutral"]

        self.reset_emotion_timer = QTimer(self)
        self.reset_emotion_timer.setSingleShot(True)
        self.reset_emotion_timer.timeout.connect(self._reset_to_neutral)

        self.content_widget = QWidget(self)
        self.content_widget.setFixedHeight(244)
        self.content_widget.setStyleSheet("background: transparent;")

        self.content_opacity_effect = QGraphicsOpacityEffect(self.content_widget)
        self.content_opacity_effect.setOpacity(1.0)
        self.content_opacity_effect.setEnabled(False)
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

        self.input_container = QFrame()
        self.input_container.setObjectName("ChatComposerDock")
        self.input_container.setFixedHeight(38)
        input_layout = QHBoxLayout(self.input_container)
        input_layout.setContentsMargins(5, 4, 5, 4)
        input_layout.setSpacing(4)

        self.attach_button = QPushButton()
        self.attach_button.setObjectName("ChatComposerAttachBtn")
        self.attach_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.attach_button.setFixedSize(28, 28)
        self.attach_button.clicked.connect(self.select_file)
        input_layout.addWidget(self.attach_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.input_field = QLineEdit()
        self.input_field.setObjectName("ChatComposerInput")
        self.input_field.setFixedHeight(30)
        self.randomize_placeholder()
        input_layout.addWidget(self.input_field, 1, Qt.AlignmentFlag.AlignVCenter)

        self._active_chat_model = "hikari"
        self._last_hover_emotion = ""
        self._hover_emotion_key = "happy"
        self.model_switch_btn = CompactModelChipButton(self.input_container)
        self.model_switch_btn.clicked.connect(self._toggle_chat_model)
        self.model_switch_btn.hide()
        input_layout.addWidget(self.model_switch_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.send_button = QPushButton()
        self.send_button.setObjectName("ChatComposerSendBtn")
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.setFixedSize(28, 28)
        input_layout.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignVCenter)

        layout.addWidget(self.input_container, 0)

        self.update_icons()
        self.refresh_model_selector()

    def set_content_opacity(self, opacity: float):
        clamped = max(0.0, min(1.0, float(opacity)))
        self.content_opacity_effect.setOpacity(clamped)
        self.content_opacity_effect.setEnabled(clamped < 0.999)
        self.content_widget.setVisible(clamped > 0.01)

    def set_border_opacity(self, opacity: float):
        self.border_opacity = max(0.0, min(1.0, opacity))
        self.update()

    def _style_composer_dock(self):
        is_light = str(self.current_theme or "").lower() == "light"
        if is_light:
            dock_bg = "rgba(255, 255, 255, 0.90)"
            dock_border = "rgba(15, 23, 42, 0.16)"
            input_fg = "#0f172a"
            attach_hover = "rgba(15, 23, 42, 0.08)"
            send_bg = "#0f172a"
            send_hover = "#1e293b"
        else:
            dock_bg = "rgba(18, 20, 26, 0.88)"
            dock_border = "rgba(222, 215, 196, 0.24)"
            input_fg = "#f4f1ea"
            attach_hover = "rgba(222, 215, 196, 0.12)"
            send_bg = "#ded7c4"
            send_hover = "#efe9d8"

        self.input_container.setStyleSheet(
            f"QFrame#ChatComposerDock {{ "
            f"background: {dock_bg}; border: 1px solid {dock_border}; border-radius: 19px; }}"
            f"QLineEdit#ChatComposerInput {{ "
            f"background: transparent; border: none; color: {input_fg}; padding: 0px 4px; font-size: 13px; }}"
            f"QPushButton#ChatComposerAttachBtn {{ "
            f"background: transparent; border: none; border-radius: 14px; padding: 0px; }}"
            f"QPushButton#ChatComposerAttachBtn:hover {{ background: {attach_hover}; }}"
            f"QPushButton#ChatComposerSendBtn {{ "
            f"background: {send_bg}; border: none; border-radius: 14px; padding: 0px; }}"
            f"QPushButton#ChatComposerSendBtn:hover {{ background: {send_hover}; }}"
            f"QPushButton#ChatComposerSendBtn:disabled {{ opacity: 0.45; }}"
        )

    def update_icons(self):
        is_light = str(self.current_theme or "").lower() == "light"
        attach_color = "#334155" if is_light else "#cfc8b6"
        send_color = "#ffffff" if is_light else "#111318"
        self.attach_button.setText("")
        self.attach_button.setIcon(render_svg_icon(SVG_PAPERCLIP, attach_color, 15))
        self.attach_button.setIconSize(QSize(15, 15))

        self.send_button.setText("")
        self.send_button.setIcon(render_svg_icon(SVG_SEND, send_color, 14))
        self.send_button.setIconSize(QSize(14, 14))
        self._style_composer_dock()
        self._style_model_switch_btn()

    def _style_model_switch_btn(self):
        if hasattr(self, "model_switch_btn") and hasattr(self.model_switch_btn, "set_theme"):
            self.model_switch_btn.set_theme(self.current_theme)

    def _update_model_switch_label(self):
        if not hasattr(self, "model_switch_btn"):
            return
        is_kasumi = self._active_chat_model == "kasumi"
        label = "Kasumi" if is_kasumi else "Hikari"
        other = "Hikari" if is_kasumi else "Kasumi"
        if hasattr(self.model_switch_btn, "set_slot"):
            self.model_switch_btn.set_slot(self._active_chat_model)
        else:
            self.model_switch_btn.setText(label)
        self.model_switch_btn.setToolTip(f"Модель чата: {label} (нажми для переключения на {other})")

    def refresh_model_selector(self) -> str:
        cfg = load_config()
        has_giga = bool(get_api_key("gigachat", cfg=cfg))
        has_routerai = bool(
            get_api_key("routerai", cfg=cfg)
            or get_api_key("openrouter", cfg=cfg)
        )
        saved = str(cfg.get("chat_model", "hikari")).strip().lower()
        if has_giga and has_routerai:
            self._active_chat_model = "kasumi" if saved == "kasumi" else "hikari"
            self._update_model_switch_label()
            self.model_switch_btn.show()
        elif has_routerai:
            self._active_chat_model = "kasumi"
            self.model_switch_btn.hide()
        else:
            self._active_chat_model = "hikari"
            self.model_switch_btn.hide()
        return self._active_chat_model

    def get_selected_chat_model(self) -> str:
        return getattr(self, "_active_chat_model", "hikari")

    def _toggle_chat_model(self):
        new_model = "hikari" if self._active_chat_model == "kasumi" else "kasumi"
        self._active_chat_model = new_model
        self._update_model_switch_label()
        self.chat_model_changed.emit(new_model)

        def _persist_chat_model(selected: str):
            try:
                cfg = load_config()
                cfg["chat_model"] = selected
                save_config(cfg)
            except Exception as e:
                logger.debug("Chat model save skipped: %s", e)

        import threading
        threading.Thread(target=_persist_chat_model, args=(new_model,), daemon=True).start()

    def set_fonts(self, font_family: str, chat_font_family: str = None):
        if hasattr(self, "model_switch_btn") and hasattr(self.model_switch_btn, "set_chip_font"):
            self.model_switch_btn.set_chip_font(font_family)
        if hasattr(self, "chat_history"):
            self.chat_history.set_fonts(font_family, chat_font_family)
        if hasattr(self, "thinking_label") and font_family:
            self.thinking_label.setFont(QFont(font_family, 9))
        if hasattr(self, "model_switch_btn") and font_family:
            self.model_switch_btn.setFont(QFont(font_family, 9))

    def set_theme(self, theme: str):
        self.current_theme = theme
        if hasattr(self, "chat_history"):
            self.chat_history.set_theme(theme)
        if hasattr(self, "thinking_label"):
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
        if hasattr(self, "chat_history"):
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
        if hasattr(self, "theme_overlay"):
            self.theme_overlay.setGeometry(self.rect())
        w = self.width()
        self.content_widget.setGeometry(0, 0, w, 244)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "timer") and not self.timer.isActive():
            safe_fps = max(1, int(getattr(self, "target_fps", 144)))
            self.timer.start(max(1, round(1000.0 / safe_fps)))

    def set_framerate(self, fps: int):
        safe_fps = max(1, int(fps))
        self.target_fps = safe_fps
        self.speed_mult = 60.0 / safe_fps
        self.timer.setInterval(max(1, round(1000.0 / safe_fps)))

    def hideEvent(self, event):
        super().hideEvent(event)
        if hasattr(self, "timer") and self.timer.isActive():
            self.timer.stop()

    def mousePressEvent(self, event):
        event.accept()

    THINKING_PHRASES = [
        "Варю мысли под синтвейв...",
        "Перебираю полочки в памяти...",
        "Секунду, поправляю прядь и собираюсь с мыслями...",
        "Строю дерево вероятностей...",
        "Ищу красивое решение без костылей...",
        "Разгоняю кулеры ради ответа...",
        "Проверяю гипотезы в фоновом потоке...",
        "Вчитываюсь в суть вопроса...",
        "Пересобираю логику на лету...",
    ]

    THINKING_FILE_PHRASES = [
        "Сканирую прикрепленный документ...",
        "Вчитываюсь в строки файла...",
        "Разбираю структуру данных...",
        "Выделяю главное из документа...",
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

        if hasattr(self, "thinking_anim"):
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
        pool = getattr(self, "_current_thinking_pool", self.THINKING_PHRASES)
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
        if hasattr(self, "thinking_anim"):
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
        cw_mod = sys.modules.get("gui.windows.chat_window")
        dialog_fn = (
            getattr(cw_mod, "open_file_dialog", open_file_dialog)
            if cw_mod is not None
            else open_file_dialog
        )
        from core.nlp.generative.document_parser import build_supported_file_dialog_filter
        path = dialog_fn(
            self,
            "Выберите файл для Акиры",
            "",
            build_supported_file_dialog_filter(include_images_group=True),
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
        if hasattr(self, "thinking_label") and self.thinking_label.isVisible():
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
            diag = math.hypot(w, 244) / 2.0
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
            else:
                c_bright = QColor.fromHsv(h_val, s_val, v_val, int(230 * op))
                c_mid = QColor.fromHsv(h_val, min(255, s_val + 20), max(20, int(v_val * 0.55)), int(140 * op))
                c_dark = QColor.fromHsv(h_val, min(255, s_val + 40), max(10, int(v_val * 0.22)), int(50 * op))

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
        self._bg_fps = 60
        self._last_bg_mono = time.monotonic()
        self._paint_color = QColor()
        self._paint_brush = QBrush(Qt.BrushStyle.SolidPattern)
        self._paint_rect = QRectF()
        self._transition_paused = False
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
            "light": ["#111318", "#171a22", "#1f242e", "#282f3c", "#0d0e13", "#1b1f28", "#222733"],
        }
        self._dust_rgb_palettes = {
            k: [(c.red(), c.green(), c.blue()) for c in (QColor(h) for h in vals)]
            for k, vals in self.dust_palettes.items()
        }

        self.stars = []
        for _ in range(int(star_count)):
            self.stars.append({
                "offset_right": random.uniform(10, 870),
                "ry": random.uniform(0.01, 0.99),
                "size": random.uniform(0.6, 1.3),
                "phase": random.uniform(0, math.pi * 2),
                "speed": random.uniform(0.015, 0.035),
            })

        self.dust_cloud = []
        for _ in range(int(dust_count)):
            curve = random.choice([0, 0, 0, 1, 1, 2])
            spread = random.gauss(0, 12) if random.random() < 0.7 else random.gauss(0, 26)
            t_param = random.uniform(0.0, 1.0)
            u_param = 1.0 - t_param
            uu_param = u_param * u_param
            tt_param = t_param * t_param
            self.dust_cloud.append({
                "curve_idx": curve,
                "t": t_param,
                "w0": uu_param * u_param,
                "w1": 3.0 * uu_param * t_param,
                "w2": 3.0 * u_param * tt_param,
                "w3": tt_param * t_param,
                "offset_x": random.gauss(0, 14),
                "offset_y": spread,
                "size": random.uniform(0.6, 1.6),
                "palette_idx": random.randint(0, len(self.dust_palettes["dark"]) - 1),
                "alpha": random.randint(35, 200),
                "twinkle_speed": random.uniform(0.02, 0.06),
                "twinkle_phase": random.uniform(0, math.pi * 2),
            })

    def set_reveal_width(self, width: int | None, anchor_right: bool = True):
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

    def set_transition_paused(self, paused: bool):
        self._transition_paused = bool(paused)
        if self._transition_paused:
            if hasattr(self, "timer") and self.timer.isActive():
                self.timer.stop()
        elif self.isVisible() and hasattr(self, "timer") and not self.timer.isActive():
            self._last_bg_mono = time.monotonic()
            fps = max(1, min(60, int(getattr(self, "_bg_fps", 60))))
            self.timer.start(max(1, round(1000.0 / fps)))

    def showEvent(self, event):
        super().showEvent(event)
        self._last_bg_mono = time.monotonic()
        if not getattr(self, "_transition_paused", False) and hasattr(self, "timer") and not self.timer.isActive():
            fps = max(1, min(60, int(getattr(self, "_bg_fps", 60))))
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
        safe_fps = max(1, min(60, int(fps)))
        self._bg_fps = safe_fps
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
        main_col = QColor(random.choice(palette))
        accent_col = QColor(random.choice(palette))
        sparks = []
        count = 24
        for idx in range(count):
            angle = (2.0 * math.pi * idx / count) + random.uniform(-0.14, 0.14)
            speed = random.uniform(1.3, 3.8)
            sparks.append({
                "x": cx,
                "y": cy,
                "px": cx,
                "py": cy,
                "vx": math.cos(angle) * speed,
                "vy": math.sin(angle) * speed,
                "life": 1.0,
                "decay": random.uniform(0.013, 0.023),
                "size": random.uniform(1.7, 3.1),
                "twinkle": random.uniform(0.0, math.tau),
                "qcolor": QColor(main_col if idx % 2 == 0 else accent_col),
            })
        self._ny_fireworks.append({
            "cx": cx,
            "cy": cy,
            "flash": 1.0,
            "color": QColor(main_col),
            "sparks": sparks,
        })

    def start_new_year_effect(self, duration_sec: float = 22.0):
        now_m = time.monotonic()
        self._ny_active = True
        self._ny_start_time = now_m
        self._ny_end_time = now_m + max(4.0, float(duration_sec))
        self._ny_bursts_left = 5
        self._ny_next_burst_time = now_m + 1.15
        self._ny_fireworks.clear()
        self._ny_snowflakes.clear()
        self._last_bg_mono = now_m
        if hasattr(self, "timer"):
            self.timer.setTimerType(Qt.TimerType.PreciseTimer)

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
        if hasattr(self, "timer"):
            self.timer.setTimerType(Qt.TimerType.CoarseTimer)
        self.update()

    def animate_bg(self):
        now_m = time.monotonic()
        dt = now_m - self._last_bg_mono
        self._last_bg_mono = now_m
        max_step = 1.6 if self._ny_active else 3.0
        step_mult = min(max_step, max(0.05, dt * 60.0)) if dt > 0.0 else self.speed_mult

        self.wave_phase += 0.005 * step_mult
        for star in self.stars:
            star["phase"] += star["speed"] * step_mult
        for d in self.dust_cloud:
            d["twinkle_phase"] += d["twinkle_speed"] * step_mult

        if self._ny_active:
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
                fl["phase"] += fl["sway_speed"] * step_mult
                fl["y"] += fl["vy"] * step_mult
                fl["x"] += math.sin(fl["phase"]) * 0.45 * step_mult
                if fl["y"] > vh + 8:
                    if fading_out:
                        continue
                    fl["y"] = -6.0
                    fl["x"] = vr.x() + random.uniform(8, vw - 8)
                alive_flakes.append(fl)
            self._ny_snowflakes = alive_flakes

            alive_bursts = []
            drag_factor = math.pow(0.972, step_mult)
            for burst in self._ny_fireworks:
                burst["flash"] = max(0.0, burst["flash"] - 0.055 * step_mult)
                alive_sparks = []
                for sp in burst["sparks"]:
                    sp["px"] = sp["x"]
                    sp["py"] = sp["y"]
                    sp["x"] += sp["vx"] * step_mult
                    sp["y"] += sp["vy"] * step_mult
                    sp["vx"] *= drag_factor
                    sp["vy"] = sp["vy"] * drag_factor + 0.034 * step_mult
                    sp["life"] -= sp["decay"] * step_mult
                    sp["twinkle"] += 0.28 * step_mult
                    if sp["life"] > 0.02:
                        alive_sparks.append(sp)
                if alive_sparks or burst["flash"] > 0.02:
                    burst["sparks"] = alive_sparks
                    alive_bursts.append(burst)
            self._ny_fireworks = alive_bursts

            if now_m >= self._ny_end_time and not self._ny_fireworks:
                self._ny_active = False
                self._ny_snowflakes.clear()
                if hasattr(self, "timer"):
                    self.timer.setTimerType(Qt.TimerType.CoarseTimer)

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
                (vr_x + vr_w + 80, vr_h * 0.18),
            ),
            (
                (vr_x + vr_w * 0.15, vr_h + 80),
                (vr_x + vr_w * 0.48 - shift2, vr_h * 0.52 + shift1),
                (vr_x + vr_w * 0.78 + shift1, vr_h * 0.78 - shift2),
                (vr_x + vr_w + 80, vr_h * 0.42),
            ),
            (
                (vr_x + vr_w * 0.32, vr_h + 80),
                (vr_x + vr_w * 0.62 + shift1, vr_h * 0.65 - shift2),
                (vr_x + vr_w * 0.88 - shift1, vr_h * 0.86 + shift2),
                (vr_x + vr_w + 80, vr_h * 0.68),
            ),
        ]

        right_edge = vr_x + vr_w
        paint_col = self._paint_color
        paint_brush = self._paint_brush
        paint_rect = self._paint_rect
        sin_fn = math.sin
        set_brush = painter.setBrush
        draw_ellipse = painter.drawEllipse
        is_light = self.current_theme == "light"
        star_r, star_g, star_b = (17, 19, 24) if is_light else (222, 215, 196)
        star_base = 25.0 if is_light else 20.0
        star_span = 130.0 if is_light else 210.0

        painter.setPen(Qt.PenStyle.NoPen)
        for star in self.stars:
            sx = right_edge - star["offset_right"]
            if sx < vr_x:
                continue
            sy = star["ry"] * vr_h
            twinkle = (sin_fn(star["phase"]) + 1.0) * 0.5
            sz = star["size"]
            alpha = int(star_base + twinkle * star_span)
            paint_col.setRgb(star_r, star_g, star_b, alpha)
            paint_brush.setColor(paint_col)
            set_brush(paint_brush)
            paint_rect.setRect(sx - sz, sy - sz, sz * 2.0, sz * 2.0)
            draw_ellipse(paint_rect)

        rgb_palette = self._dust_rgb_palettes.get(self.current_theme, self._dust_rgb_palettes["dark"])
        palette_len = len(rgb_palette)
        curve_coords = tuple(
            (p0[0], p0[1], p1[0], p1[1], p2[0], p2[1], p3[0], p3[1])
            for p0, p1, p2, p3 in curves
        )
        min_x = vr_x - 4.0
        max_x = right_edge + 4.0
        max_y = vr_h + 4.0

        for d in self.dust_cloud:
            p0x, p0y, p1x, p1y, p2x, p2y, p3x, p3y = curve_coords[d["curve_idx"]]
            w0 = d["w0"]
            w1 = d["w1"]
            w2 = d["w2"]
            w3 = d["w3"]
            px = w0 * p0x + w1 * p1x + w2 * p2x + w3 * p3x + d["offset_x"]
            if px < min_x or px > max_x:
                continue
            py = w0 * p0y + w1 * p1y + w2 * p2y + w3 * p3y + d["offset_y"]
            if py < -4.0 or py > max_y:
                continue

            twinkle = (sin_fn(d["twinkle_phase"]) + 1.0) * 0.5
            alpha = int(d["alpha"] * (0.5 + 0.5 * twinkle))

            r, g, b = rgb_palette[d["palette_idx"] % palette_len]
            paint_col.setRgb(r, g, b, alpha)
            paint_brush.setColor(paint_col)
            set_brush(paint_brush)

            sz = d["size"]
            half_sz = sz * 0.5
            paint_rect.setRect(px - half_sz, py - half_sz, sz, sz)
            draw_ellipse(paint_rect)

        if self._ny_active:
            now_m = time.monotonic()
            fade_mult = 1.0
            if now_m > (self._ny_end_time - 2.5):
                fade_mult = max(0.0, min(1.0, (self._ny_end_time - now_m) / 2.5))

            snow_r, snow_g, snow_b = (96, 165, 250) if is_light else (240, 249, 255)
            for fl in self._ny_snowflakes:
                if fl["x"] < vr_x - 8 or fl["x"] > vr_x + vr_w + 8:
                    continue
                alpha = int(fl["alpha"] * fade_mult)
                if alpha <= 2:
                    continue
                r = fl["size"] * 0.5
                if r >= 1.3:
                    paint_col.setRgb(snow_r, snow_g, snow_b, int(alpha * 0.32))
                    paint_brush.setColor(paint_col)
                    set_brush(paint_brush)
                    draw_ellipse(QPointF(fl["x"], fl["y"]), r * 1.8, r * 1.8)
                paint_col.setRgb(snow_r, snow_g, snow_b, alpha)
                paint_brush.setColor(paint_col)
                set_brush(paint_brush)
                draw_ellipse(QPointF(fl["x"], fl["y"]), r, r)

            tail_pen = QPen()
            tail_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            for burst in self._ny_fireworks:
                flash = burst["flash"]
                if flash > 0.02:
                    bc = burst["color"]
                    bloom_r = 22.0 + (1.0 - flash) * 44.0
                    bloom = QRadialGradient(QPointF(burst["cx"], burst["cy"]), bloom_r)
                    b_in = QColor(bc)
                    b_in.setAlpha(int((110 if is_light else 135) * flash * fade_mult))
                    b_out = QColor(bc)
                    b_out.setAlpha(0)
                    bloom.setColorAt(0.0, b_in)
                    bloom.setColorAt(1.0, b_out)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(bloom)
                    draw_ellipse(QPointF(burst["cx"], burst["cy"]), bloom_r, bloom_r)

                for sp in burst["sparks"]:
                    if sp["x"] < vr_x - 8 or sp["x"] > vr_x + vr_w + 8:
                        continue
                    life = sp["life"]
                    shimmer = 1.0 if life > 0.45 else (0.55 + 0.45 * math.sin(sp["twinkle"]))
                    base_alpha = int(max(0, min(255, 250 * life * shimmer * fade_mult)))
                    if base_alpha <= 2:
                        continue
                    sp_col = sp["qcolor"]
                    tail_x = sp["x"] - (sp["x"] - sp["px"]) * 2.8
                    tail_y = sp["y"] - (sp["y"] - sp["py"]) * 2.8
                    sp_col.setAlpha(int(base_alpha * 0.52))
                    tail_pen.setColor(sp_col)
                    tail_pen.setWidthF(max(0.8, sp["size"] * 0.48 * life))
                    painter.setPen(tail_pen)
                    painter.drawLine(QPointF(tail_x, tail_y), QPointF(sp["x"], sp["y"]))

                    sp_col.setAlpha(base_alpha)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(sp_col)
                    r_s = sp["size"] * (0.45 + 0.55 * life) * 0.5
                    draw_ellipse(QPointF(sp["x"], sp["y"]), r_s, r_s)

        glass_pen = QPen(
            QColor(255, 255, 255, 140) if self.current_theme == "light" else QColor(222, 215, 196, 35),
            1.0,
        )
        painter.setPen(glass_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(vr_x + 0.5, 0.5, max(1.0, vr_w - 1.0), vr_h - 1.0), 16, 16)


class CollapsibleToolbarGroup(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._collapsed = False
        self._buttons = []
        self._toggle_btn = None
        self._toggle_w = 28
        self._gap = 3
        self._extra_width = 0
        self._cur_w = 0
        self._bar_h = 28
        self.setFixedHeight(self._bar_h)
        self._clip = QWidget(self)
        self._clip.setFixedHeight(self._bar_h)
        self._inner = QWidget(self._clip)
        self._inner.setFixedHeight(self._bar_h)
        self._layout = QHBoxLayout(self._inner)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(3)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(280)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.valueChanged.connect(self._on_anim_step)
        self._anim.finished.connect(self._on_anim_finished)

    @staticmethod
    def _resolve_btn_width(btn) -> int:
        min_w = btn.minimumWidth()
        max_w = btn.maximumWidth()
        if min_w > 0 and min_w == max_w:
            return min_w
        w = btn.width()
        return max(28, w if w > 0 else 28)

    def set_toggle_button(self, btn):
        btn.setParent(self)
        self._toggle_btn = btn
        self._toggle_w = self._resolve_btn_width(btn)
        self._recalc_geometry()

    def add_button(self, btn):
        btn.setParent(self._inner)
        self._buttons.append(btn)
        self._layout.addWidget(btn)
        self._recalc_geometry()

    def _recalc_geometry(self) -> int:
        spacing = self._layout.spacing()
        if self._toggle_btn is not None:
            self._toggle_w = self._resolve_btn_width(self._toggle_btn)
        total = 0
        for idx, btn in enumerate(self._buttons):
            total += self._resolve_btn_width(btn)
            if idx > 0:
                total += spacing
        self._extra_width = total
        if self._inner.width() != total or self._inner.minimumWidth() != total:
            self._inner.setFixedWidth(total)
        fixed_total = self._toggle_w + (self._gap + total if total > 0 else 0)
        if self.width() != fixed_total or self.minimumWidth() != fixed_total:
            self.setFixedWidth(fixed_total)
        if self._anim.state() != QVariantAnimation.State.Running:
            self._apply_cur_width(0 if self._collapsed else total)
        return total

    def warmup(self):
        self.ensurePolished()
        self._clip.ensurePolished()
        self._inner.ensurePolished()
        if self._layout is not None:
            self._layout.activate()
        for btn in self._buttons:
            btn.ensurePolished()
        if self._toggle_btn is not None:
            self._toggle_btn.ensurePolished()

    def _apply_cur_width(self, cur_w: int):
        cur_w = max(0, min(self._extra_width, int(cur_w)))
        self._cur_w = cur_w
        right_edge = self._toggle_w + self._gap + self._extra_width
        clip_x = right_edge - cur_w
        self._clip.setGeometry(clip_x, 0, cur_w, self._bar_h)
        self._clip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, cur_w <= 0)
        if not self._clip.isVisible():
            self._clip.show()
        if self._toggle_btn is not None:
            arrow_x = clip_x - self._gap - self._toggle_w if cur_w > 0 else right_edge - self._toggle_w
            self._toggle_btn.setGeometry(arrow_x, 0, self._toggle_w, self._bar_h)

    def _on_anim_step(self, val):
        self._apply_cur_width(int(round(float(val))))

    def _on_anim_finished(self):
        self._apply_cur_width(0 if self._collapsed else self._extra_width)

    def set_collapsed(self, collapsed: bool, animate: bool = False):
        self._collapsed = bool(collapsed)
        self._anim.stop()
        full_w = self._extra_width if (animate and self._extra_width > 0) else self._recalc_geometry()
        if not animate:
            self._apply_cur_width(0 if self._collapsed else full_w)
            return
        target = 0.0 if self._collapsed else float(full_w)
        self._anim.setStartValue(float(self._cur_w))
        self._anim.setEndValue(target)
        self._anim.start()


class TitleBarFadeContainer(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(34)


class ThemeRevealOverlay(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.old_pixmap = None
        self.radius = 0.0
        self.center_pt = QPointF(0, 0)
        self.max_radius = 1.0

        self.anim = QVariantAnimation(self)
        self.anim.setDuration(760)
        self.anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.anim.valueChanged.connect(self._on_anim_step)
        self.anim.finished.connect(self._on_anim_finished)
        self.hide()

    def start_reveal(self, old_pixmap: QPixmap, center):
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
