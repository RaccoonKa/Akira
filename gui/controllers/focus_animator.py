import os
from typing import Callable

from PyQt6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    Qt,
    pyqtProperty,
)
from PyQt6.QtGui import QGuiApplication, QPainter, QPixmap
from PyQt6.QtWidgets import QGraphicsBlurEffect, QGraphicsOpacityEffect, QWidget

FOCUS_OPEN_DURATION_MS = 650
FOCUS_CLOSE_DURATION_MS = 380
FOCUS_BLUR_MAX_RADIUS = 18.0
FOCUS_Y_OFFSET_PX = 0


def is_offscreen_platform() -> bool:
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
        return True
    try:
        return QGuiApplication.platformName().strip().lower() == "offscreen"
    except Exception:
        return False


class FocusSnapshotMixin:
    """Shared HiDPI snapshot fade helper for child QWidget/QFrame panels animated via Focus."""

    def _init_focus_snapshot(self) -> None:
        self._transition_active = False
        self._transition_opacity = 1.0
        self._transition_pixmap: QPixmap | None = None
        self._transition_hidden_children: list[QWidget] = []

    def _prepare_focus_layout(self) -> None:
        if hasattr(self, "layout") and self.layout() is not None:
            self.layout().activate()

    def _capture_focus_snapshot_state(self):
        return None

    def _restore_focus_snapshot_state(self, state) -> None:
        return None

    def get_transition_opacity(self) -> float:
        return float(getattr(self, "_transition_opacity", 1.0))

    def set_transition_opacity(self, value: float) -> None:
        clamped = max(0.0, min(1.0, float(value)))
        if abs(clamped - float(getattr(self, "_transition_opacity", 1.0))) < 1e-4:
            return
        self._transition_opacity = clamped
        self.update()

    transitionOpacity = pyqtProperty(float, fget=get_transition_opacity, fset=set_transition_opacity)

    def begin_focus_transition(self) -> None:
        if getattr(self, "_transition_active", False) and getattr(self, "_transition_pixmap", None) is not None:
            return
        for child in getattr(self, "_transition_hidden_children", ()):
            child.show()
        self._transition_hidden_children = []
        self._transition_active = False
        self._transition_pixmap = None

        self._prepare_focus_layout()

        saved_state = self._capture_focus_snapshot_state()
        w = max(1, self.width())
        h = max(1, self.height())
        dpr = float(self.devicePixelRatioF() or 1.0)
        pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        was_updates = self.updatesEnabled()
        if not was_updates:
            self.setUpdatesEnabled(True)
        self.render(pm)
        if not was_updates:
            self.setUpdatesEnabled(False)
        self._restore_focus_snapshot_state(saved_state)

        self._transition_pixmap = pm
        self._transition_active = True
        hidden_children: list[QWidget] = []
        for child in self.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if not child.isHidden():
                child.hide()
                hidden_children.append(child)
        self._transition_hidden_children = hidden_children
        self.update()

    def end_focus_transition(self) -> None:
        if not getattr(self, "_transition_active", False) and not getattr(self, "_transition_hidden_children", None):
            self._transition_opacity = 1.0
            self._transition_pixmap = None
            return
        was_updates = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            for child in getattr(self, "_transition_hidden_children", ()):
                child.show()
            self._transition_hidden_children = []
            self._transition_active = False
            self._transition_pixmap = None
            self._transition_opacity = 1.0
        finally:
            self.setUpdatesEnabled(was_updates)
        self.update()

    def _paint_focus_snapshot(self) -> bool:
        if not getattr(self, "_transition_active", False):
            return False
        pm = getattr(self, "_transition_pixmap", None)
        if pm is None:
            return False
        op = max(0.0, min(1.0, float(getattr(self, "_transition_opacity", 1.0))))
        if op <= 0.001:
            return True
        painter = QPainter(self)
        painter.setOpacity(op)
        painter.drawPixmap(0, 0, pm)
        return True


