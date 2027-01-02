import math
import random
import time
from dataclasses import dataclass

from PyQt6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QWidget

SLOT_VISUAL_META = {
    "hikari": {
        "subtitle": "Базовый живой диалог",
        "dark_accent": "#f5c97a",
        "dark_glow": "#fbbf24",
        "light_accent": "#b45309",
        "light_glow": "#d97706",
        "emotion": "happy",
    },
    "kasumi": {
        "subtitle": "Быстрый живой диалог",
        "dark_accent": "#f5c97a",
        "dark_glow": "#fbbf24",
        "light_accent": "#b45309",
        "light_glow": "#d97706",
        "emotion": "happy",
    },
    "ginga": {
        "subtitle": "Глубокий анализ и код",
        "dark_accent": "#a78bfa",
        "dark_glow": "#c084fc",
        "light_accent": "#6d28d9",
        "light_glow": "#7c3aed",
        "emotion": "neutral",
    },
    "uchuu": {
        "subtitle": "Стратегия и сложный код",
        "dark_accent": "#38bdf8",
        "dark_glow": "#60a5fa",
        "light_accent": "#1d4ed8",
        "light_glow": "#2563eb",
        "emotion": "weather_rain",
    },
    "kaiho": {
        "subtitle": "Прямой студийный режим",
        "dark_accent": "#e879a8",
        "dark_glow": "#f59e0b",
        "light_accent": "#9d174d",
        "light_glow": "#be185d",
        "emotion": "surprise",
    },
}

DEFAULT_SLOT_META = {
    "subtitle": "Модель диалога",
    "dark_accent": "#ded7c4",
    "dark_glow": "#cbd5e1",
    "light_accent": "#334155",
    "light_glow": "#64748b",
    "emotion": "neutral",
}


@dataclass
class _FloatingCapsule:
    index: int
    name: str
    code: str
    subtitle: str
    x: float
    y: float
    vx: float
    vy: float
    base_w: float
    base_h: float
    expanded_w: float
    expanded_h: float
    scale: float = 0.35
    alpha: float = 0.0
    hover_t: float = 0.0
    flash_t: float = 0.0
    flash_x: float = 0.0
    flash_y: float = 0.0
    pulse_t: float = 0.0
    phase: float = 0.0
    drift_freq: float = 1.0
    selected_start_x: float = 0.0
    selected_start_y: float = 0.0

    def current_size(self) -> tuple[float, float]:
        w = self.base_w + (self.expanded_w - self.base_w) * self.hover_t
        h = self.base_h + (self.expanded_h - self.base_h) * self.hover_t
        return w * self.scale, h * self.scale

    def rect(self) -> QRectF:
        w, h = self.current_size()
        return QRectF(self.x - w * 0.5, self.y - h * 0.5, w, h)


