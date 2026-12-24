import time
import cv2
import numpy as np
from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from core.logger import get_logger
from core.vision.face_id_engine import (
    FaceIDEngine,
    FaceVerificationResult,
    get_face_id_engine,
)

logger = get_logger("presence_manager")


class PresenceManager(QObject):
    user_left = pyqtSignal()
    user_returned = pyqtSignal()
    unknown_user_detected = pyqtSignal()
    spoof_detected = pyqtSignal()

    def __init__(self, timeout_seconds=300, parent=None, engine: FaceIDEngine | None = None):
        super().__init__(parent)
        self.timeout_seconds = timeout_seconds
        self.is_present = True
        self.unknown_count = 0
        self.unknown_cooldown = 0
        self.spoof_streak = 0
        self.ignore_until = 0.0
        self.last_verification: FaceVerificationResult | None = None

        self.engine = engine if engine is not None else get_face_id_engine(reload_profile=False)

        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._check_timeout)
        self.time_counter = 0

        self.load_owner_faces()

    @property
    def owner_encodings(self) -> list[np.ndarray]:
        anchors = self.engine.anchor_embeddings
        if anchors.shape[0] == 0:
            return []
        return [anchors[i] for i in range(anchors.shape[0])]

    def set_manual_absence(self, grace_period=12):
        self.is_present = False
        self.time_counter = 0
        self.ignore_until = time.time() + grace_period
        self.timer.stop()

    def load_owner_faces(self):
        try:
            loaded = self.engine.load_profile(sync_legacy_photos=True)
            stats = self.engine.get_profile_stats()
            if loaded:
                logger.info(
                    "[PresenceManager]: ONNX Face ID готов (базовых: %d, адаптивных: %d)",
                    stats["anchor_count"],
                    stats["adaptive_count"],
                )
            else:
                logger.info("[PresenceManager]: Профиль Face ID пока не настроен")
        except Exception as exc:
            logger.error("[PresenceManager]: Ошибка загрузки профиля Face ID: %s", exc)

    def verify_faces_bgr(self, frame_bgr: np.ndarray) -> tuple[bool, bool]:
        try:
            res = self.engine.verify_frame(
                frame_bgr,
                enable_antispoof=True,
                enable_adaptive=True,
            )
            self.last_verification = res

            if res.spoof_detected:
                self.spoof_streak += 1
                if self.spoof_streak >= 2:
                    logger.warning(
                        "[PresenceManager]: Антиспуфинг отклонил лицо (liveness=%.3f, sim=%.3f)",
                        res.liveness_score,
                        res.similarity,
                    )
                    self.spoof_detected.emit()
                    return True, False
                return True, True

            self.spoof_streak = 0
            return res.face_detected, res.is_owner
        except Exception as exc:
            logger.error("ОШИБКА В РАСПОЗНАВАНИИ ЛИЦА: %s", exc)
            return False, False

    def verify_faces(self, frame_rgb: np.ndarray) -> tuple[bool, bool]:
        if frame_rgb is None or frame_rgb.size == 0:
            return False, False
        frame_bgr = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
        return self.verify_faces_bgr(frame_bgr)

    def process_face_status(self, face_detected: bool, is_owner: bool = True):
        if time.time() < self.ignore_until:
            return

        if self.unknown_cooldown > 0:
            self.unknown_cooldown -= 1

        if face_detected:
            if not is_owner and self.engine.has_profile():
                self.unknown_count += 1
                if self.unknown_count >= 3 and self.unknown_cooldown == 0:
                    self.unknown_count = 0
                    self.unknown_cooldown = 900
                    self.unknown_user_detected.emit()
            else:
                self.time_counter = 0
                self.unknown_count = 0

                if not self.is_present:
                    self.is_present = True
                    self.user_returned.emit()
                    self.timer.stop()
        else:
            self.unknown_count = 0
            if self.is_present and not self.timer.isActive():
                self.timer.start()

    def _check_timeout(self):
        self.time_counter += 1
        if self.time_counter >= self.timeout_seconds:
            self.is_present = False
            self.user_left.emit()
            self.timer.stop()
