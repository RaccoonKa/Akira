from http.server import HTTPServer
import os
import threading
import webbrowser
from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame, QLineEdit
)
from PyQt6.QtCore import Qt, pyqtSignal, QPoint, QRectF, QTimer, QThread
from PyQt6.QtGui import QPainter, QPen, QColor, QFont, QPainterPath, QGuiApplication
from spotipy.cache_handler import CacheFileHandler
from spotipy.oauth2 import RequestHandler, SpotifyPKCE
from core.logger import get_logger
from core.utils.config import load_config, save_config, get_user_data_path
from gui.styles import get_main_style
from services.spotify.spotify_manager import (
    SPOTIFY_DASHBOARD_URL,
    SPOTIFY_REDIRECT_URI,
    SPOTIFY_SCOPES,
    SpotifyManager,
)

logger = get_logger("spotify_auth")


class _ReusableCallbackServer(HTTPServer):
    allow_reuse_address = True


class SpotifyAuthWorker(QThread):
    auth_success = pyqtSignal()
    auth_error = pyqtSignal(str)

    def __init__(self, client_id, parent=None):
        super().__init__(parent)
        self.client_id = client_id
        self.is_running = True

    def run(self):
        server = None
        try:
            cache_dir = get_user_data_path("cache")
            os.makedirs(cache_dir, exist_ok=True)
            cache_path = os.path.join(cache_dir, ".spotify_cache")
            auth_manager = SpotifyPKCE(
                client_id=self.client_id,
                redirect_uri=SPOTIFY_REDIRECT_URI,
                scope=SPOTIFY_SCOPES,
                cache_handler=CacheFileHandler(cache_path=cache_path),
                open_browser=False,
                requests_timeout=8,
            )
            auth_url = auth_manager.get_authorize_url()

            server = _ReusableCallbackServer(("127.0.0.1", 8888), RequestHandler)
            server.timeout = 0.25
            server.auth_code = None
            server.auth_token_form = None
            server.error = None
            server.state = None

            threading.Thread(target=webbrowser.open, args=(auth_url,), daemon=True).start()

            while self.is_running:
                server.handle_request()
                if server.auth_code is not None or server.error is not None:
                    break

            if not self.is_running:
                return

            if auth_manager.state is not None and server.state != auth_manager.state:
                self.auth_error.emit("Ошибка проверки состояния авторизации (state mismatch).")
                return

            if server.error is not None:
                self.auth_error.emit(SpotifyManager.format_auth_error(server.error))
                return

            if not server.auth_code:
                self.auth_error.emit("Не удалось получить код авторизации.")
                return

            token_info = auth_manager.get_access_token(code=server.auth_code, check_cache=False)
            if token_info and self.is_running:
                self.auth_success.emit()
            elif self.is_running:
                self.auth_error.emit("Не удалось получить токен авторизации.")
        except Exception as e:
            logger.warning("Spotify auth error: %s", e)
            if self.is_running:
                self.auth_error.emit(SpotifyManager.format_auth_error(e))
        finally:
            if server is not None:
                try:
                    server.server_close()
                except Exception:
                    pass

    def stop(self):
        self.is_running = False


