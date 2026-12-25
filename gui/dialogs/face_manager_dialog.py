import math
import os
import threading
import time

import cv2
import numpy as np
from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.logger import get_logger
from core.utils.config import get_user_data_path, load_config
from core.utils.platform_utils import open_video_capture
from core.vision.face_id_engine import (
    POSE_SECTORS,
    classify_pose_sector,
    get_face_id_engine,
)
from gui.styles import get_main_style
from gui.ui_helpers import open_files_dialog

logger = get_logger("face_manager")

SECTOR_PROMPTS = {
    "center": "Смотрите прямо в камеру",
    "left": "Плавно поверните голову влево",
    "right": "Плавно поверните голову вправо",
    "up": "Слегка поднимите подбородок вверх",
    "down": "Слегка наклоните голову вниз",
}

SECTOR_LABELS = {
    "center": "ПРЯМО",
    "left": "ВЛЕВО",
    "right": "ВПРАВО",
    "up": "ВВЕРХ",
    "down": "ВНИЗ",
}

PRIMARY_TARGET_PER_SECTOR = 2
ALT_TARGET_SAMPLES = 5
MIN_CAPTURE_INTERVAL_SEC = 0.22
MIN_ENROLL_SHARPNESS = 18.0


class _FaceScanWorker(QThread):
    frame_ready = pyqtSignal(QImage, dict)
    scan_completed = pyqtSignal(list, list, bool)
    camera_error = pyqtSignal(str)

    def __init__(
        self,
        append_alt: bool = False,
        vision_thread=None,
        camera_index: int = 0,
        parent=None,
    ):
        super().__init__(parent)
        self.append_alt = bool(append_alt)
        self.vision_thread = vision_thread
        self.camera_index = int(camera_index)
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()
        self.requestInterruption()
        if self.isRunning():
            self.wait(1500)

    def _should_stop(self) -> bool:
        return self._stop_event.is_set() or self.isInterruptionRequested()

    def _next_target_sector(self, counts: dict[str, int]) -> str:
        for sec in POSE_SECTORS:
            if counts.get(sec, 0) < PRIMARY_TARGET_PER_SECTOR:
                return sec
        return "center"

    def run(self):
        engine = get_face_id_engine()
        engine.detector.ensure_loaded()
        engine.embedder.ensure_loaded()
        engine.antispoof.ensure_loaded()

        cap = None
        use_shared_vision = False
        if self.vision_thread is not None and hasattr(self.vision_thread, "isRunning") and self.vision_thread.isRunning():
            probe_frame = self.vision_thread.get_latest_frame(max_age_sec=1.2)
            if probe_frame is not None:
                use_shared_vision = True

        if not use_shared_vision:
            cap = open_video_capture(self.camera_index)
            if cap is None or not cap.isOpened():
                self.camera_error.emit("Камера недоступна. Подключите веб-камеру или добавьте фото из файла.")
                return
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        sector_counts = {sec: 0 for sec in POSE_SECTORS}
        captured_embeddings: list[np.ndarray] = []
        captured_poses: list[str] = []
        last_capture_ts = 0.0
        target_total = ALT_TARGET_SAMPLES if self.append_alt else (len(POSE_SECTORS) * PRIMARY_TARGET_PER_SECTOR)
        frame_idx = 0

        try:
            while not self._should_stop():
                if use_shared_vision:
                    frame_bgr = self.vision_thread.get_latest_frame(max_age_sec=1.5)
                    if frame_bgr is None:
                        self._stop_event.wait(0.05)
                        continue
                else:
                    ok, frame_bgr = cap.read()
                    if not ok or frame_bgr is None or frame_bgr.size == 0:
                        self._stop_event.wait(0.04)
                        continue

                mirrored_bgr = cv2.flip(frame_bgr, 1)
                frame_idx += 1

                face, is_live, live_prob, emb = engine.analyze_frame_for_enrollment(mirrored_bgr)
                now_m = time.monotonic()
                state_code = "searching"
                hint = "Поместите лицо в центр круга"
                active_sector = self._next_target_sector(sector_counts) if not self.append_alt else "center"
                yaw_val = 0.0
                pitch_val = 0.0

                if face is not None:
                    yaw_val = face.yaw
                    pitch_val = face.pitch
                    cur_sector = classify_pose_sector(face.yaw, face.pitch)
                    if not is_live:
                        state_code = "spoof"
                        hint = "Обнаружен экран или фото — покажите живое лицо"
                    elif face.sharpness < MIN_ENROLL_SHARPNESS:
                        state_code = "blur"
                        hint = "Слишком смазано — двигайтесь чуть плавнее"
                    elif emb is not None:
                        if self.append_alt:
                            state_code = "capturing"
                            hint = "Поверните голову чуть влево и вправо в новом образе"
                            if (now_m - last_capture_ts) >= MIN_CAPTURE_INTERVAL_SEC:
                                captured_embeddings.append(emb)
                                captured_poses.append(cur_sector)
                                sector_counts[cur_sector] = min(
                                    PRIMARY_TARGET_PER_SECTOR,
                                    sector_counts.get(cur_sector, 0) + 1,
                                )
                                last_capture_ts = now_m
                        else:
                            active_sector = self._next_target_sector(sector_counts)
                            hint = SECTOR_PROMPTS.get(active_sector, "Медленно поверните голову по кругу")
                            if sector_counts.get(cur_sector, 0) < PRIMARY_TARGET_PER_SECTOR:
                                state_code = "capturing"
                                if (now_m - last_capture_ts) >= MIN_CAPTURE_INTERVAL_SEC:
                                    captured_embeddings.append(emb)
                                    captured_poses.append(cur_sector)
                                    sector_counts[cur_sector] += 1
                                    last_capture_ts = now_m
                            else:
                                state_code = "guide"

                rgb = cv2.cvtColor(mirrored_bgr, cv2.COLOR_BGR2RGB)
                h, w, ch = rgb.shape
                qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()

                progress = min(1.0, float(len(captured_embeddings)) / max(1.0, float(target_total)))
                telemetry = {
                    "state": state_code,
                    "hint": hint,
                    "progress": progress,
                    "captured": len(captured_embeddings),
                    "target_total": target_total,
                    "sector_counts": dict(sector_counts),
                    "active_sector": active_sector,
                    "live_prob": live_prob,
                    "yaw": yaw_val,
                    "pitch": pitch_val,
                }
                self.frame_ready.emit(qimg, telemetry)

                if len(captured_embeddings) >= target_total:
                    self.scan_completed.emit(captured_embeddings, captured_poses, self.append_alt)
                    break

                self._stop_event.wait(0.035)
        finally:
            if cap is not None and cap.isOpened():
                cap.release()