class FocusWindowAnimator(QObject):
    """Burn-My-Windows Focus effect (opacity + PerformanceHint blur, optional Y shift)."""

    def __init__(
        self,
        window: QWidget,
        blur_target: QWidget | None = None,
        open_duration_ms: int = FOCUS_OPEN_DURATION_MS,
        close_duration_ms: int = FOCUS_CLOSE_DURATION_MS,
        max_blur_radius: float = FOCUS_BLUR_MAX_RADIUS,
        y_offset_px: int = FOCUS_Y_OFFSET_PX,
        use_opacity_effect: bool = False,
        opacity_property: bytes | None = None,
        open_easing: QEasingCurve.Type = QEasingCurve.Type.InOutCubic,
        close_easing: QEasingCurve.Type = QEasingCurve.Type.InCubic,
        instant_on_offscreen: bool = True,
        parent: QObject | None = None,
    ):
        super().__init__(parent or window)
        self._window = window
        self._blur_target = blur_target
        self._open_duration_ms = max(0, int(open_duration_ms))
        self._close_duration_ms = max(0, int(close_duration_ms))
        self._max_blur_radius = max(0.0, float(max_blur_radius))
        self._y_offset_px = max(0, int(y_offset_px))
        self._opacity_property = bytes(opacity_property) if opacity_property else None
        self._opacity_prop_name = self._opacity_property.decode("ascii") if self._opacity_property else None
        self._use_opacity_effect = False if self._opacity_property else bool(use_opacity_effect)
        self._open_easing = open_easing
        self._close_easing = close_easing
        self._instant_on_offscreen = bool(instant_on_offscreen)

        self._active_anim: QAbstractAnimation | None = None
        self._active_direction: str | None = None
        self._blur_effect: QGraphicsBlurEffect | None = None
        self._opacity_effect: QGraphicsOpacityEffect | None = None
        self._closing_in_progress: bool = False
        self._allow_direct_close: bool = False

    @property
    def active_animation(self) -> QAbstractAnimation | None:
        return self._active_anim

    @property
    def is_running(self) -> bool:
        return (
            self._active_anim is not None
            and self._active_anim.state() == QAbstractAnimation.State.Running
        )

    @property
    def active_direction(self) -> str | None:
        return self._active_direction

    @property
    def allow_direct_close(self) -> bool:
        return self._allow_direct_close

    @property
    def closing_in_progress(self) -> bool:
        return self._closing_in_progress

    def set_blur_target(self, blur_target: QWidget | None) -> None:
        self._blur_target = blur_target

    def _effective_duration(self, base_ms: int) -> int:
        if self._instant_on_offscreen and is_offscreen_platform():
            return 0
        return max(0, int(base_ms))

    def _current_opacity(self, default_opacity: float) -> float:
        if self._opacity_prop_name is not None:
            val = self._window.property(self._opacity_prop_name)
            return float(default_opacity) if val is None else float(val)
        if self._use_opacity_effect:
            existing = self._window.graphicsEffect()
            if isinstance(existing, QGraphicsOpacityEffect):
                return float(existing.opacity())
            return float(default_opacity)
        return float(self._window.windowOpacity())

    def _begin_transition_hook(self) -> None:
        hook = getattr(self._window, "begin_focus_transition", None)
        if callable(hook):
            hook()

    def _end_transition_hook(self) -> None:
        hook = getattr(self._window, "end_focus_transition", None)
        if callable(hook):
            hook()

    def _set_target_opacity(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if self._opacity_prop_name is not None:
            self._window.setProperty(self._opacity_prop_name, val)
        elif self._use_opacity_effect:
            self._ensure_opacity_effect(val)
        else:
            self._window.setWindowOpacity(val)

    def _create_opacity_animation(
        self,
        start_val: float,
        end_val: float,
        duration: int,
        easing: QEasingCurve.Type,
    ) -> QPropertyAnimation:
        if self._opacity_property is not None and self._opacity_prop_name is not None:
            self._window.setProperty(self._opacity_prop_name, float(start_val))
            anim_op = QPropertyAnimation(self._window, self._opacity_property)
        elif self._use_opacity_effect:
            op_effect = self._ensure_opacity_effect(start_val)
            anim_op = QPropertyAnimation(op_effect, b"opacity")
        else:
            self._window.setWindowOpacity(float(start_val))
            anim_op = QPropertyAnimation(self._window, b"windowOpacity")
        anim_op.setDuration(duration)
        anim_op.setEasingCurve(easing)
        anim_op.setStartValue(float(start_val))
        anim_op.setEndValue(float(end_val))
        return anim_op

    def _ensure_opacity_effect(self, initial_opacity: float) -> QGraphicsOpacityEffect:
        existing = self._window.graphicsEffect()
        if isinstance(existing, QGraphicsOpacityEffect):
            effect = existing
        else:
            effect = QGraphicsOpacityEffect(self._window)
            self._window.setGraphicsEffect(effect)
        effect.setOpacity(float(initial_opacity))
        self._opacity_effect = effect
        return effect

    def clear_opacity_effect(self) -> None:
        if self._use_opacity_effect:
            existing = self._window.graphicsEffect()
            if isinstance(existing, QGraphicsOpacityEffect):
                self._window.setGraphicsEffect(None)
        self._opacity_effect = None

    def _current_blur_radius(self, default_radius: float) -> float:
        target = self._blur_target
        if target is None or (self._use_opacity_effect and target is self._window):
            return default_radius
        existing = target.graphicsEffect()
        if isinstance(existing, QGraphicsBlurEffect):
            return float(existing.blurRadius())
        return default_radius

    def _ensure_blur_effect(self, initial_radius: float) -> QGraphicsBlurEffect | None:
        target = self._blur_target
        if target is None or (self._use_opacity_effect and target is self._window):
            return None
        existing = target.graphicsEffect()
        if isinstance(existing, QGraphicsBlurEffect):
            effect = existing
        else:
            effect = QGraphicsBlurEffect(target)
            effect.setBlurHints(QGraphicsBlurEffect.BlurHint.PerformanceHint)
            target.setGraphicsEffect(effect)
        effect.setBlurRadius(float(initial_radius))
        self._blur_effect = effect
        return effect

    def clear_blur_effect(self) -> None:
        target = self._blur_target
        if target is not None and not (self._use_opacity_effect and target is self._window):
            existing = target.graphicsEffect()
            if isinstance(existing, QGraphicsBlurEffect):
                target.setGraphicsEffect(None)
        self._blur_effect = None

    def clear_effects(self) -> None:
        self.clear_blur_effect()
        self.clear_opacity_effect()

    def stop_active(self) -> None:
        if self._active_anim is not None:
            if self._active_anim.state() == QAbstractAnimation.State.Running:
                self._active_anim.stop()
            self._active_anim = None
        self._active_direction = None

    def animate_open(
        self,
        start_pos: QPoint | None = None,
        end_pos: QPoint | None = None,
        start_opacity: float | None = None,
        include_pos: bool = True,
        include_opacity: bool = True,
        on_finished: Callable[[], None] | None = None,
    ) -> QAbstractAnimation:
        was_closing = self._active_direction == "close" and self.is_running
        current_blur = self._current_blur_radius(self._max_blur_radius) if was_closing else self._max_blur_radius
        current_op = self._current_opacity(0.0) if was_closing else (
            float(start_opacity) if start_opacity is not None else self._current_opacity(0.0)
        )
        self.stop_active()
        self._closing_in_progress = False
        self._allow_direct_close = False
        self._begin_transition_hook()

        duration = self._effective_duration(self._open_duration_ms)
        op_start = current_op
        if not was_closing and op_start >= 0.99:
            op_start = 0.0

        animations: list[QPropertyAnimation] = []
        if include_pos and start_pos is not None and end_pos is not None:
            anim_pos = QPropertyAnimation(self._window, b"pos")
            anim_pos.setDuration(duration)
            anim_pos.setEasingCurve(self._open_easing)
            anim_pos.setStartValue(QPoint(start_pos))
            anim_pos.setEndValue(QPoint(end_pos))
            animations.append(anim_pos)

        if include_opacity:
            animations.append(
                self._create_opacity_animation(op_start, 1.0, duration, self._open_easing)
            )

        blur_effect = self._ensure_blur_effect(current_blur)
        if blur_effect is not None:
            anim_blur = QPropertyAnimation(blur_effect, b"blurRadius")
            anim_blur.setDuration(duration)
            anim_blur.setEasingCurve(self._open_easing)
            anim_blur.setStartValue(current_blur)
            anim_blur.setEndValue(0.0)
            animations.append(anim_blur)

        if len(animations) == 1:
            anim: QAbstractAnimation = animations[0]
        else:
            group = QParallelAnimationGroup(self._window)
            for child in animations:
                group.addAnimation(child)
            anim = group

        finished_once = False

        def _handle_open_finished():
            nonlocal finished_once
            if finished_once:
                return
            finished_once = True
            self._active_direction = None
            if include_opacity:
                self._set_target_opacity(1.0)
            if include_pos and end_pos is not None:
                self._window.move(end_pos)
            self.clear_effects()
            self._end_transition_hook()
            if callable(on_finished):
                on_finished()

        anim.finished.connect(_handle_open_finished)
        self._active_anim = anim
        self._active_direction = "open"
        anim.start()
        return anim

    def animate_close(
        self,
        start_pos: QPoint | None = None,
        end_pos: QPoint | None = None,
        include_pos: bool = True,
        include_opacity: bool = True,
        clear_blur_on_finish: bool = True,
        on_finished: Callable[[], None] | None = None,
    ) -> QAbstractAnimation:
        was_opening = self._active_direction == "open" and self.is_running
        current_blur = self._current_blur_radius(0.0) if was_opening else 0.0
        op_start = self._current_opacity(1.0)
        self.stop_active()
        self._begin_transition_hook()

        duration = self._effective_duration(self._close_duration_ms)

        animations: list[QPropertyAnimation] = []
        if include_pos and start_pos is not None and end_pos is not None:
            anim_pos = QPropertyAnimation(self._window, b"pos")
            anim_pos.setDuration(duration)
            anim_pos.setEasingCurve(self._close_easing)
            anim_pos.setStartValue(QPoint(start_pos))
            anim_pos.setEndValue(QPoint(end_pos))
            animations.append(anim_pos)

        if include_opacity:
            animations.append(
                self._create_opacity_animation(op_start, 0.0, duration, self._close_easing)
            )

        blur_effect = self._ensure_blur_effect(current_blur)
        if blur_effect is not None:
            anim_blur = QPropertyAnimation(blur_effect, b"blurRadius")
            anim_blur.setDuration(duration)
            anim_blur.setEasingCurve(self._close_easing)
            anim_blur.setStartValue(current_blur)
            anim_blur.setEndValue(self._max_blur_radius)
            animations.append(anim_blur)

        if len(animations) == 1:
            anim: QAbstractAnimation = animations[0]
        else:
            group = QParallelAnimationGroup(self._window)
            for child in animations:
                group.addAnimation(child)
            anim = group

        finished_once = False

        def _handle_close_finished():
            nonlocal finished_once
            if finished_once:
                return
            finished_once = True
            self._active_direction = None
            self._closing_in_progress = False
            if include_opacity and self._opacity_prop_name is not None:
                self._set_target_opacity(0.0)
            if clear_blur_on_finish:
                self.clear_effects()
            self._end_transition_hook()
            if callable(on_finished):
                on_finished()

        anim.finished.connect(_handle_close_finished)
        self._active_anim = anim
        self._active_direction = "close"
        self._closing_in_progress = True
        anim.start()
        return anim

    def handle_close_event(
        self,
        event,
        on_before_close: Callable[[], None] | None = None,
    ) -> bool:
        if self._allow_direct_close:
            self._closing_in_progress = False
            self.clear_effects()
            event.accept()
            return True

        event.ignore()
        if self._closing_in_progress and self.is_running:
            return False

        cur_pos = self._window.pos()
        target_pos = QPoint(cur_pos.x(), cur_pos.y() + self._y_offset_px)

        def _complete_close():
            self._allow_direct_close = True
            if callable(on_before_close):
                on_before_close()
            self._window.close()

        self.animate_close(
            start_pos=cur_pos,
            end_pos=target_pos,
            include_pos=self._y_offset_px > 0,
            include_opacity=True,
            clear_blur_on_finish=True,
            on_finished=_complete_close,
        )
        return False