class SpotifyAuthDialog(QDialog):
    auth_completed = pyqtSignal()

    def __init__(self, font_family="Arial", parent=None, theme: str = None):
        super().__init__(parent)
        self.font_family = font_family
        self.drag_position = QPoint()
        self.worker = None

        if theme:
            self.current_theme = theme
        elif parent and hasattr(parent, "current_theme"):
            self.current_theme = parent.current_theme
        elif parent and hasattr(parent, "window") and hasattr(parent.window(), "current_theme"):
            self.current_theme = parent.window().current_theme
        else:
            cfg = load_config()
            self.current_theme = cfg.get("theme", "dark")

        cfg = load_config()
        self.client_id = (
            str(cfg.get("api_keys", {}).get("spotify_client_id", "") or "").strip()
            or str(os.environ.get("AKIRA_SPOTIFY_CLIENT_ID", "") or "").strip()
        )
        self._initial_client_id = self.client_id

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(460, 440)
        self.setStyleSheet(get_main_style(self.current_theme))

        self._center_on_screen(parent)
        self.init_ui()

    def _center_on_screen(self, parent=None):
        if parent and hasattr(parent, "window") and parent.window() and parent.window().screen():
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

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title_lbl = QLabel("Вход в Spotify (PKCE)")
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

        guide_card = QFrame()
        guide_card.setObjectName("BentoCard")
        guide_layout = QVBoxLayout(guide_card)
        guide_layout.setContentsMargins(12, 10, 12, 10)
        guide_layout.setSpacing(6)

        lbl_steps_title = QLabel("БЫСТРАЯ НАСТРОЙКА (3 ШАГА):")
        lbl_steps_title.setObjectName("BentoSectionTitle")
        lbl_steps_title.setFont(QFont(self.font_family, 9, QFont.Weight.Bold))
        guide_layout.addWidget(lbl_steps_title)

        desc_color = "rgba(17, 19, 24, 0.78)" if self.current_theme == "light" else "rgba(255, 253, 231, 0.76)"
        self.desc_lbl = QLabel(
            "1. Открой Spotify Dashboard -> Create app (отметь Web API).\n"
            "2. В поле Redirect URI вставь адрес ниже и сохрани.\n"
            "3. Скопируй Client ID сюда и нажми «Войти через браузер»."
        )
        self.desc_lbl.setFont(QFont(self.font_family, 9))
        self.desc_lbl.setStyleSheet(f"color: {desc_color};")
        self.desc_lbl.setWordWrap(True)
        guide_layout.addWidget(self.desc_lbl)

        from gui.ui_helpers import get_monospace_font

        uri_row = QHBoxLayout()
        uri_row.setSpacing(6)
        self.uri_display = QLineEdit(SPOTIFY_REDIRECT_URI)
        self.uri_display.setObjectName("SettingInput")
        self.uri_display.setReadOnly(True)
        self.uri_display.setFont(get_monospace_font(9))
        uri_row.addWidget(self.uri_display, 1)

        self.copy_uri_btn = QPushButton("КОПИРОВАТЬ URI")
        self.copy_uri_btn.setObjectName("BentoActionBtn")
        self.copy_uri_btn.setFixedHeight(28)
        self.copy_uri_btn.setFont(QFont(self.font_family, 8, QFont.Weight.Bold))
        self.copy_uri_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_uri_btn.clicked.connect(self._copy_redirect_uri)
        uri_row.addWidget(self.copy_uri_btn)
        guide_layout.addLayout(uri_row)

        self.open_dashboard_btn = QPushButton("ОТКРЫТЬ SPOTIFY DASHBOARD ↗")
        self.open_dashboard_btn.setObjectName("BentoActionBtn")
        self.open_dashboard_btn.setFixedHeight(28)
        self.open_dashboard_btn.setFont(QFont(self.font_family, 8, QFont.Weight.Bold))
        self.open_dashboard_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_dashboard_btn.clicked.connect(
            lambda: threading.Thread(target=webbrowser.open, args=(SPOTIFY_DASHBOARD_URL,), daemon=True).start()
        )
        guide_layout.addWidget(self.open_dashboard_btn)

        layout.addWidget(guide_card)

        self.card = QFrame()
        self.card.setObjectName("BentoCard")
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(12, 10, 12, 10)
        card_layout.setSpacing(6)

        lbl_cid = QLabel("SPOTIFY CLIENT ID:")
        lbl_cid.setObjectName("BentoSectionTitle")
        lbl_cid.setFont(QFont(self.font_family, 9, QFont.Weight.Bold))
        card_layout.addWidget(lbl_cid)

        self.client_id_input = QLineEdit()
        self.client_id_input.setObjectName("SettingInput")
        self.client_id_input.setFont(get_monospace_font(10))
        self.client_id_input.setPlaceholderText("Вставь 32-символьный Client ID...")
        self.client_id_input.setText(self.client_id)
        card_layout.addWidget(self.client_id_input)

        layout.addWidget(self.card)

        self.status_lbl = QLabel("Нажми «Войти через браузер» для авторизации")
        self.status_lbl.setFont(QFont(self.font_family, 9, QFont.Weight.Bold))
        status_color = "rgba(17, 19, 24, 0.65)" if self.current_theme == "light" else "rgba(255, 253, 231, 0.65)"
        self.status_lbl.setStyleSheet(f"color: {status_color};")
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.auth_btn = QPushButton("ВОЙТИ ЧЕРЕЗ БРАУЗЕР")
        self.auth_btn.setObjectName("BentoActionBtn")
        self.auth_btn.setFixedHeight(34)
        self.auth_btn.setFont(QFont(self.font_family, 10, QFont.Weight.Bold))
        self.auth_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auth_btn.clicked.connect(self._on_auth_clicked)
        btn_row.addWidget(self.auth_btn)

        layout.addLayout(btn_row)

    def _copy_redirect_uri(self):
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(SPOTIFY_REDIRECT_URI)
        self.copy_uri_btn.setText("СКОПИРОВАНО ✓")
        QTimer.singleShot(1600, lambda: self.copy_uri_btn.setText("КОПИРОВАТЬ URI"))

    def _stop_worker(self):
        if self.worker is not None:
            self.worker.stop()
            if self.worker.isRunning():
                self.worker.wait(1200)
            if not self.worker.isRunning():
                self.worker.deleteLater()
                self.worker = None
            else:
                self.worker.setParent(None)
                self.worker.finished.connect(self.worker.deleteLater)
                self.worker = None

    def _on_auth_clicked(self):
        cid = self.client_id_input.text().strip()
        valid, err_msg = SpotifyManager.validate_client_id(cid)
        if not valid:
            self.status_lbl.setText(f"✕ {err_msg}")
            err_col = "#e53935" if self.current_theme == "light" else "#ff5252"
            self.status_lbl.setStyleSheet(f"color: {err_col};")
            return

        if cid != self._initial_client_id:
            SpotifyManager().disconnect()
            self._initial_client_id = cid

        self._stop_worker()

        self.client_id = cid
        cfg = load_config()
        if "api_keys" not in cfg:
            cfg["api_keys"] = {}
        cfg["api_keys"]["spotify_client_id"] = cid
        save_config(cfg)

        self.status_lbl.setText("Ожидаю подтверждения в браузере...")
        col = "#111318" if self.current_theme == "light" else "#ded7c4"
        self.status_lbl.setStyleSheet(f"color: {col};")
        self.auth_btn.setEnabled(False)

        self.worker = SpotifyAuthWorker(self.client_id, self)
        self.worker.auth_success.connect(self._on_auth_success)
        self.worker.auth_error.connect(self._on_auth_error)
        self.worker.start()

    def _on_auth_success(self):
        self.status_lbl.setText("✓ Spotify успешно подключен! Закрываю...")
        succ_col = "#00c853" if self.current_theme == "light" else "#00e676"
        self.status_lbl.setStyleSheet(f"color: {succ_col};")
        self.auth_completed.emit()
        QTimer.singleShot(1400, self.accept)

    def _on_auth_error(self, err):
        self.status_lbl.setText(f"✕ {err}" if err else "✕ Ошибка авторизации")
        err_col = "#e53935" if self.current_theme == "light" else "#ff5252"
        self.status_lbl.setStyleSheet(f"color: {err_col};")
        self.auth_btn.setEnabled(True)

    def reject(self):
        self._stop_worker()
        self._restore_parent_focus()
        super().reject()

    def accept(self):
        self._stop_worker()
        self._restore_parent_focus()
        super().accept()

    def closeEvent(self, event):
        self._stop_worker()
        self._restore_parent_focus()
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
        path.addRoundedRect(rect, 12, 12)

        if self.current_theme == "light":
            painter.fillPath(path, QColor(238, 242, 248, 252))
            pen = QPen(QColor("#111318"), 1.5)
        else:
            painter.fillPath(path, QColor(8, 8, 5, 248))
            pen = QPen(QColor("#78735f"), 1.2)

        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
