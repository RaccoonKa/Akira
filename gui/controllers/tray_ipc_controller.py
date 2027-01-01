import sys
from PyQt6.QtCore import QObject, Qt
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon
from core.logger import get_logger
from gui.components.tray import SystemTray

logger = get_logger("tray_ipc_controller")

DEFAULT_IPC_SERVER_NAME = "AkiraVoiceAssistant_SingleInstance_IPC"


def _get_win32_user32():
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        return ctypes.windll.user32
    except Exception as e:
        logger.debug("Win32 user32 handle unavailable: %s", e)
        return None


def _raise_win32_hwnd(widget) -> None:
    user32 = _get_win32_user32()
    if not user32 or not hasattr(widget, "winId"):
        return
    try:
        hwnd = int(widget.winId())
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception as e:
        logger.debug("Win32 bring_to_front skipped: %s", e)


class TrayIpcController(QObject):
    """Coordinates system tray, global hotkey lifecycle, and single-instance IPC."""

    _active_main_window = None

    @classmethod
    def get_active_window(cls):
        return cls._active_main_window

    def __init__(
        self,
        main_window=None,
        app=None,
        server_name: str = DEFAULT_IPC_SERVER_NAME,
        parent=None,
    ):
        super().__init__(parent)
        self.main_window = main_window
        self.app = app
        self.server_name = str(server_name or DEFAULT_IPC_SERVER_NAME)
        self.tray_icon = None
        self.ipc_server = None
        self._registered_hotkeys = []
        if main_window is not None:
            TrayIpcController._active_main_window = main_window
            self._attach_desktop_clipboard(app)

    def _attach_desktop_clipboard(self, app=None) -> None:
        try:
            from services.desktop_control.clipboard_tools import desktop_clipboard
            desktop_clipboard.attach_qt_clipboard(app or self.app or QApplication.instance())
        except Exception as exc:
            logger.debug("Desktop clipboard hook skipped: %s", exc)

    def attach_window(self, main_window, app=None) -> None:
        self.main_window = main_window
        if app is not None:
            self.app = app
        if main_window is not None:
            TrayIpcController._active_main_window = main_window
            main_window.tray_ipc_controller = self
            if not hasattr(main_window, "tray_icon") or main_window.tray_icon is None:
                main_window.tray_icon = self.tray_icon
        self._attach_desktop_clipboard(app)

    def setup_tray(self, app=None):
        if self.main_window is None:
            return None
        target_app = app or self.app or QApplication.instance()
        if target_app is None:
            return None
        self.app = target_app
        if self.tray_icon is None:
            self.tray_icon = SystemTray(self.main_window, target_app)
        self.main_window.tray_icon = self.tray_icon
        try:
            self.tray_icon.show()
        except Exception as e:
            logger.debug("Tray icon show skipped: %s", e)
        return self.tray_icon

    def on_tray_activated(self, reason) -> None:
        if self.tray_icon is not None and hasattr(self.tray_icon, "on_tray_activated"):
            self.tray_icon.on_tray_activated(reason)

    def show_tray_message(
        self,
        title: str,
        message: str,
        icon=None,
        timeout_ms: int = 6000,
    ) -> bool:
        tray = self.tray_icon
        if tray is None and self.main_window is not None:
            try:
                tray = self.main_window.findChild(QSystemTrayIcon)
            except Exception as e:
                logger.debug("Tray lookup failed: %s", e)
                tray = None
        if tray is None or not QSystemTrayIcon.supportsMessages():
            return False
        msg_icon = QSystemTrayIcon.MessageIcon.Warning if icon is None else icon
        try:
            tray.showMessage(str(title), str(message), msg_icon, int(timeout_ms))
            return True
        except Exception as e:
            logger.debug("Tray notification skipped: %s", e)
            return False

    def hide_tray(self) -> None:
        if self.tray_icon is not None:
            try:
                self.tray_icon.hide()
            except Exception as e:
                logger.debug("Tray icon hide skipped: %s", e)
            self.tray_icon = None
        if self.main_window is not None and hasattr(self.main_window, "tray_icon"):
            self.main_window.tray_icon = None

    @staticmethod
    def wake_existing_instance(
        server_name: str = DEFAULT_IPC_SERVER_NAME,
        timeout_ms: int = 400,
    ) -> bool:
        client_socket = QLocalSocket()
        client_socket.connectToServer(server_name)
        if not client_socket.waitForConnected(int(timeout_ms)):
            return False
        try:
            client_socket.write(b"RESTORE")
            client_socket.waitForBytesWritten(int(timeout_ms))
            client_socket.disconnectFromServer()
        except Exception as e:
            logger.debug("Single-instance IPC wake write skipped: %s", e)
        return True

    def start_ipc_server(self, server_name: str = None):
        name = str(server_name or self.server_name)
        self.server_name = name
        if self.ipc_server is not None:
            return self.ipc_server
        server = QLocalServer(self)
        try:
            QLocalServer.removeServer(name)
        except Exception as e:
            logger.debug("Stale IPC server cleanup skipped: %s", e)
        if server.listen(name):
            server.newConnection.connect(self._on_ipc_connection)
            self.ipc_server = server
        else:
            logger.warning("IPC server failed to listen on %s: %s", name, server.errorString())
            server.deleteLater()
        return self.ipc_server

    def _on_ipc_connection(self) -> None:
        if self.ipc_server is None:
            return
        while self.ipc_server.hasPendingConnections():
            conn = self.ipc_server.nextPendingConnection()
            if not conn:
                continue
            conn.readyRead.connect(lambda c=conn: c.readAll())
            conn.disconnected.connect(conn.deleteLater)
            self.wake_window()

    def stop_ipc_server(self) -> None:
        if self.ipc_server is None:
            return
        try:
            self.ipc_server.close()
            self.ipc_server.deleteLater()
        except Exception as e:
            logger.debug("IPC server close skipped: %s", e)
        self.ipc_server = None

    def register_hotkey(self, name: str, unregister_cb) -> None:
        if callable(unregister_cb):
            self._registered_hotkeys.append((str(name), unregister_cb))

    def register_hotkeys(self) -> None:
        return None

    def unregister_hotkeys(self) -> None:
        while self._registered_hotkeys:
            name, unregister_cb = self._registered_hotkeys.pop()
            try:
                unregister_cb()
            except Exception as e:
                logger.debug("Hotkey %s unregister skipped: %s", name, e)

    def wake_window(self) -> None:
        win = self.main_window
        if win is None:
            return
        mini = getattr(win, "mini_window", None)
        if getattr(win, "is_mini_mode", False) and mini is not None:
            if (not mini.isVisible() or mini.isMinimized()) and hasattr(win, "show_animated"):
                win.show_animated()
            mini.setWindowState(
                (mini.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
            )
            mini.raise_()
            mini.activateWindow()
            _raise_win32_hwnd(mini)
            return

        if (
            not win.isVisible()
            or win.isMinimized()
            or win.windowOpacity() < 0.99
        ):
            win.setWindowState(
                (win.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
            )
            win.showNormal()
        win.raise_()
        win.activateWindow()
        _raise_win32_hwnd(win)

    @staticmethod
    def handle_window_close_event(window, event) -> None:
        if not event.spontaneous():
            if not getattr(window, "_is_shutting_down", False) and (
                hasattr(window, "tts_thread")
                or hasattr(window, "stt_thread")
                or hasattr(window, "vision_thread")
                or hasattr(window, "audio_worker")
                or hasattr(window, "telegram_thread")
            ):
                window.shutdown()
            event.accept()
            return
        if getattr(window, "_is_shutting_down", False):
            event.accept()
            return
        event.ignore()
        window.close_animated()

    def handle_close_event(self, event) -> None:
        if self.main_window is not None:
            self.handle_window_close_event(self.main_window, event)

    def shutdown(self) -> None:
        try:
            from services.desktop_control.dispatcher import shutdown_desktop_control
            shutdown_desktop_control()
        except Exception as exc:
            logger.debug("Desktop control shutdown skipped: %s", exc)
        if TrayIpcController._active_main_window is self.main_window:
            TrayIpcController._active_main_window = None
        self.unregister_hotkeys()
        self.stop_ipc_server()
        self.hide_tray()
