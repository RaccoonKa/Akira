import os
import io
import time
import json
import uuid
import qrcode
from pathlib import Path
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton
)
from PyQt6.QtCore import Qt, QTimer, QRectF, QPoint, QUrl
from PyQt6.QtGui import (
    QPainter, QColor, QPen, QPainterPath, QFont, QPixmap, QDesktopServices, QGuiApplication
)
from core.logger import get_logger
from core.utils.config import get_user_data_path, load_config
from services.telegram.telegram_bot import register_pairing_token
from gui.styles import get_main_style

logger = get_logger("telegram_pair")

BOT_USERNAME = "ai_aki_bot"


class TelegramPairDialog(QDialog):
    def __init__(self, font_family: str, parent=None, theme: str = None):
        super().__init__(parent)
        self.font_family = font_family
        self.drag_position = QPoint()
        self.session_path = Path(get_user_data_path("telegram", "pairing_session.json"))

        if theme:
            self.current_theme = theme
        elif parent and hasattr(parent, 'current_theme'):
            self.current_theme = parent.current_theme
        elif parent and hasattr(parent, 'window') and hasattr(parent.window(), 'current_theme'):
            self.current_theme = parent.window().current_theme
        else:
            cfg = load_config()
            self.current_theme = cfg.get("theme", "dark")

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(380, 550)
        self.setStyleSheet(get_main_style(self.current_theme))

        self.token = uuid.uuid4().hex[:10]
        self.link = f"https://t.me/{BOT_USERNAME}?start={self.token}"
        self.expires_at = time.time() + 300

        self._init_session_file()
        register_pairing_token(self.token, self.expires_at)

        self._center_on_screen(parent)
        self.init_ui()

        self.retry_register_count = 0
        self.retry_timer = QTimer(self)
        self.retry_timer.timeout.connect(self._retry_registration)
        self.retry_timer.start(800)

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._check_pairing_status)
        self.poll_timer.start(1000)

    def _retry_registration(self):
        register_pairing_token(self.token, self.expires_at)
        self.retry_register_count += 1
        if self.retry_register_count >= 5:
            self.retry_timer.stop()

    def _center_on_screen(self, parent=None):
        if parent and hasattr(parent, 'window') and parent.window() and parent.window().screen():
            screen = parent.window().screen().availableGeometry()
        else:
            screen = QGuiApplication.primaryScreen().availableGeometry()

        x = screen.x() + (screen.width() - self.width()) // 2
        y = screen.y() + (screen.height() - self.height()) // 2
        self.move(x, y)

    def _restore_parent_focus(self):
        if self.parent():
            top = self.parent().window()
            if top:
                top.activateWindow()
                top.raise_()
                top.setFocus()

    def _init_session_file(self):
        os.makedirs(self.session_path.parent, exist_ok=True)
        legacy_path = Path(get_user_data_path("pairing_session.json"))
        if legacy_path != self.session_path and legacy_path.exists():
            try:
                legacy_path.unlink()
            except Exception as e:
                logger.debug("Legacy pairing_session removal skipped: %s", e)
        session_data = {
            "token": self.token,
            "expires_at": self.expires_at,
            "status": "pending"
        }
        with open(self.session_path, "w", encoding="utf-8") as f:
            json.dump(session_data, f, ensure_ascii=False, indent=4)

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title_lbl = QLabel("Привязка Telegram")
        title_lbl.setFont(QFont(self.font_family, 13, QFont.Weight.Bold))
        title_color = "#111318" if self.current_theme == "light" else "#ded7c4"
        title_lbl.setStyleSheet(f"color: {title_color}; letter-spacing: 0.5px;")
        header.addWidget(title_lbl)
        header.addStretch()

        close_btn = QPushButton("✕")
        close_btn.setObjectName("CloseBtn")
        close_btn.setFixedSize(24, 24)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.reject)
        header.addWidget(close_btn)
        layout.addLayout(header)

        desc_lbl = QLabel("Отсканируй QR-код камерой смартфона или нажми кнопку для перехода в бота:")
        desc_lbl.setFont(QFont(self.font_family, 10))
        desc_lbl.setWordWrap(True)
        desc_color = "rgba(17, 19, 24, 0.75)" if self.current_theme == "light" else "#fffde7"
        desc_lbl.setStyleSheet(f"color: {desc_color};")
        layout.addWidget(desc_lbl)

        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setPixmap(self._generate_qr_pixmap())
        layout.addWidget(self.qr_label)

        open_btn = QPushButton("ОТКРЫТЬ В TELEGRAM")
        open_btn.setObjectName("BentoActionBtn")
        open_btn.setFont(QFont(self.font_family, 10, QFont.Weight.Bold))
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setFixedHeight(34)
        open_btn.clicked.connect(self._open_telegram_link)
        layout.addWidget(open_btn)

        link_color = "#0066cc" if self.current_theme == "light" else "#ded7c4"
        link_lbl = QLabel(f'<a href="{self.link}" style="color: {link_color}; text-decoration: underline;">Прямая ссылка на привязку</a>')
        link_lbl.setFont(QFont(self.font_family, 9))
        link_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        link_lbl.setOpenExternalLinks(True)
        layout.addWidget(link_lbl)

        self.approval_notice_lbl = QLabel(
            "⚠ Доступ к боту выдаётся вручную: после нажатия «Старт» заявка отправится "
            "разработчику, и подключение заработает только после его одобрения."
        )
        self.approval_notice_lbl.setFont(QFont(self.font_family, 9))
        self.approval_notice_lbl.setWordWrap(True)
        if self.current_theme == "light":
            notice_style = (
                "color: #92400e; background-color: rgba(245, 158, 11, 0.14); "
                "border: 1px solid rgba(217, 119, 6, 0.35); border-radius: 8px; padding: 6px 8px;"
            )
        else:
            notice_style = (
                "color: #fde68a; background-color: rgba(251, 191, 36, 0.12); "
                "border: 1px solid rgba(251, 191, 36, 0.32); border-radius: 8px; padding: 6px 8px;"
            )
        self.approval_notice_lbl.setStyleSheet(notice_style)
        layout.addWidget(self.approval_notice_lbl)

        self.status_lbl = QLabel("Ожидание нажатия кнопки 'Старт'...")
        self.status_lbl.setFont(QFont(self.font_family, 10))
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_color = "rgba(17, 19, 24, 0.65)" if self.current_theme == "light" else "#ded7c4"
        self.status_lbl.setStyleSheet(f"color: {status_color};")
        layout.addWidget(self.status_lbl)

    def _open_telegram_link(self):
        if self.link:
            QDesktopServices.openUrl(QUrl(self.link))

    def _generate_qr_pixmap(self) -> QPixmap:
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=5,
            border=2
        )
        qr.add_data(self.link)
        qr.make(fit=True)

        img = qr.make_image(fill_color="#111318", back_color="#ffffff")
        buffer = io.BytesIO()
        img.save(buffer, format="PNG")

        pixmap = QPixmap()
        pixmap.loadFromData(buffer.getvalue())
        return pixmap

    def _check_pairing_status(self):
        if time.time() > self.expires_at:
            self.status_lbl.setText("✕ Время действия истекло")
            err_col = "#e53935" if self.current_theme == "light" else "#ff5252"
            self.status_lbl.setStyleSheet(f"color: {err_col};")
            self.poll_timer.stop()
            self.retry_timer.stop()
            return

        if self.session_path.exists():
            try:
                with open(self.session_path, "r", encoding="utf-8") as f:
                    session = json.load(f)
                status = session.get("status")
                if status == "approval_pending":
                    self.status_lbl.setText("⏳ Ожидание подтверждения доступа Создателем...")
                    wait_col = "#d97706" if self.current_theme == "light" else "#fbbf24"
                    self.status_lbl.setStyleSheet(f"color: {wait_col}; font-weight: bold;")
                    self.retry_timer.stop()
                elif status == "rejected":
                    self.status_lbl.setText("❌ Заявка на подключение отклонена Создателем")
                    err_col = "#e53935" if self.current_theme == "light" else "#ff5252"
                    self.status_lbl.setStyleSheet(f"color: {err_col}; font-weight: bold;")
                    self.poll_timer.stop()
                    self.retry_timer.stop()
                elif status == "paired":
                    user_name = session.get("user_name", "")
                    self.status_lbl.setText(f"✓ Успешно привязано к {user_name}!")
                    succ_col = "#2e7d32" if self.current_theme == "light" else "#4caf50"
                    self.status_lbl.setStyleSheet(f"color: {succ_col}; font-weight: bold;")
                    self.poll_timer.stop()
                    self.retry_timer.stop()
                    QTimer.singleShot(1200, self.accept)
            except Exception as e:
                logger.debug("Pairing session poll read failed: %s", e)

    def reject(self):
        self.retry_timer.stop()
        self.poll_timer.stop()
        self._restore_parent_focus()
        super().reject()

    def accept(self):
        self.retry_timer.stop()
        self.poll_timer.stop()
        self._restore_parent_focus()
        super().accept()

    def closeEvent(self, event):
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
        rect = QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)

        if self.current_theme == "light":
            painter.fillPath(path, QColor(238, 242, 248, 252))
            pen_border = QPen(QColor("#111318"), 1.5)
        else:
            painter.fillPath(path, QColor(8, 8, 5, 248))
            pen_border = QPen(QColor("#78735f"), 1.4)

        painter.setPen(pen_border)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)