class FloatingModelLensOverlay(QWidget):
    closed = pyqtSignal()
    model_selected = pyqtSignal(int)
    emotion_triggered = pyqtSignal(str)

    LENS_DEFAULT_W = 350
    LENS_DEFAULT_H = 184
    WALL_PAD_X = 12.0
    WALL_PAD_TOP = 12.0
    WALL_PAD_BOTTOM = 14.0
    MAX_DRIFT_SPEED = 42.0
    RESTITUTION = 0.76
    WALL_RESTITUTION = 0.72
    SELECT_DURATION_SEC = 0.27
    DISMISS_DURATION_SEC = 0.19

    def __init__(self, font_family: str, parent=None, models: list[tuple[str, str]] | None = None):
        super().__init__(parent)
        self.font_family = font_family
        self._title_font = QFont(self.font_family, 10, QFont.Weight.Medium)
        self._title_font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self._title_font_bold = QFont(self.font_family, 10, QFont.Weight.DemiBold)
        self._title_font_bold.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self._sub_font = QFont(self.font_family, 8)
        self._sub_font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self._dims_cache: dict[tuple[str, str], tuple[float, float, float, float]] = {}
        self._text_path_cache: dict[tuple[str, str], QPainterPath] = {}

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._on_tick)

        self.setObjectName("ModelSelectorPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

        self.current_theme = "dark"
        self.is_open = False
        self._mode = "idle"
        self._mode_elapsed = 0.0
        self._selected_index = 0
        self._picked_index = -1
        self._pending_emit_index = -1
        self._hovered_index = -1
        self._mouse_pos: QPointF | None = None
        self._anchor = QPointF(60.0, float(self.LENS_DEFAULT_H - 8))
        self._models: list[tuple[str, str]] = []
        self._capsules: list[_FloatingCapsule] = []
        self._last_tick_mono = 0.0
        self._first_tick = True
        self._sim_time = 0.0

        self.set_models(models if models is not None else [])

    @staticmethod
    def _slot_meta(code: str) -> dict[str, str]:
        return SLOT_VISUAL_META.get(str(code or "").strip().lower(), DEFAULT_SLOT_META)

    def _measure_capsule_dims(self, name: str, subtitle: str) -> tuple[float, float, float, float]:
        key = (name, subtitle)
        cached = self._dims_cache.get(key)
        if cached is not None:
            return cached
        tm = QFontMetrics(self._title_font_bold)
        sm = QFontMetrics(self._sub_font)

        base_w = max(96.0, float(tm.horizontalAdvance(name)) + 38.0)
        base_h = 34.0
        expanded_w = max(base_w + 14.0, float(sm.horizontalAdvance(subtitle)) + 28.0)
        expanded_h = 52.0
        dims = (base_w, base_h, expanded_w, expanded_h)
        self._dims_cache[key] = dims
        return dims

    def _get_text_path(self, style_key: str, font: QFont, text: str) -> QPainterPath:
        cache_key = (style_key, text)
        cached = self._text_path_cache.get(cache_key)
        if cached is not None:
            return cached
        fm = QFontMetricsF(font)
        baseline_y = (fm.ascent() - fm.descent()) * 0.5
        path = QPainterPath()
        path.addText(0.0, baseline_y, font, text)
        self._text_path_cache[cache_key] = path
        return path

    def set_models(self, models: list[tuple[str, str]]):
        self._models = list(models or [])
        for name, code in self._models:
            meta = self._slot_meta(code)
            self._measure_capsule_dims(name, meta["subtitle"])
        if self.is_open and self._mode in ("open", "opening"):
            self._spawn_capsules()
            self.update()

    def set_theme(self, theme: str):
        self.current_theme = "light" if str(theme).lower() == "light" else "dark"
        self.update()

    def set_selected_index(self, index: int):
        self._selected_index = int(index)
        self.update()

    def _compute_lens_geometry(self, anchor_x_in_parent: int, btn_y_in_parent: int, btn_w: int = 104) -> QRect:
        parent = self.parentWidget()
        parent_w = parent.width() if parent is not None and parent.width() > 0 else 480
        parent_h = parent.height() if parent is not None and parent.height() > 0 else 560

        count = max(1, len(self._models))
        lens_w = min(max(240, self.LENS_DEFAULT_W if count >= 3 else 260), max(200, parent_w - 16))
        lens_h = min(self.LENS_DEFAULT_H if count >= 2 else 118, max(100, btn_y_in_parent - 8))

        btn_center_x = anchor_x_in_parent + int(btn_w * 0.5)
        raw_x = btn_center_x - int(lens_w * 0.36)
        lens_x = max(8, min(raw_x, parent_w - lens_w - 8))
        lens_y = max(6, btn_y_in_parent - lens_h - 6)

        local_anchor_x = float(max(28, min(btn_center_x - lens_x, lens_w - 28)))
        local_anchor_y = float(lens_h - 6)
        self._anchor = QPointF(local_anchor_x, local_anchor_y)
        return QRect(lens_x, lens_y, lens_w, lens_h)

    def _spawn_capsules(self):
        self._capsules.clear()
        count = len(self._models)
        if count == 0:
            return

        w_lens = max(200.0, float(self.width() or self.LENS_DEFAULT_W))
        h_lens = max(100.0, float(self.height() or self.LENS_DEFAULT_H))

        spread_angles = {
            1: [-math.pi * 0.5],
            2: [-math.pi * 0.68, -math.pi * 0.32],
            3: [-math.pi * 0.78, -math.pi * 0.50, -math.pi * 0.22],
        }.get(count)

        if spread_angles is None:
            spread_angles = [
                -math.pi * (0.82 - 0.64 * (i / max(1, count - 1)))
                for i in range(count)
            ]

        for i, (name, code) in enumerate(self._models):
            meta = self._slot_meta(code)
            base_w, base_h, exp_w, exp_h = self._measure_capsule_dims(name, meta["subtitle"])

            angle = spread_angles[i] + random.uniform(-0.08, 0.08)
            launch_speed = random.uniform(118.0, 148.0) if count > 1 else 105.0
            jitter_x = (i - (count - 1) * 0.5) * 14.0
            start_x = max(self.WALL_PAD_X + base_w * 0.5, min(self._anchor.x() + jitter_x, w_lens - self.WALL_PAD_X - base_w * 0.5))
            start_y = max(self.WALL_PAD_TOP + base_h * 0.5, min(self._anchor.y() - 10.0, h_lens - self.WALL_PAD_BOTTOM - base_h * 0.5))

            cap = _FloatingCapsule(
                index=i,
                name=name,
                code=code,
                subtitle=meta["subtitle"],
                x=start_x,
                y=start_y,
                vx=math.cos(angle) * launch_speed,
                vy=math.sin(angle) * launch_speed,
                base_w=base_w,
                base_h=base_h,
                expanded_w=exp_w,
                expanded_h=exp_h,
                scale=0.32,
                alpha=0.0,
                hover_t=0.0,
                phase=random.uniform(0.0, math.tau),
                drift_freq=random.uniform(0.75, 1.15),
            )
            self._capsules.append(cap)

    def open_animated(self, target_x: int, btn_y: int, btn_w: int = 104):
        geom = self._compute_lens_geometry(target_x, btn_y, btn_w=btn_w)
        if self.geometry() != geom:
            self.setGeometry(geom)
        self.is_open = True
        self._mode = "open"
        self._mode_elapsed = 0.0
        self._picked_index = -1
        self._pending_emit_index = -1
        self._hovered_index = -1
        self._mouse_pos = None
        self._sim_time = 0.0
        self._spawn_capsules()
        self.show()
        self.raise_()
        self._first_tick = True
        self._last_tick_mono = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def close_immediately(self):
        was_open = self.is_open or self._mode != "idle" or self.isVisible()
        timer = getattr(self, "_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        self.is_open = False
        self._mode = "idle"
        self._mode_elapsed = 0.0
        self._hovered_index = -1
        self._picked_index = -1
        self._pending_emit_index = -1
        self._mouse_pos = None
        self._capsules.clear()
        if not self.isHidden():
            self.hide()
        if was_open:
            self.closed.emit()

    def close_animated(self):
        if not self.is_open and self._mode in ("idle", "dismissing", "selecting"):
            return
        self.is_open = False
        self._hovered_index = -1
        self._mode = "dismissing"
        self._mode_elapsed = 0.0
        for cap in self._capsules:
            cap.selected_start_x = cap.x
            cap.selected_start_y = cap.y
        self._first_tick = True
        self._last_tick_mono = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()

    def _trigger_select(self, index: int):
        if self._mode in ("selecting", "dismissing"):
            return
        self.is_open = False
        self._picked_index = index
        self._pending_emit_index = index
        self._selected_index = index
        self._mode = "selecting"
        self._mode_elapsed = 0.0
        self._first_tick = True
        for cap in self._capsules:
            cap.selected_start_x = cap.x
            cap.selected_start_y = cap.y
            if cap.index == index:
                cap.pulse_t = 1.0
            else:
                dx = cap.x - self._anchor.x()
                dy = cap.y - self._anchor.y()
                dist = max(1.0, math.hypot(dx, dy))
                cap.vx = (dx / dist) * 58.0
                cap.vy = (dy / dist) * 58.0

    def _hit_test(self, pos: QPointF) -> int:
        best_idx = -1
        best_dist = 1e9
        for cap in self._capsules:
            r = cap.rect()
            pad = 10.0 if cap.index == self._hovered_index else 4.0
            expanded = r.adjusted(-pad, -pad, pad, pad)
            if expanded.contains(pos):
                d = math.hypot(pos.x() - cap.x, pos.y() - cap.y)
                if d < best_dist:
                    best_dist = d
                    best_idx = cap.index
        return best_idx

    def _update_hover(self, pos: QPointF | None):
        if self._mode != "open":
            return
        new_hover = self._hit_test(pos) if pos is not None else -1
        if new_hover != self._hovered_index:
            self._hovered_index = new_hover
            if new_hover != -1:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                meta = self._slot_meta(self._capsules[new_hover].code)
                self.emotion_triggered.emit(meta["emotion"])
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)

    def mouseMoveEvent(self, event):
        pos = event.position() if hasattr(event, "position") else QPointF(event.pos())
        self._mouse_pos = pos
        self._update_hover(pos)
        event.accept()

    def leaveEvent(self, event):
        self._mouse_pos = None
        if self._mode == "open":
            self._hovered_index = -1
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position() if hasattr(event, "position") else QPointF(event.pos())
        hit = self._hit_test(pos)
        if hit != -1 and self._mode == "open":
            self._trigger_select(hit)
            event.accept()
            return
        self.close_animated()
        event.accept()

    def event(self, ev):
        if ev.type() == QEvent.Type.Hide:
            timer = getattr(self, "_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            if getattr(self, "is_open", False) or getattr(self, "_mode", "idle") != "idle" or getattr(self, "_capsules", None):
                self.close_immediately()
        return super().event(ev)

    def _on_tick(self):
        now = time.monotonic()
        if self._first_tick:
            self._first_tick = False
            dt = 0.016
        else:
            dt = max(0.004, min(0.032, now - self._last_tick_mono if self._last_tick_mono > 0 else 0.016))
        self._last_tick_mono = now
        self._sim_time += dt
        self._mode_elapsed += dt

        if self._mode == "open":
            self._step_physics(dt)
        elif self._mode == "selecting":
            if self._step_selecting(dt):
                self._finish_close()
                return
        elif self._mode == "dismissing":
            if self._step_dismissing(dt):
                self._finish_close()
                return
        else:
            self._timer.stop()
            return

        self.update()

    def _finish_close(self):
        self._timer.stop()
        self._mode = "idle"
        self.is_open = False
        self._hovered_index = -1
        pending = self._pending_emit_index
        self._pending_emit_index = -1
        self.hide()
        if pending != -1:
            self.model_selected.emit(pending)
        self.closed.emit()

    def _clamp_capsule_to_walls(
        self,
        cap: _FloatingCapsule,
        w_lens: float,
        h_lens: float,
        bounce: bool = True,
    ):
        cw, ch = cap.current_size()
        half_w = cw * 0.5
        half_h = ch * 0.5
        min_x = self.WALL_PAD_X + half_w
        max_x = max(min_x, w_lens - self.WALL_PAD_X - half_w)
        min_y = self.WALL_PAD_TOP + half_h
        max_y = max(min_y, h_lens - self.WALL_PAD_BOTTOM - half_h)

        if cap.x < min_x:
            cap.x = min_x
            if bounce:
                if cap.vx < -5.0:
                    cap.flash_t = min(1.0, max(cap.flash_t, 0.55))
                    cap.flash_x = cap.x - half_w
                    cap.flash_y = cap.y
                cap.vx = abs(cap.vx) * self.WALL_RESTITUTION
        elif cap.x > max_x:
            cap.x = max_x
            if bounce:
                if cap.vx > 5.0:
                    cap.flash_t = min(1.0, max(cap.flash_t, 0.55))
                    cap.flash_x = cap.x + half_w
                    cap.flash_y = cap.y
                cap.vx = -abs(cap.vx) * self.WALL_RESTITUTION

        if cap.y < min_y:
            cap.y = min_y
            if bounce:
                if cap.vy < -5.0:
                    cap.flash_t = min(1.0, max(cap.flash_t, 0.55))
                    cap.flash_x = cap.x
                    cap.flash_y = cap.y - half_h
                cap.vy = abs(cap.vy) * self.WALL_RESTITUTION
        elif cap.y > max_y:
            cap.y = max_y
            if bounce:
                if cap.vy > 5.0:
                    cap.flash_t = min(1.0, max(cap.flash_t, 0.55))
                    cap.flash_x = cap.x
                    cap.flash_y = cap.y + half_h
                cap.vy = -abs(cap.vy) * self.WALL_RESTITUTION

    @staticmethod
    def _rounded_rect_overlap(
        a: _FloatingCapsule,
        b: _FloatingCapsule,
        stroke_pad: float = 1.5,
    ) -> tuple[float, float, float, float, float] | None:
        aw, ah = a.current_size()
        bw, bh = b.current_size()
        ra = min(ah * 0.5, 18.0)
        rb = min(bh * 0.5, 18.0)
        hx_a = max(0.0, aw * 0.5 - ra)
        hy_a = max(0.0, ah * 0.5 - ra)
        hx_b = max(0.0, bw * 0.5 - rb)
        hy_b = max(0.0, bh * 0.5 - rb)

        a_min_x, a_max_x = a.x - hx_a, a.x + hx_a
        b_min_x, b_max_x = b.x - hx_b, b.x + hx_b
        a_min_y, a_max_y = a.y - hy_a, a.y + hy_a
        b_min_y, b_max_y = b.y - hy_b, b.y + hy_b

        if a_max_x < b_min_x:
            px_a, px_b = a_max_x, b_min_x
        elif b_max_x < a_min_x:
            px_a, px_b = a_min_x, b_max_x
        else:
            mid_x = (max(a_min_x, b_min_x) + min(a_max_x, b_max_x)) * 0.5
            px_a = px_b = mid_x

        if a_max_y < b_min_y:
            py_a, py_b = a_max_y, b_min_y
        elif b_max_y < a_min_y:
            py_a, py_b = a_min_y, b_max_y
        else:
            mid_y = (max(a_min_y, b_min_y) + min(a_max_y, b_max_y)) * 0.5
            py_a = py_b = mid_y

        dx = px_b - px_a
        dy = py_b - py_a
        dist = math.hypot(dx, dy)
        min_dist = ra + rb + stroke_pad

        if dist > 1e-4:
            if dist >= min_dist:
                return None
            nx = dx / dist
            ny = dy / dist
            overlap = min_dist - dist
            cx = px_a + nx * ra
            cy = py_a + ny * ra
            return nx, ny, overlap, cx, cy

        ox = (aw + bw) * 0.5 + stroke_pad - abs(b.x - a.x)
        oy = (ah + bh) * 0.5 + stroke_pad - abs(b.y - a.y)
        if ox <= 0.0 or oy <= 0.0:
            return None
        if ox < oy:
            nx = 1.0 if b.x >= a.x else -1.0
            ny = 0.0
            overlap = ox
        else:
            nx = 0.0
            ny = 1.0 if b.y >= a.y else -1.0
            overlap = oy
        cx = (a.x + b.x) * 0.5
        cy = (a.y + b.y) * 0.5
        return nx, ny, overlap, cx, cy

    def _step_physics(self, dt: float):
        if self._mouse_pos is not None:
            self._update_hover(self._mouse_pos)

        w_lens = max(180.0, float(self.width()))
        h_lens = max(100.0, float(self.height()))
        is_burst = self._mode_elapsed < 0.38

        hovered_cap = (
            self._capsules[self._hovered_index]
            if 0 <= self._hovered_index < len(self._capsules)
            else None
        )

        for cap in self._capsules:
            is_hov = cap.index == self._hovered_index
            target_scale = 1.06 if is_hov else 1.0
            lerp_k = min(1.0, dt * (11.0 if is_burst else 10.0))
            cap.scale += (target_scale - cap.scale) * lerp_k
            cap.alpha = min(1.0, cap.alpha + dt * 5.8)

            target_hover = 1.0 if is_hov else 0.0
            cap.hover_t += (target_hover - cap.hover_t) * min(1.0, dt * 11.5)
            cap.flash_t = max(0.0, cap.flash_t - dt * 3.6)

            if is_hov:
                brake = math.exp(-dt * 12.5)
                cap.vx *= brake
                cap.vy *= brake
                if self._mouse_pos is not None:
                    dx_m = self._mouse_pos.x() - cap.x
                    dy_m = self._mouse_pos.y() - cap.y
                    dist_m = math.hypot(dx_m, dy_m)
                    if dist_m > 1.0:
                        pull = min(18.0, dist_m * 0.45)
                        cap.vx += (dx_m / dist_m) * pull * dt * 2.5
                        cap.vy += (dy_m / dist_m) * pull * dt * 2.5
            else:
                drift_ax = math.sin(self._sim_time * cap.drift_freq + cap.phase) * 10.5
                drift_ay = math.cos(self._sim_time * (cap.drift_freq * 0.85) + cap.phase * 1.3) * 8.5
                cap.vx += drift_ax * dt
                cap.vy += drift_ay * dt

                if hovered_cap is not None:
                    dx_h = cap.x - hovered_cap.x
                    dy_h = cap.y - hovered_cap.y
                    dist_h = max(1.0, math.hypot(dx_h, dy_h))
                    if dist_h < 135.0:
                        repel = (135.0 - dist_h) * 1.25
                        cap.vx += (dx_h / dist_h) * repel * dt
                        cap.vy += (dy_h / dist_h) * repel * dt

                drag = math.exp(-dt * (2.6 if is_burst else 0.78))
                cap.vx *= drag
                cap.vy *= drag

                speed = math.hypot(cap.vx, cap.vy)
                max_spd = 160.0 if is_burst else self.MAX_DRIFT_SPEED
                if speed > max_spd:
                    ratio = max_spd / speed
                    cap.vx *= ratio
                    cap.vy *= ratio
                elif not is_burst and speed < 11.0:
                    if speed > 0.5:
                        boost = (11.0 - speed) * min(1.0, dt * 1.6)
                        cap.vx += (cap.vx / speed) * boost
                        cap.vy += (cap.vy / speed) * boost
                    else:
                        ang = self._sim_time * 0.55 + cap.phase
                        cap.vx += math.cos(ang) * 6.0 * dt
                        cap.vy += math.sin(ang) * 6.0 * dt

            cap.x += cap.vx * dt
            cap.y += cap.vy * dt
            self._clamp_capsule_to_walls(cap, w_lens, h_lens, bounce=True)

        n = len(self._capsules)
        for solver_pass in range(4):
            any_overlap = False
            for i in range(n):
                a = self._capsules[i]
                for j in range(i + 1, n):
                    b = self._capsules[j]
                    hit = self._rounded_rect_overlap(a, b, stroke_pad=1.5)
                    if hit is None:
                        continue
                    any_overlap = True
                    nx, ny, overlap, cx, cy = hit

                    a_hov = a.index == self._hovered_index
                    b_hov = b.index == self._hovered_index
                    if solver_pass == 0 and a_hov and not b_hov:
                        b.x += nx * overlap
                        b.y += ny * overlap
                    elif solver_pass == 0 and b_hov and not a_hov:
                        a.x -= nx * overlap
                        a.y -= ny * overlap
                    else:
                        a.x -= nx * overlap * 0.5
                        a.y -= ny * overlap * 0.5
                        b.x += nx * overlap * 0.5
                        b.y += ny * overlap * 0.5

                    if solver_pass == 0:
                        rvx = b.vx - a.vx
                        rvy = b.vy - a.vy
                        vel_along_normal = rvx * nx + rvy * ny
                        if vel_along_normal < 0.0:
                            impulse = -(1.0 + self.RESTITUTION) * vel_along_normal * 0.5
                            if not a_hov:
                                a.vx -= impulse * nx
                                a.vy -= impulse * ny
                            if not b_hov:
                                b.vx += impulse * nx
                                b.vy += impulse * ny

                            if abs(vel_along_normal) > 7.5:
                                a.flash_t = 1.0
                                a.flash_x = cx
                                a.flash_y = cy
                                b.flash_t = 1.0
                                b.flash_x = cx
                                b.flash_y = cy

            for cap in self._capsules:
                self._clamp_capsule_to_walls(cap, w_lens, h_lens, bounce=False)
            if not any_overlap:
                break

    def _step_selecting(self, dt: float) -> bool:
        t = min(1.0, self._mode_elapsed / self.SELECT_DURATION_SEC)
        ease_in = t * t * (3.0 - 2.0 * t)
        for cap in self._capsules:
            if cap.index == self._picked_index:
                cap.x = cap.selected_start_x + (self._anchor.x() - cap.selected_start_x) * ease_in
                cap.y = cap.selected_start_y + (self._anchor.y() - cap.selected_start_y) * ease_in
                if t < 0.35:
                    cap.scale = 1.06 + 0.12 * (t / 0.35)
                else:
                    cap.scale = max(0.35, 1.18 * (1.0 - (t - 0.35) / 0.65 * 0.7))
                cap.pulse_t = max(0.0, 1.0 - t * 1.15)
                cap.alpha = max(0.0, 1.0 - max(0.0, (t - 0.55) / 0.45))
                cap.hover_t = max(0.0, cap.hover_t - dt * 5.0)
            else:
                cap.x += cap.vx * dt
                cap.y += cap.vy * dt
                cap.scale = max(0.75, cap.scale - dt * 0.7)
                cap.alpha = max(0.0, 1.0 - t * 1.35)
                cap.hover_t = max(0.0, cap.hover_t - dt * 6.0)
        return t >= 1.0

    def _step_dismissing(self, dt: float) -> bool:
        t = min(1.0, self._mode_elapsed / self.DISMISS_DURATION_SEC)
        ease = t * t
        for cap in self._capsules:
            cap.x = cap.selected_start_x + (self._anchor.x() - cap.selected_start_x) * ease * 0.55
            cap.y = cap.selected_start_y + (self._anchor.y() - cap.selected_start_y) * ease * 0.55
            cap.scale = max(0.55, cap.scale - dt * 1.8)
            cap.alpha = max(0.0, 1.0 - t * 1.15)
            cap.hover_t = max(0.0, cap.hover_t - dt * 8.0)
        return t >= 1.0

    def paintEvent(self, event):
        if not self._capsules:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        is_light = self.current_theme == "light"
        ordered = sorted(
            self._capsules,
            key=lambda c: (1 if c.index == self._hovered_index else 0, 1 if c.index == self._picked_index else 0),
        )

        for cap in ordered:
            if cap.alpha <= 0.01:
                continue
            self._paint_capsule(painter, cap, is_light)

        painter.end()

    def _paint_capsule(self, painter: QPainter, cap: _FloatingCapsule, is_light: bool):
        painter.save()
        painter.setOpacity(max(0.0, min(1.0, cap.alpha)))

        meta = self._slot_meta(cap.code)
        accent = QColor(meta["light_accent"] if is_light else meta["dark_accent"])

        cw, ch = cap.current_size()
        rect = QRectF(cap.x - cw * 0.5, cap.y - ch * 0.5, cw, ch)
        radius = min(rect.height() * 0.5, 18.0)
        is_active = cap.index == self._selected_index
        hov = cap.hover_t
        pulse = cap.pulse_t

        shadow_rect = rect.translated(0.0, 3.0)
        shadow_path = QPainterPath()
        shadow_path.addRoundedRect(shadow_rect, radius, radius)
        painter.fillPath(shadow_path, QColor(0, 0, 0, 26 if is_light else 76))

        pill_path = QPainterPath()
        pill_path.addRoundedRect(rect, radius, radius)

        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        if is_light:
            top_c = QColor(255, 255, 255, 246)
            bot_c = QColor(242, 246, 252, 242)
        else:
            top_c = QColor(24, 27, 35, 238)
            bot_c = QColor(14, 16, 22, 240)
        grad.setColorAt(0.0, top_c)
        grad.setColorAt(1.0, bot_c)
        painter.fillPath(pill_path, grad)

        if hov > 0.02 or is_active or pulse > 0.02:
            tint = QColor(accent)
            tint_alpha = int((18 if is_active else 0) + 26 * hov + 55 * pulse)
            tint.setAlpha(min(90, tint_alpha))
            painter.fillPath(pill_path, tint)

        border_col = QColor(accent)
        border_alpha = int((155 if is_active else 88) + 90 * hov + 60 * pulse)
        border_col.setAlpha(min(255, border_alpha))
        painter.setPen(QPen(border_col, 1.15 + 0.55 * hov + 0.7 * pulse))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(pill_path)

        if cap.flash_t > 0.01:
            painter.save()
            painter.setClipPath(pill_path)
            spark_r = 22.0 + 10.0 * (1.0 - cap.flash_t)
            spark = QRadialGradient(QPointF(cap.flash_x, cap.flash_y), spark_r)
            sp_c = QColor("#ffffff" if not is_light else accent.name())
            sp_c.setAlpha(int(200 * cap.flash_t))
            sp_zero = QColor(sp_c)
            sp_zero.setAlpha(0)
            spark.setColorAt(0.0, sp_c)
            spark.setColorAt(1.0, sp_zero)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(spark)
            painter.drawEllipse(QPointF(cap.flash_x, cap.flash_y), spark_r, spark_r)
            painter.restore()

        dot_r = 3.4 if is_active else 2.6
        dot_x = rect.left() + 14.0
        title_y_center = rect.top() + rect.height() * 0.5 * (1.0 - hov) + 16.5 * hov
        dot_center = QPointF(dot_x, title_y_center)

        if is_active:
            dot_glow = QRadialGradient(dot_center, 7.5)
            dg = QColor(accent)
            dg.setAlpha(140)
            dg0 = QColor(accent)
            dg0.setAlpha(0)
            dot_glow.setColorAt(0.0, dg)
            dot_glow.setColorAt(1.0, dg0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_glow)
            painter.drawEllipse(dot_center, 7.5, 7.5)
            painter.setBrush(accent)
            painter.drawEllipse(dot_center, dot_r, dot_r)
        else:
            dim_dot = QColor(accent)
            dim_dot.setAlpha(int(120 + 120 * hov))
            painter.setPen(QPen(dim_dot, 1.2))
            painter.setBrush(dim_dot if hov > 0.5 else Qt.BrushStyle.NoBrush)
            painter.drawEllipse(dot_center, dot_r, dot_r)

        use_bold = is_active or hov > 0.3
        title_font = self._title_font_bold if use_bold else self._title_font
        title_key = "title_bold" if use_bold else "title"
        title_path = self._get_text_path(title_key, title_font, cap.name)
        text_col = QColor("#0f172a") if is_light else QColor("#f5f3ec")
        painter.save()
        painter.translate(rect.left() + 24.0, title_y_center)
        painter.fillPath(title_path, text_col)
        painter.restore()

        if hov > 0.42:
            raw_sub_t = min(1.0, (hov - 0.42) / 0.53)
            sub_t = raw_sub_t * raw_sub_t * (3.0 - 2.0 * raw_sub_t)
            sub_path = self._get_text_path("sub", self._sub_font, cap.subtitle)
            sub_col = QColor(accent if not is_light else "#334155")
            sub_col.setAlpha(int(230 * sub_t))
            slide_y = (1.0 - sub_t) * 4.0
            painter.save()
            painter.setClipPath(pill_path)
            painter.translate(rect.left() + 14.0, rect.bottom() - 13.0 + slide_y)
            painter.fillPath(sub_path, sub_col)
            painter.restore()

        painter.restore()