class FaceIDScannerOrb(QWidget):
    TICK_COUNT = 48

    def __init__(self, theme: str = "dark", parent=None):
        super().__init__(parent)
        self.current_theme = theme
        self.setFixedSize(256, 256)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._pixmap: QPixmap | None = None
        self._progress = 0.0
        self._display_progress = 0.0
        self._state = "idle"
        self._active_sector = "center"
        self._sector_counts = {sec: 0 for sec in POSE_SECTORS}
        self._enrolled = False
        self._phase = 0.0
        self._check_progress = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def set_theme(self, theme: str):
        self.current_theme = theme
        self.update()

    def set_idle_state(self, enrolled: bool):
        self._enrolled = bool(enrolled)
        self._state = "enrolled" if enrolled else "idle"
        self._pixmap = None
        self._progress = 1.0 if enrolled else 0.0
        self._display_progress = self._progress
        self._check_progress = 1.0 if enrolled else 0.0
        self.update()

    def set_scan_complete(self):
        self._enrolled = True
        self._state = "done"
        self._progress = 1.0
        self._check_progress = 0.0
        self.update()

    def update_scan_frame(self, image: QImage, telemetry: dict):
        if image is not None and not image.isNull():
            self._pixmap = QPixmap.fromImage(image)
        self._state = str(telemetry.get("state", "searching"))
        self._progress = float(telemetry.get("progress", 0.0))
        self._active_sector = str(telemetry.get("active_sector", "center"))
        self._sector_counts = dict(telemetry.get("sector_counts", self._sector_counts))
        self.update()

    def _tick(self):
        self._phase = (self._phase + 0.065) % (math.pi * 2.0)
        self._display_progress += (self._progress - self._display_progress) * 0.18
        if self._state == "done" and self._check_progress < 1.0:
            self._check_progress = min(1.0, self._check_progress + 0.07)
        self.update()

    def _tick_sector_for_angle(self, angle_deg: float) -> str:
        norm = angle_deg % 360.0
        if 234.0 <= norm < 306.0:
            return "up"
        if 54.0 <= norm < 126.0:
            return "down"
        if 126.0 <= norm < 234.0:
            return "left"
        return "right"

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = float(self.width()), float(self.height())
        cx, cy = w * 0.5, h * 0.5
        inner_r = 88.0
        tick_r0 = 96.0
        tick_r1 = 112.0
        is_light = self.current_theme == "light"

        if self._state == "spoof":
            accent = QColor("#f43f5e")
        elif self._state in ("done", "enrolled"):
            accent = QColor("#22c55e") if is_light else QColor("#34d399")
        elif self._state == "capturing":
            accent = QColor("#10b981") if is_light else QColor("#4ade80")
        else:
            accent = QColor("#2563eb") if is_light else QColor("#f2c97d")

        glow = QRadialGradient(cx, cy, 124.0)
        glow_col = QColor(accent)
        glow_col.setAlpha(42 if is_light else 56)
        glow.setColorAt(0.55, glow_col)
        glow.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(QPointF(cx, cy), 124.0, 124.0)

        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), inner_r, inner_r)
        painter.save()
        painter.setClipPath(clip)

        if self._pixmap is not None and not self._pixmap.isNull():
            dia = int(inner_r * 2.0)
            scaled = self._pixmap.scaled(
                dia,
                dia,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = max(0, int((scaled.width() - dia) / 2))
            sy = max(0, int((scaled.height() - dia) / 2))
            painter.drawPixmap(int(cx - inner_r), int(cy - inner_r), scaled, sx, sy, dia, dia)

            if self._state == "done":
                tint = QColor(12, 24, 18, int(145 * self._check_progress))
                painter.fillRect(QRectF(cx - inner_r, cy - inner_r, dia, dia), tint)
            elif self._state == "spoof":
                tint = QColor(190, 24, 52, 85)
                painter.fillRect(QRectF(cx - inner_r, cy - inner_r, dia, dia), tint)
        else:
            bg_col = QColor(224, 232, 244, 230) if is_light else QColor(18, 17, 13, 240)
            painter.fillPath(clip, bg_col)
            self._paint_idle_face_emblem(painter, cx, cy, accent, is_light)

        painter.restore()

        rim_col = QColor(accent)
        rim_col.setAlpha(135 if self._pixmap is not None else 95)
        painter.setPen(QPen(rim_col, 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), inner_r, inner_r)

        filled_ticks = int(round(self._display_progress * self.TICK_COUNT))
        muted_col = QColor(17, 19, 24, 48) if is_light else QColor(222, 215, 196, 48)
        pulse = (math.sin(self._phase * 1.8) + 1.0) * 0.5

        for idx in range(self.TICK_COUNT):
            angle_deg = (360.0 * idx / self.TICK_COUNT) - 90.0
            rad = math.radians(angle_deg)
            cos_a = math.cos(rad)
            sin_a = math.sin(rad)

            if self._state in ("done", "enrolled"):
                is_lit = True
            elif self._state == "idle":
                is_lit = False
            else:
                is_lit = idx < filled_ticks

            tick_sector = self._tick_sector_for_angle(angle_deg)
            is_guided = (
                self._state in ("searching", "guide", "capturing", "blur")
                and self._active_sector == tick_sector
            )

            if is_lit:
                col = QColor(accent)
                col.setAlpha(240)
                width = 2.8
                r1 = tick_r1 + 2.5
            elif is_guided:
                col = QColor(accent)
                col.setAlpha(int(90 + 135 * pulse))
                width = 2.4
                r1 = tick_r1 + 1.5 * pulse
            else:
                col = muted_col
                width = 2.0
                r1 = tick_r1 - 2.0

            pen = QPen(col, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(
                QPointF(cx + cos_a * tick_r0, cy + sin_a * tick_r0),
                QPointF(cx + cos_a * r1, cy + sin_a * r1),
            )

        if self._state == "done" and self._check_progress > 0.05:
            self._paint_checkmark(painter, cx, cy, accent, self._check_progress)

    def _paint_idle_face_emblem(self, painter: QPainter, cx: float, cy: float, accent: QColor, is_light: bool):
        pulse = (math.sin(self._phase) + 1.0) * 0.5
        col = QColor(accent)
        col.setAlpha(int(175 + 65 * pulse))
        pen = QPen(col, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        s = 28.0
        c = 10.0
        painter.drawPath(self._corner_path(cx - s, cy - s, c, 1, 1))
        painter.drawPath(self._corner_path(cx + s, cy - s, c, -1, 1))
        painter.drawPath(self._corner_path(cx - s, cy + s, c, 1, -1))
        painter.drawPath(self._corner_path(cx + s, cy + s, c, -1, -1))

        if self._enrolled:
            self._paint_checkmark(painter, cx, cy, col, 1.0, scale=0.72)
        else:
            painter.drawLine(QPointF(cx - 10.0, cy - 8.0), QPointF(cx - 10.0, cy - 2.0))
            painter.drawLine(QPointF(cx + 10.0, cy - 8.0), QPointF(cx + 10.0, cy - 2.0))
            nose = QPainterPath()
            nose.moveTo(cx + 1.0, cy - 8.0)
            nose.lineTo(cx + 1.0, cy + 4.0)
            nose.lineTo(cx - 3.0, cy + 4.0)
            painter.drawPath(nose)
            mouth = QPainterPath()
            mouth.moveTo(cx - 10.0, cy + 12.0)
            mouth.quadTo(cx, cy + 20.0, cx + 10.0, cy + 12.0)
            painter.drawPath(mouth)

            scan_y = cy - 32.0 + 64.0 * pulse
            beam = QColor(accent)
            beam.setAlpha(65 if is_light else 95)
            painter.setPen(QPen(beam, 1.6))
            painter.drawLine(QPointF(cx - 42.0, scan_y), QPointF(cx + 42.0, scan_y))

    @staticmethod
    def _corner_path(x: float, y: float, length: float, dx: int, dy: int) -> QPainterPath:
        p = QPainterPath()
        p.moveTo(x + dx * length, y)
        p.lineTo(x, y)
        p.lineTo(x, y + dy * length)
        return p

    @staticmethod
    def _paint_checkmark(
        painter: QPainter,
        cx: float,
        cy: float,
        color: QColor,
        progress: float,
        scale: float = 1.0,
    ):
        pen = QPen(color, 4.2 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        p1 = QPointF(cx - 18.0 * scale, cy + 2.0 * scale)
        p2 = QPointF(cx - 5.0 * scale, cy + 15.0 * scale)
        p3 = QPointF(cx + 20.0 * scale, cy - 13.0 * scale)
        t = max(0.0, min(1.0, float(progress)))
        if t <= 0.45:
            k = t / 0.45
            mid = QPointF(p1.x() + (p2.x() - p1.x()) * k, p1.y() + (p2.y() - p1.y()) * k)
            painter.drawLine(p1, mid)
        else:
            painter.drawLine(p1, p2)
            k = (t - 0.45) / 0.55
            end = QPointF(p2.x() + (p3.x() - p2.x()) * k, p2.y() + (p3.y() - p2.y()) * k)
            painter.drawLine(p2, end)


class FaceManagerDialog(QDialog):
    photos_changed = pyqtSignal()

    def __init__(self, font_family="Arial", parent=None, theme: str = None):
        super().__init__(parent)
        self.font_family = font_family
        self.drag_position = QPoint()

        if theme:
            self.current_theme = theme
        elif parent and hasattr(parent, "current_theme"):
            self.current_theme = parent.current_theme
        elif parent and hasattr(parent, "window") and hasattr(parent.window(), "current_theme"):
            self.current_theme = parent.window().current_theme
        else:
            cfg = load_config()
            self.current_theme = cfg.get("theme", "dark")

        self.face_dir = os.path.normpath(get_user_data_path("owner_face"))
        os.makedirs(self.face_dir, exist_ok=True)
        self.engine = get_face_id_engine(reload_profile=True)
        self._scan_worker: _FaceScanWorker | None = None
        self._is_scanning = False

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(448, 566)
        self.setStyleSheet(get_main_style(self.current_theme))

        self._center_on_screen(parent)
        self.init_ui()
        self._refresh_profile_ui()

    def _center_on_screen(self, parent=None):
        if parent and hasattr(parent, "window") and parent.window() and parent.window().screen():
            screen = parent.window().screen().availableGeometry()
        else:
            screen = QGuiApplication.primaryScreen().availableGeometry()
        x = screen.x() + int((screen.width() - self.width()) / 2)
        y = screen.y() + int((screen.height() - self.height()) / 2)
        self.move(x, y)

    def _restore_parent_focus(self):
        if self.parent():
            top = self.parent().window()
            if top:
                top.activateWindow()
                top.raise_()
                top.setFocus()

    def _get_parent_vision_thread(self):
        if self.parent():
            top = self.parent().window()
            if top and hasattr(top, "vision_thread"):
                return getattr(top, "vision_thread", None)
        return None

    def _notify_presence_reload(self):
        if self.parent():
            top = self.parent().window()
            pm = getattr(top, "presence_manager", None) if top else None
            if pm and hasattr(pm, "load_owner_faces"):
                try:
                    pm.load_owner_faces()
                except Exception as exc:
                    logger.debug("PresenceManager reload skipped: %s", exc)
        self.photos_changed.emit()

    def init_ui(self):
        is_light = self.current_theme == "light"
        primary_col = "#111318" if is_light else "#f3efe4"
        sub_col = "rgba(17, 19, 24, 0.56)" if is_light else "rgba(255, 253, 231, 0.52)"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)

        title_lbl = QLabel("FACE ID · БИОМЕТРИЯ АКИРЫ")
        title_lbl.setFont(QFont(self.font_family, 11, QFont.Weight.Bold))
        title_lbl.setStyleSheet(f"color: {primary_col}; letter-spacing: 1px;")
        title_col.addWidget(title_lbl)

        sub_title = QLabel("ONNX ARCFACE • АДАПТИВНАЯ ПАМЯТЬ • АНТИСПУФИНГ")
        sub_title.setFont(QFont(self.font_family, 7))
        sub_title.setStyleSheet(f"color: {sub_col}; letter-spacing: 0.7px;")
        title_col.addWidget(sub_title)

        header.addLayout(title_col)
        header.addStretch()

        close_btn = QPushButton("✕")
        close_btn.setObjectName("CloseBtn")
        close_btn.setFixedSize(24, 24)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        header.addWidget(close_btn)
        layout.addLayout(header)

        orb_row = QHBoxLayout()
        orb_row.addStretch()
        self.scanner_orb = FaceIDScannerOrb(theme=self.current_theme, parent=self)
        orb_row.addWidget(self.scanner_orb)
        orb_row.addStretch()
        layout.addLayout(orb_row)

        self.lbl_instruction = QLabel("Настройте Face ID за 5 секунд")
        self.lbl_instruction.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_instruction.setWordWrap(True)
        self.lbl_instruction.setFont(QFont(self.font_family, 11, QFont.Weight.Bold))
        self.lbl_instruction.setStyleSheet(f"color: {primary_col};")
        layout.addWidget(self.lbl_instruction)

        self.lbl_sub_hint = QLabel("Акира запомнит ваши ракурсы, наушники и освещение с защитой от фото и экранов")
        self.lbl_sub_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sub_hint.setWordWrap(True)
        self.lbl_sub_hint.setFont(QFont(self.font_family, 8))
        self.lbl_sub_hint.setStyleSheet(f"color: {sub_col};")
        layout.addWidget(self.lbl_sub_hint)

        sectors_frame = QFrame(self)
        sectors_frame.setObjectName("BentoCell")
        sec_l = QHBoxLayout(sectors_frame)
        sec_l.setContentsMargins(8, 6, 8, 6)
        sec_l.setSpacing(4)
        self._sector_badges: dict[str, QLabel] = {}
        for sec in POSE_SECTORS:
            badge = QLabel(SECTOR_LABELS[sec])
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFont(QFont(self.font_family, 7, QFont.Weight.Bold))
            badge.setFixedHeight(22)
            sec_l.addWidget(badge, 1)
            self._sector_badges[sec] = badge
        layout.addWidget(sectors_frame)

        stats_frame = QFrame(self)
        stats_frame.setObjectName("BentoCell")
        stats_l = QHBoxLayout(stats_frame)
        stats_l.setContentsMargins(10, 7, 10, 7)
        stats_l.setSpacing(8)

        self.lbl_profile_status = QLabel("ПРОФИЛЬ НЕ НАСТРОЕН")
        self.lbl_profile_status.setObjectName("BentoStatusIdle")
        self.lbl_profile_status.setFont(QFont(self.font_family, 8, QFont.Weight.Bold))
        stats_l.addWidget(self.lbl_profile_status, 1)

        self.lbl_antispoof_badge = QLabel("🛡 АНТИСПУФИНГ ВКЛ")
        self.lbl_antispoof_badge.setObjectName("BentoStatusActive")
        self.lbl_antispoof_badge.setFont(QFont(self.font_family, 7, QFont.Weight.Bold))
        stats_l.addWidget(self.lbl_antispoof_badge)
        layout.addWidget(stats_frame)

        btn_primary_row = QHBoxLayout()
        btn_primary_row.setSpacing(8)

        self.btn_start_scan = QPushButton("НАЧАТЬ 3D-СКАН FACE ID")
        self.btn_start_scan.setObjectName("BentoActionBtn")
        self.btn_start_scan.setFixedHeight(32)
        self.btn_start_scan.setFont(QFont(self.font_family, 9, QFont.Weight.Bold))
        self.btn_start_scan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start_scan.clicked.connect(self._on_primary_scan_clicked)
        btn_primary_row.addWidget(self.btn_start_scan, 1)
        layout.addLayout(btn_primary_row)

        btn_secondary_row = QHBoxLayout()
        btn_secondary_row.setSpacing(6)

        self.btn_alt_appearance = QPushButton("+ ОБРАЗ (НАУШНИКИ / ОЧКИ)")
        self.btn_alt_appearance.setObjectName("BentoSecondaryBtn")
        self.btn_alt_appearance.setFixedHeight(26)
        self.btn_alt_appearance.setFont(QFont(self.font_family, 8))
        self.btn_alt_appearance.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_alt_appearance.clicked.connect(lambda: self._start_scan(append_alt=True))
        btn_secondary_row.addWidget(self.btn_alt_appearance, 2)

        self.btn_import_photo = QPushButton("ИЗ ФОТО")
        self.btn_import_photo.setObjectName("BentoSecondaryBtn")
        self.btn_import_photo.setFixedHeight(26)
        self.btn_import_photo.setFont(QFont(self.font_family, 8))
        self.btn_import_photo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import_photo.clicked.connect(self._import_from_photos)
        btn_secondary_row.addWidget(self.btn_import_photo, 1)

        self.btn_reset_profile = QPushButton("СБРОС")
        self.btn_reset_profile.setObjectName("BentoSecondaryBtn")
        self.btn_reset_profile.setFixedHeight(26)
        self.btn_reset_profile.setFont(QFont(self.font_family, 8))
        self.btn_reset_profile.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_profile.clicked.connect(self._reset_profile)
        btn_secondary_row.addWidget(self.btn_reset_profile, 1)

        layout.addLayout(btn_secondary_row)

    def _style_sector_badge(self, sector: str, done: bool, active: bool = False):
        badge = self._sector_badges.get(sector)
        if badge is None:
            return
        is_light = self.current_theme == "light"
        if done:
            bg = "rgba(34, 197, 94, 0.18)" if is_light else "rgba(52, 211, 153, 0.22)"
            fg = "#15803d" if is_light else "#6ee7b7"
            border = "rgba(34, 197, 94, 0.45)" if is_light else "rgba(52, 211, 153, 0.50)"
        elif active:
            bg = "rgba(37, 99, 235, 0.16)" if is_light else "rgba(242, 201, 125, 0.20)"
            fg = "#1d4ed8" if is_light else "#f2c97d"
            border = "rgba(37, 99, 235, 0.45)" if is_light else "rgba(242, 201, 125, 0.55)"
        else:
            bg = "rgba(17, 19, 24, 0.05)" if is_light else "rgba(255, 253, 231, 0.05)"
            fg = "rgba(17, 19, 24, 0.42)" if is_light else "rgba(255, 253, 231, 0.38)"
            border = "rgba(17, 19, 24, 0.10)" if is_light else "rgba(255, 253, 231, 0.10)"
        badge.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {border}; border-radius: 6px; padding: 0 4px;"
        )

    def _refresh_profile_ui(self):
        stats = self.engine.get_profile_stats()
        enrolled = stats["enrolled"]
        anchors = stats["anchor_count"]
        adaptive = stats["adaptive_count"]
        poses = set(stats["poses"])

        if not self._is_scanning:
            self.scanner_orb.set_idle_state(enrolled=enrolled)

        for sec in POSE_SECTORS:
            self._style_sector_badge(sec, done=(sec in poses or (enrolled and not poses)), active=False)

        if enrolled:
            self.lbl_profile_status.setText(f"АКТИВЕН • {anchors} баз. + {adaptive} адапт.")
            self.lbl_profile_status.setObjectName("BentoStatusActive")
            self.lbl_instruction.setText("Face ID настроен и защищён")
            self.lbl_sub_hint.setText(
                "Акира автоматически адаптируется к свету и аксессуарам. Можете добавить доп. образ в наушниках или очках."
            )
            self.btn_start_scan.setText("ПЕРЕСКАНИРОВАТЬ FACE ID")
            self.btn_alt_appearance.setEnabled(True)
            self.btn_reset_profile.setEnabled(True)
        else:
            self.lbl_profile_status.setText("ПРОФИЛЬ НЕ НАСТРОЕН")
            self.lbl_profile_status.setObjectName("BentoStatusIdle")
            self.lbl_instruction.setText("Настройте Face ID за 5 секунд")
            self.lbl_sub_hint.setText(
                "Нажмите «Начать», посмотрите в камеру и плавно поверните голову по подсказкам — как в Apple Face ID."
            )
            self.btn_start_scan.setText("НАЧАТЬ 3D-СКАН FACE ID")
            self.btn_alt_appearance.setEnabled(False)
            self.btn_reset_profile.setEnabled(False)

        self.lbl_profile_status.style().unpolish(self.lbl_profile_status)
        self.lbl_profile_status.style().polish(self.lbl_profile_status)

    def _on_primary_scan_clicked(self):
        if self._is_scanning:
            self._stop_scan()
            self._refresh_profile_ui()
        else:
            self._start_scan(append_alt=False)

    def _start_scan(self, append_alt: bool = False):
        self._stop_scan()
        self._is_scanning = True
        self.btn_start_scan.setText("ОСТАНОВИТЬ СКАН")
        self.btn_alt_appearance.setEnabled(False)
        self.btn_import_photo.setEnabled(False)
        self.btn_reset_profile.setEnabled(False)

        self.lbl_instruction.setText(
            "Наденьте наушники / очки и посмотрите в камеру" if append_alt else "Смотрите прямо в камеру"
        )
        self.lbl_sub_hint.setText("Инициализация камеры и ONNX-детектора...")
        for sec in POSE_SECTORS:
            self._style_sector_badge(sec, done=False, active=(sec == "center"))

        self._scan_worker = _FaceScanWorker(
            append_alt=append_alt,
            vision_thread=self._get_parent_vision_thread(),
            parent=self,
        )
        self._scan_worker.frame_ready.connect(self._on_scan_frame)
        self._scan_worker.scan_completed.connect(self._on_scan_completed)
        self._scan_worker.camera_error.connect(self._on_camera_error)
        self._scan_worker.start()

    def _stop_scan(self):
        self._is_scanning = False
        if self._scan_worker is not None:
            try:
                self._scan_worker.stop()
            except Exception as exc:
                logger.debug("FaceScanWorker stop skipped: %s", exc)
            self._scan_worker = None
        self.btn_import_photo.setEnabled(True)

    def _on_scan_frame(self, image: QImage, telemetry: dict):
        if not self._is_scanning:
            return
        self.scanner_orb.update_scan_frame(image, telemetry)
        hint = str(telemetry.get("hint") or "")
        if hint:
            self.lbl_instruction.setText(hint)
        captured = int(telemetry.get("captured", 0))
        target = max(1, int(telemetry.get("target_total", 10)))
        live_prob = float(telemetry.get("live_prob", 0.0))
        pct = int(round((captured / float(target)) * 100.0))
        self.lbl_sub_hint.setText(f"Прогресс: {pct}% ({captured}/{target}) • Антиспуфинг: {int(round(live_prob * 100))}%")

        sec_counts = telemetry.get("sector_counts", {})
        active_sec = str(telemetry.get("active_sector", "center"))
        for sec in POSE_SECTORS:
            is_done = int(sec_counts.get(sec, 0)) >= PRIMARY_TARGET_PER_SECTOR
            self._style_sector_badge(sec, done=is_done, active=(not is_done and sec == active_sec))

    def _on_scan_completed(self, embeddings: list, poses: list, append_alt: bool):
        self._stop_scan()
        saved = self.engine.save_enrollment(
            embeddings=embeddings,
            poses=poses,
            append_alt_appearance=append_alt,
        )
        self.scanner_orb.set_scan_complete()
        self.lbl_instruction.setText("Face ID успешно настроен!" if not append_alt else "Дополнительный образ добавлен!")
        self.lbl_sub_hint.setText(f"Сохранено эталонных шаблонов: {saved}. Акира теперь узнаёт вас с защитой от фото.")
        self._notify_presence_reload()
        QTimer.singleShot(1400, self._refresh_profile_ui)

    def _on_camera_error(self, message: str):
        self._stop_scan()
        self._refresh_profile_ui()
        self.lbl_instruction.setText("Камера не обнаружена")
        self.lbl_sub_hint.setText(message)

    def _import_from_photos(self):
        files = open_files_dialog(
            self,
            "Выбор фотографий владельца",
            "",
            "Изображения (*.png *.jpg *.jpeg *.webp *.bmp);;Все файлы (*)",
        )
        if not files:
            return
        added = self.engine.import_photo_files(list(files))
        if added > 0:
            self.scanner_orb.set_scan_complete()
            self.lbl_instruction.setText(f"Импортировано шаблонов: +{added}")
            self.lbl_sub_hint.setText("Эмбеддинги ArcFace успешно добавлены в профиль Face ID.")
            self._notify_presence_reload()
            QTimer.singleShot(1200, self._refresh_profile_ui)
        else:
            self.lbl_instruction.setText("Лицо на выбранных фото не найдено")
            self.lbl_sub_hint.setText("Выберите более чёткие фото анфас или используйте 3D-скан с камеры.")

    def _reset_profile(self):
        self._stop_scan()
        self.engine.reset_profile(remove_legacy_photos=True)
        self._refresh_profile_ui()
        self._notify_presence_reload()

    def reject(self):
        self._stop_scan()
        self._restore_parent_focus()
        super().reject()

    def accept(self):
        self._stop_scan()
        self._restore_parent_focus()
        super().accept()

    def closeEvent(self, event):
        self._stop_scan()
        self.reject()
        event.accept()

    def mousePressEvent(self, event):
        from gui.ui_helpers import handle_drag_press
        handle_drag_press(self, event)

    def mouseMoveEvent(self, event):
        from gui.ui_helpers import handle_drag_move
        handle_drag_move(self, event)

    def mouseReleaseEvent(self, event):
        from gui.ui_helpers import handle_drag_release
        handle_drag_release(self, event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 14, 14)

        if self.current_theme == "light":
            painter.fillPath(path, QColor(238, 242, 248, 252))
            pen = QPen(QColor("#111318"), 1.5)
        else:
            painter.fillPath(path, QColor(8, 8, 5, 248))
            pen = QPen(QColor("#78735f"), 1.2)

        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
