import os
import py_compile
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PyQt6.QtCore import QPoint, QPointF, QPropertyAnimation, QParallelAnimationGroup, Qt  # noqa: E402
from PyQt6.QtGui import QFont, QMouseEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon, QWidget  # noqa: E402


STAGE6_FILES = [
    "gui/ui_helpers.py",
    "gui/components/blur.py",
    "gui/components/tray.py",
    "gui/controllers/tray_ipc_controller.py",
    "gui/controllers/focus_animator.py",
    "gui/workers/chat_workers.py",
    "gui/widgets/chat_widgets.py",
    "gui/styles.py",
    "gui/widgets/code_formatter.py",
    "gui/windows/mini_window.py",
    "gui/windows/chat_window.py",
    "gui/windows/settings_window.py",
    "gui/windows/studio_frame.py",
    "gui/dialogs/onboarding_wizard.py",
    "gui/dialogs/face_manager_dialog.py",
    "gui/dialogs/voice_enrollment_dialog.py",
    "gui/dialogs/mode_config_dialog.py",
    "gui/dialogs/spotify_auth_dialog.py",
    "gui/dialogs/yandex_auth_dialog.py",
    "gui/dialogs/gigachat_auth_dialog.py",
    "gui/dialogs/telegram_pair_dialog.py",
    "gui/dialogs/routerai_auth_dialog.py",
    "gui/dialogs/yandex_iot_auth_dialog.py",
]


class _TrayHostWindow(QWidget):
    """Minimal host window exposing methods expected by SystemTray."""

    def __init__(self):
        super().__init__()
        self.resize(300, 300)
        self.exit_called = False
        self.bring_called = False

    def exit_app(self):
        self.exit_called = True

    def bring_to_front(self):
        self.bring_called = True
        self.raise_()


class TestStage6GuiCrossplatform(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_01_py_compile_all_stage6_files(self):
        for rel_path in STAGE6_FILES:
            abs_path = ROOT_DIR / rel_path
            self.assertTrue(abs_path.is_file(), f"Missing file: {rel_path}")
            py_compile.compile(str(abs_path), doraise=True)

    def test_02_no_bare_consolas_or_legacy_inline_css_in_gui(self):
        gui_dir = ROOT_DIR / "gui"
        bare_qfont_re = re.compile(r"""QFont\(\s*['"]Consolas['"]""")
        bare_inline_css_re = re.compile(r"""font-family\s*:\s*Consolas\s*,\s*monospace""")

        for py_file in gui_dir.rglob("*.py"):
            rel = py_file.relative_to(ROOT_DIR).as_posix()
            if rel == "gui/ui_helpers.py":
                continue
            text = py_file.read_text(encoding="utf-8")
            self.assertIsNone(
                bare_qfont_re.search(text),
                f"Bare QFont('Consolas', ...) still present in {rel}",
            )
            self.assertIsNone(
                bare_inline_css_re.search(text),
                f"Bare 'font-family: Consolas, monospace' still present in {rel}",
            )

        from gui.styles import get_main_style

        style_text = get_main_style("dark")
        self.assertIn("JetBrains Mono", style_text)
        self.assertIn("DejaVu Sans Mono", style_text)
        self.assertIn("Liberation Mono", style_text)

    def test_03_ui_helpers_fonts_and_drag(self):
        from gui import ui_helpers

        mono = ui_helpers.get_monospace_font(11)
        self.assertIsInstance(mono, QFont)
        self.assertEqual(mono.pointSize(), 11)

        linux_ui_font = ui_helpers.get_ui_fallback_font()
        self.assertIsInstance(linux_ui_font, str)
        self.assertTrue(bool(linux_ui_font.strip()))

        with patch.object(ui_helpers.sys, "platform", "win32"):
            self.assertEqual(ui_helpers.get_ui_fallback_font(), "Arial")

        w = QWidget()
        w.resize(200, 120)
        w.move(50, 60)

        press_right = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(10, 10),
            QPointF(100, 100),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        with patch.object(ui_helpers, "is_wayland", return_value=False):
            self.assertFalse(ui_helpers.handle_drag_press(w, press_right))

        press_left = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(10, 10),
            QPointF(100, 100),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        move_left = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(30, 40),
            QPointF(140, 150),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        release_left = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(30, 40),
            QPointF(140, 150),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        with patch.object(ui_helpers, "is_wayland", return_value=False):
            self.assertTrue(ui_helpers.handle_drag_press(w, press_left))
            self.assertFalse(w.drag_position.isNull())
            self.assertTrue(ui_helpers.handle_drag_move(w, move_left))
            self.assertEqual(w.pos(), QPoint(90, 110))
            self.assertTrue(ui_helpers.handle_drag_release(w, release_left))
            self.assertTrue(w.drag_position.isNull())

        fake_handle = MagicMock()
        fake_handle.startSystemMove.return_value = True
        with patch.object(ui_helpers, "is_wayland", return_value=True), \
                patch.object(w, "windowHandle", return_value=fake_handle):
            self.assertTrue(ui_helpers.handle_drag_press(w, press_left))
            fake_handle.startSystemMove.assert_called_once()
        w.close()

    def test_04_blur_cinnamon_noop_and_kde_guard(self):
        from gui.components import blur

        with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "X-Cinnamon"}, clear=False):
            blur.enable_window_acrylic(0)
            blur.disable_window_acrylic(0)

        with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}, clear=False):
            blur.enable_window_acrylic(0)
            blur.disable_window_acrylic(0)

    def test_05_system_tray_linux_cinnamon(self):
        from gui.components.tray import SystemTray

        win = _TrayHostWindow()
        tray = SystemTray(win, self.app)

        self.assertFalse(tray.icon().isNull())
        menu = tray.contextMenu()
        self.assertIsNotNone(menu)
        action_texts = [a.text() for a in menu.actions() if a.text()]
        self.assertIn("Открыть окно", action_texts)
        self.assertIn("Свернуть", action_texts)
        self.assertIn("Выход", action_texts)

        tray.hide_window()
        self.assertFalse(win.isVisible())

        tray.show_window()
        self.assertTrue(win.isVisible())
        self.assertFalse(bool(win.windowState() & Qt.WindowState.WindowMinimized))
        self.assertEqual(win.windowOpacity(), 1.0)
        self.assertTrue(win.bring_called)

        tray.on_tray_activated(QSystemTrayIcon.ActivationReason.Trigger)
        self.assertFalse(win.isVisible())
        tray.on_tray_activated(QSystemTrayIcon.ActivationReason.Trigger)
        self.assertTrue(win.isVisible())

        tray.hide()
        win.close()

    def test_06_code_formatter_uses_crossplatform_monospace(self):
        from gui.widgets.code_formatter import CodeBlockWidget, markdown_to_rich_html
        from gui.ui_helpers import MONO_CSS_FAMILY

        block = CodeBlockWidget("python", "print('akira')", theme="dark")
        self.assertTrue(bool(block.lang_label.font().family()))
        self.assertTrue(bool(block.code_edit.font().family()))
        self.assertEqual(block.code_edit.font().pointSize(), 10)
        block.close()

        rendered = markdown_to_rich_html("Use `sudo apt update` now", theme="dark")
        self.assertIn(MONO_CSS_FAMILY, rendered)
        self.assertIn("DejaVu Sans Mono", rendered)

    def test_07_mini_window_show_at_x11_and_wayland(self):
        from core.utils import platform_utils
        from gui.windows.mini_window import MiniWindow

        mini = MiniWindow(theme="dark")
        try:
            with patch.object(platform_utils, "is_wayland", return_value=False), \
                    patch.object(mini, "move") as mock_move, \
                    patch.object(mini, "show") as mock_show, \
                    patch.object(mini, "raise_") as mock_raise, \
                    patch.object(mini, "activateWindow"):
                mini.show_at(150, 220)
                mock_move.assert_called_once_with(150, 220)
                mock_show.assert_called_once()
                mock_raise.assert_called_once()

            with patch.object(platform_utils, "is_wayland", return_value=True), \
                    patch.object(mini, "move") as mock_move, \
                    patch.object(mini, "show") as mock_show, \
                    patch.object(mini, "raise_") as mock_raise, \
                    patch.object(mini, "activateWindow"):
                mini.show_at(150, 220)
                mock_move.assert_not_called()
                mock_show.assert_called_once()
                mock_raise.assert_called_once()
        finally:
            mini.close()

    def test_08_main_window_native_event_and_animations(self):
        from gui.windows import chat_window as cw_mod

        class _MainWindowAnimProbe(cw_mod.MainWindow):
            def __init__(self):
                QWidget.__init__(self)
                self.NORMAL_WIDTH = 380
                self.EXTENDED_WIDTH = 880
                self.WINDOW_HEIGHT = 560
                self.window_mode = "normal"
                self.resize(self.NORMAL_WIDTH, self.WINDOW_HEIGHT)
                self._is_animating_window = False
                self._window_ready = True
                self.mini_window = None

            def _check_and_reveal(self):
                pass

            def bring_to_front(self):
                self.raise_()

        host = _MainWindowAnimProbe()
        try:
            with patch.object(cw_mod.sys, "platform", "linux"):
                self.assertEqual(
                    host.nativeEvent(b"xcb_generic_event_t", 0),
                    (False, 0),
                )

                with patch.object(cw_mod, "is_wayland", return_value=False):
                    host.show_animated()
                    self.assertIsInstance(host.opening_anim, QParallelAnimationGroup)
                    avail = self.app.primaryScreen().availableGeometry()
                    self.assertLessEqual(host.y(), avail.y() + avail.height())
                    self.assertEqual(host.opening_anim.animationAt(0).endValue().x(), avail.x() + avail.width() - 380 - 20)
                    host.opening_anim.stop()

                    done_called = []
                    host._animate_down_and_do(lambda: done_called.append(True))
                    self.assertIsInstance(host.closing_anim, QParallelAnimationGroup)
                    host.closing_anim.stop()

                with patch.object(cw_mod, "is_wayland", return_value=True):
                    host.show_animated()
                    self.assertIsInstance(host.opening_anim, QPropertyAnimation)
                    self.assertEqual(host.opening_anim.propertyName(), b"windowOpacity")
                    host.opening_anim.stop()

                    done_called = []
                    host._animate_down_and_do(lambda: done_called.append(True))
                    self.assertIsInstance(host.closing_anim, QPropertyAnimation)
                    self.assertEqual(host.closing_anim.propertyName(), b"windowOpacity")
                    host.closing_anim.stop()

            with patch.object(cw_mod.sys, "platform", "win32"):
                host.invalidate_taskbar_thumbnail = MagicMock()
                host.show_animated()
                self.assertIsInstance(host.opening_anim, QPropertyAnimation)
                self.assertEqual(host.opening_anim.propertyName(), b"pos")
                avail = self.app.primaryScreen().availableGeometry()
                self.assertEqual(host.opening_anim.endValue().x(), avail.x() + avail.width() - 880 - 20)
                host.opening_anim.stop()
        finally:
            host.close()

    def test_09_linux_window_no_void_and_jitter_free_studio_expand(self):
        from core.database import chat_db as cdb
        from core.utils.config import DEFAULT_CONFIG
        from gui.windows import chat_window as cw_mod
        from PyQt6.QtCore import QPoint, QRect
        import tempfile

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "s6_w.db")):
            test_db = cdb.StudioChatDatabase()
            with patch.object(cw_mod, "STTThread", return_value=MagicMock()), \
                    patch.object(cw_mod, "TTSThread", return_value=MagicMock()), \
                    patch.object(cw_mod, "VisionThread"), \
                    patch.object(cw_mod, "UpdateCheckerThread"), \
                    patch("gui.windows.studio_frame.studio_db", test_db), \
                    patch("core.utils.config.get_user_data_path", side_effect=lambda *p: os.path.join(tmp, *p)):
                with patch.object(cw_mod.sys, "platform", "linux"):
                    mw = cw_mod.MainWindow(dict(DEFAULT_CONFIG))
                    try:
                        # 1. Linux X11 Normal mode: single unified MainWindow stays compact at NORMAL_WIDTH (no void in preview)
                        self.assertEqual(mw.width(), mw.NORMAL_WIDTH)
                        self.assertEqual(mw.bg_frame.geometry(), QRect(0, 0, mw.NORMAL_WIDTH, mw.WINDOW_HEIGHT))
                        self.assertIsNone(mw.bg_frame._reveal_width)
                        self.assertIsNone(getattr(mw, "studio_wing", None))
                        self.assertIs(mw.studio_panel.parent(), mw.bg_frame)
                        self.assertIs(mw.right_area.parent(), mw.bg_frame)
                        self.assertIs(mw.studio_panel.main_window, mw)

                        # 2. Single-window expand & collapse on Linux X11: stationary OS frame & right_area during animation
                        mw.move(1000, 120)
                        expected_right_edge = mw.x() + mw.width()

                        mw._prepare_linux_expand_window()
                        anchor_pos = QPoint(mw.pos())
                        anchor_size = mw.size()
                        expected_right_geo = QRect(
                            mw.EXTENDED_WIDTH - mw.NORMAL_WIDTH + 2,
                            2,
                            mw.NORMAL_WIDTH - 4,
                            mw.WINDOW_HEIGHT - 4,
                        )
                        self.assertEqual(anchor_size.width(), mw.EXTENDED_WIDTH)
                        self.assertEqual(mw.x() + mw.width(), expected_right_edge)
                        self.assertEqual(mw.right_area.geometry(), expected_right_geo)

                        start_w, end_w = mw._expand_anim_bounds()
                        self.assertEqual((start_w, end_w), (float(mw.NORMAL_WIDTH), float(mw.EXTENDED_WIDTH)))
                        for step_w in (mw.NORMAL_WIDTH, 520, 700, mw.EXTENDED_WIDTH, 700, 520, mw.NORMAL_WIDTH):
                            mw._on_expand_step(step_w)
                            self.assertEqual(mw.pos(), anchor_pos)
                            self.assertEqual(mw.size(), anchor_size)
                            self.assertEqual(mw.right_area.geometry(), expected_right_geo)
                            self.assertEqual(mw.bg_frame.visible_rect().width(), step_w)

                        mw._apply_expanded_geometry()
                        self.assertEqual(mw.width(), mw.EXTENDED_WIDTH)
                        self.assertEqual(mw.bg_frame.visible_rect().width(), mw.EXTENDED_WIDTH)

                        mw._apply_collapsed_geometry()
                        self.assertEqual(mw.width(), mw.NORMAL_WIDTH)
                        self.assertEqual(mw.x() + mw.width(), expected_right_edge)
                        self.assertEqual(mw.y(), 120)
                        self.assertEqual(mw.bg_frame.geometry(), QRect(0, 0, mw.NORMAL_WIDTH, mw.WINDOW_HEIGHT))
                        self.assertEqual(mw.right_area.geometry(), QRect(2, 2, mw.NORMAL_WIDTH - 4, mw.WINDOW_HEIGHT - 4))
                        self.assertIsNone(mw.bg_frame._reveal_width)

                        # 3. Wayland keeps single-window resize expand/collapse without move()
                        with patch.object(cw_mod, "is_wayland", return_value=True):
                            mw._on_expand_step(640)
                            self.assertEqual(mw.width(), 640)
                            self.assertIsNone(mw.bg_frame._reveal_width)
                            mw._apply_collapsed_geometry()
                            self.assertEqual(mw.width(), mw.NORMAL_WIDTH)

                        # 4. X11 ConfigureNotify handoff defers child shifts & repaints cleanly on match
                        import ctypes
                        import struct
                        from PyQt6.QtGui import QGuiApplication

                        QWidget.show(mw)
                        mw.move(1000, 120)
                        self.app.processEvents()
                        wid = int(mw.winId())
                        ready_calls = []

                        with patch.dict(os.environ, {"DISPLAY": ":0"}), \
                                patch.object(QGuiApplication, "platformName", return_value="xcb"), \
                                patch.object(mw, "_apply_x11_northeast_gravity"):
                            mw._prepare_linux_expand_window(on_ready=lambda: ready_calls.append("expanded"))
                            self.assertFalse(mw.updatesEnabled())
                            self.assertEqual(mw.right_area.geometry().x(), 2)
                            self.assertIsNotNone(mw._x11_handoff_filter)

                            # Wrong width event must not trigger early unlock
                            wrong_pkt = (ctypes.c_ubyte * 24).from_buffer_copy(
                                struct.pack("<BBHIIIhhHH", 22, 0, 1, wid, wid, 0, 500, 120, 640, 560)
                            )
                            mw._x11_handoff_filter.nativeEventFilter(b"xcb_generic_event_t", ctypes.addressof(wrong_pkt))
                            self.app.processEvents()
                            self.assertFalse(mw.updatesEnabled())

                            # Exact ConfigureNotify(880) unlocks & moves right_area synchronously
                            ok_pkt = (ctypes.c_ubyte * 24).from_buffer_copy(
                                struct.pack("<BBHIIIhhHH", 22, 0, 2, wid, wid, 0, 500, 120, mw.EXTENDED_WIDTH, mw.WINDOW_HEIGHT)
                            )
                            mw._x11_handoff_filter.nativeEventFilter(b"xcb_generic_event_t", ctypes.addressof(ok_pkt))
                            self.app.processEvents()
                            self.assertTrue(mw.updatesEnabled())
                            self.assertEqual(mw.right_area.geometry(), expected_right_geo)
                            self.assertEqual(ready_calls, ["expanded"])

                            # Collapse handoff awaits ConfigureNotify(380) before moving right_area back to x=2
                            collapse_done = []
                            mw._apply_collapsed_geometry(on_done=lambda: collapse_done.append("collapsed"))
                            self.assertFalse(mw.updatesEnabled())
                            self.assertEqual(mw.right_area.geometry(), expected_right_geo)

                            ok_col_pkt = (ctypes.c_ubyte * 24).from_buffer_copy(
                                struct.pack("<BBHIIIhhHH", 22, 0, 3, wid, wid, 0, 1000, 120, mw.NORMAL_WIDTH, mw.WINDOW_HEIGHT)
                            )
                            mw._x11_handoff_filter.nativeEventFilter(b"xcb_generic_event_t", ctypes.addressof(ok_col_pkt))
                            self.app.processEvents()
                            self.assertTrue(mw.updatesEnabled())
                            self.assertEqual(mw.right_area.geometry(), QRect(2, 2, mw.NORMAL_WIDTH - 4, mw.WINDOW_HEIGHT - 4))
                            self.assertEqual(collapse_done, ["collapsed"])
                    finally:
                        mw.shutdown()
                        mw.close()

                # 5. Windows Zero-Move + stationary right_area inside fixed EXTENDED_WIDTH bg_frame (no acrylic void)
                with patch.object(cw_mod, "CommandParser", return_value=MagicMock()), \
                        patch.object(cw_mod.sys, "platform", "win32"), \
                        patch.object(cw_mod, "enable_window_acrylic") as mock_enable_acrylic:
                    win_mw = cw_mod.MainWindow(dict(DEFAULT_CONFIG))
                    try:
                        expected_right_geo = QRect(
                            win_mw.EXTENDED_WIDTH - win_mw.NORMAL_WIDTH + 2,
                            2,
                            win_mw.NORMAL_WIDTH - 4,
                            win_mw.WINDOW_HEIGHT - 4,
                        )
                        self.assertEqual(win_mw.width(), win_mw.EXTENDED_WIDTH)
                        self.assertEqual(win_mw.bg_frame.geometry(), QRect(0, 0, win_mw.EXTENDED_WIDTH, win_mw.WINDOW_HEIGHT))
                        self.assertEqual(win_mw.bg_frame.visible_rect().width(), win_mw.NORMAL_WIDTH)
                        self.assertEqual(win_mw.right_area.geometry(), expected_right_geo)
                        self.assertFalse(win_mw.mask().isEmpty())
                        mock_enable_acrylic.assert_not_called()

                        for w_step in (win_mw.NORMAL_WIDTH, 550, 720, win_mw.EXTENDED_WIDTH):
                            win_mw._on_expand_step(w_step)
                            self.assertEqual(win_mw.bg_frame.geometry(), QRect(0, 0, win_mw.EXTENDED_WIDTH, win_mw.WINDOW_HEIGHT))
                            self.assertEqual(win_mw.right_area.geometry(), expected_right_geo)
                            self.assertEqual(win_mw.bg_frame.visible_rect().width(), w_step)

                        win_mw._apply_expanded_geometry()
                        self.assertTrue(win_mw.mask().isEmpty())
                        self.assertEqual(win_mw.bg_frame.visible_rect().width(), win_mw.EXTENDED_WIDTH)

                        win_mw._apply_collapsed_geometry()
                        self.assertFalse(win_mw.mask().isEmpty())
                        self.assertEqual(win_mw.bg_frame.visible_rect().width(), win_mw.NORMAL_WIDTH)
                        self.assertEqual(win_mw.right_area.geometry(), expected_right_geo)
                    finally:
                        win_mw.shutdown()
                        win_mw.close()

    def test_10_game_mode_persists_across_restart_and_pauses_stt(self):
        import json
        import tempfile
        from core.database import chat_db as cdb
        from core.utils import config as cfg_mod
        from gui.windows import chat_window as cw_mod

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "s6_gm.db")):
            cfg_file = Path(tmp) / "config.json"
            cfg_file.write_text(json.dumps(dict(cfg_mod.DEFAULT_CONFIG)), encoding="utf-8")

            def _load():
                return json.loads(cfg_file.read_text(encoding="utf-8"))

            def _save(data):
                cfg_file.write_text(json.dumps(data), encoding="utf-8")

            test_db = cdb.StudioChatDatabase()
            stt1 = MagicMock()
            stt2 = MagicMock()

            with patch.object(cw_mod, "load_config", side_effect=_load), \
                    patch.object(cw_mod, "save_config", side_effect=_save), \
                    patch("gui.windows.studio_frame.load_config", side_effect=_load), \
                    patch("gui.windows.settings_window.load_config", side_effect=_load), \
                    patch("gui.windows.studio_frame.studio_db", test_db), \
                    patch.object(cw_mod, "TTSThread", return_value=MagicMock()), \
                    patch.object(cw_mod, "VisionThread"), \
                    patch.object(cw_mod, "UpdateCheckerThread"), \
                    patch("core.utils.config.get_user_data_path", side_effect=lambda *p: os.path.join(tmp, *p)):
                with patch.object(cw_mod, "STTThread", return_value=stt1):
                    mw1 = cw_mod.MainWindow(_load())
                    try:
                        self.assertFalse(mw1.is_game_mode)
                        mw1.toggle_game_mode(enable=True, announce=False)
                        self.assertTrue(mw1.is_game_mode)
                        self.assertTrue(_load()["is_game_mode"])
                        stt1.set_paused.assert_called_with(True)
                    finally:
                        mw1.shutdown()
                        mw1.close()

                # Simulated full close & reopen reads saved is_game_mode=True
                with patch.object(cw_mod, "STTThread", return_value=stt2):
                    mw2 = cw_mod.MainWindow(_load())
                    try:
                        self.assertTrue(mw2.is_game_mode)
                        self.assertTrue(stt2.is_paused)
                        self.assertIn("активен", mw2.game_mode_btn.toolTip())

                        # Explicit turn off persists False
                        mw2.toggle_game_mode(enable=False, announce=False)
                        self.assertFalse(mw2.is_game_mode)
                        self.assertFalse(_load()["is_game_mode"])
                    finally:
                        mw2.shutdown()
                        mw2.close()

    def test_11_main_chat_smooth_scroll_and_studio_styling(self):
        import tempfile
        from PyQt6.QtGui import QWheelEvent
        from core.database import chat_db as cdb
        from core.utils.config import DEFAULT_CONFIG
        from gui.styles import get_main_style
        from gui.widgets.code_formatter import CodeBlockWidget
        from gui.windows import chat_window as cw_mod
        from gui.windows.studio_frame import SmoothScrollArea, StudioAkiraStream, StudioUserMessage

        self.assertIn("QScrollArea#ChatHistory", get_main_style("dark"))
        self.assertIn("QScrollArea#ChatHistory", get_main_style("light"))

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "s6_chat.db")):
            test_db = cdb.StudioChatDatabase()
            with patch.object(cw_mod, "STTThread", return_value=MagicMock()), \
                    patch.object(cw_mod, "TTSThread", return_value=MagicMock()), \
                    patch.object(cw_mod, "VisionThread"), \
                    patch.object(cw_mod, "UpdateCheckerThread"), \
                    patch("gui.windows.studio_frame.studio_db", test_db), \
                    patch("core.utils.config.get_user_data_path", side_effect=lambda *p: os.path.join(tmp, *p)):
                mw = cw_mod.MainWindow(dict(DEFAULT_CONFIG))
                try:
                    feed = mw.chat_history
                    self.assertIsInstance(feed, cw_mod.ChatHistoryFeed)
                    self.assertIsInstance(feed, SmoothScrollArea)

                    mw.right_panel.set_emotion("happy")
                    feed.append("Вы: Покажи код на Python")
                    mw.stream_text_to_chat("Лови пример:\n```python\nprint('hello')\n```")
                    feed.finish_active_stream()

                    items = [
                        feed.feed_layout.itemAt(i).widget()
                        for i in range(feed.feed_layout.count())
                    ]
                    self.assertEqual(len(items), 2)
                    self.assertIsInstance(items[0], StudioUserMessage)
                    self.assertIsNotNone(items[0].rail)
                    self.assertIsInstance(items[1], StudioAkiraStream)
                    self.assertIsNotNone(items[1].rail)
                    self.assertTrue(any(isinstance(cb, CodeBlockWidget) for cb in items[1].code_blocks))

                    # Show panel to verify real layout & smooth wheel scroll momentum timer
                    QWidget.show(mw)
                    mw.right_panel.setFixedHeight(280)
                    mw.right_panel.show()
                    for idx in range(12):
                        feed.append(f"Вы: Сообщение #{idx}")
                        feed.append(f"Акира: Длинный ответ номер {idx} для проверки прокрутки чата в основном окне.")

                    self.app.processEvents()
                    self.app.processEvents()
                    self.assertGreater(feed.verticalScrollBar().maximum(), 0)

                    wheel_ev = QWheelEvent(
                        QPointF(100, 100),
                        QPointF(100, 100),
                        QPoint(0, 0),
                        QPoint(0, 120),
                        Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase,
                        False,
                    )
                    feed.wheelEvent(wheel_ev)
                    self.assertTrue(feed._timer.isActive())

                    # Switching theme propagates to all Studio-styled widgets in main chat
                    mw.apply_theme("light")
                    self.assertEqual(items[0].current_theme, "light")
                    self.assertEqual(items[1].current_theme, "light")
                finally:
                    mw.shutdown()
                    mw.close()

    def test_12_crossplatform_file_dialog_helpers(self):
        from PyQt6.QtWidgets import QDialog, QFileDialog
        from gui import ui_helpers
        from gui.windows import chat_window as cw_mod
        from gui.windows.studio_frame import StudioFloatingDock

        # Verify no raw QFileDialog.get* remains outside ui_helpers
        gui_dir = ROOT_DIR / "gui"
        raw_re = re.compile(r"QFileDialog\.get(?:OpenFileName|OpenFileNames|SaveFileName)\(")
        for py_file in gui_dir.rglob("*.py"):
            rel = py_file.relative_to(ROOT_DIR).as_posix()
            if rel == "gui/ui_helpers.py":
                continue
            self.assertIsNone(raw_re.search(py_file.read_text(encoding="utf-8")), f"Raw QFileDialog in {rel}")

        host = QWidget()
        host.current_theme = "dark"
        child = QWidget(host)
        child.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # Linux: uses non-native Qt QFileDialog with opaque styling and parent.window()
        with patch.object(ui_helpers.sys, "platform", "linux"):
            dlg = ui_helpers._prepare_linux_file_dialog(
                child,
                "Выберите файл для Акиры",
                "",
                "Все файлы (*)",
                QFileDialog.AcceptMode.AcceptOpen,
                QFileDialog.FileMode.ExistingFile,
            )
            self.assertTrue(dlg.testOption(QFileDialog.Option.DontUseNativeDialog))
            self.assertFalse(dlg.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            self.assertEqual(dlg.windowModality(), Qt.WindowModality.ApplicationModal)
            self.assertIs(dlg.parent(), host)

            with patch.object(QFileDialog, "exec", return_value=int(QDialog.DialogCode.Accepted)), \
                    patch.object(QFileDialog, "selectedFiles", return_value=["/tmp/demo.txt"]):
                self.assertEqual(ui_helpers.open_file_dialog(child, "Open"), "/tmp/demo.txt")
                self.assertEqual(ui_helpers.open_files_dialog(child, "Multi"), ["/tmp/demo.txt"])
                self.assertEqual(ui_helpers.save_file_dialog(child, "Save", "out.py"), "/tmp/demo.txt")

        # Windows: keeps native Windows dialog calls via resolved top-level parent
        with patch.object(ui_helpers.sys, "platform", "win32"), \
                patch.object(QFileDialog, "getOpenFileName", return_value=("C:/a.txt", "")) as m_open, \
                patch.object(QFileDialog, "getOpenFileNames", return_value=(["C:/b.txt"], "")) as m_multi, \
                patch.object(QFileDialog, "getSaveFileName", return_value=("C:/c.py", "")) as m_save:
            self.assertEqual(ui_helpers.open_file_dialog(child, "Open"), "C:/a.txt")
            self.assertEqual(ui_helpers.open_files_dialog(child, "Multi"), ["C:/b.txt"])
            self.assertEqual(ui_helpers.save_file_dialog(child, "Save", "c.py"), "C:/c.py")
            self.assertIs(m_open.call_args.args[0], host)
            self.assertIs(m_multi.call_args.args[0], host)
            self.assertIs(m_save.call_args.args[0], host)

        # ChatFrame & StudioFloatingDock attach handlers wire through open_file_dialog
        cf = cw_mod.ChatFrame()
        with patch.object(cw_mod, "open_file_dialog", return_value="/tmp/note.md") as m_cf:
            cf.select_file()
            m_cf.assert_called_once()
            self.assertEqual(cf.attached_file, "/tmp/note.md")
            self.assertIn("note.md", cf.file_label.text())

        dock = StudioFloatingDock(font_family="Sans Serif")
        with patch("gui.windows.studio_frame.open_files_dialog", return_value=["/tmp/code.py"]) as m_dock:
            dock._select_file()
            m_dock.assert_called_once()
            self.assertEqual(dock.attached_file, "/tmp/code.py")
            self.assertEqual(dock.attached_files, ["/tmp/code.py"])
            chip = dock.attachments_layout.itemAt(0).widget()
            self.assertIn("code.py", chip.name_lbl.text())

    def test_13_linux_minimize_does_not_reset_opacity_or_hit_panel(self):
        from gui.windows import chat_window as cw_mod

        class _MinimizeProbe(cw_mod.MainWindow):
            def __init__(self):
                QWidget.__init__(self)
                self.NORMAL_WIDTH = 380
                self.EXTENDED_WIDTH = 880
                self.WINDOW_HEIGHT = 560
                self.window_mode = "normal"
                self.resize(self.NORMAL_WIDTH, self.WINDOW_HEIGHT)
                self._is_animating_window = False
                self._window_ready = True
                self.mini_window = None
                self.min_calls = 0

            def _check_and_reveal(self):
                pass

            def showMinimized(self):
                self.min_calls += 1
                self.setWindowState(Qt.WindowState.WindowMinimized)

        host = _MinimizeProbe()
        try:
            avail = self.app.primaryScreen().availableGeometry()
            max_safe_y = max(avail.y(), avail.y() + avail.height() - host.WINDOW_HEIGHT)
            host.move(avail.x() + avail.width() - 400, avail.y() + avail.height() - host.WINDOW_HEIGHT - 20)

            with patch.object(cw_mod.sys, "platform", "linux"), \
                    patch.object(cw_mod, "is_wayland", return_value=False):
                # 1. Closing/minimize anim stays strictly inside availableGeometry (never bounces off WM strut)
                host.minimize_animated()
                pos_anim = host.closing_anim.animationAt(0)
                op_anim = host.closing_anim.animationAt(1)
                self.assertLessEqual(pos_anim.endValue().y(), max_safe_y)
                self.assertEqual(op_anim.endValue(), 0.0)

                # Simulate finished animation cleanly without resetting opacity back to 1.0 on X11
                host.closing_anim.stop()
                host.setWindowOpacity(0.0)
                host.closing_anim.finished.emit()
                self.app.processEvents()
                self.assertEqual(host.min_calls, 1)
                self.assertFalse(host._is_animating_window)
                self.assertEqual(host.windowOpacity(), 0.0)

                # 2. Restoring from WindowMinimized state animates back smoothly
                with patch.object(host, "show_animated") as m_show:
                    host.setWindowState(Qt.WindowState.WindowActive)
                    self.app.processEvents()
                    m_show.assert_called_once_with(from_minimize=True)

                # 3. Opening anim also starts safely inside availableGeometry
                host.show_animated(from_minimize=True)
                open_pos = host.opening_anim.animationAt(0)
                open_op = host.opening_anim.animationAt(1)
                self.assertLessEqual(open_pos.startValue().y(), max_safe_y)
                self.assertEqual(open_op.endValue(), 1.0)
                host.opening_anim.stop()
        finally:
            host.close()

    def test_14_studio_multi_file_attachments_limit_and_db_isolation(self):
        import sqlite3
        import tempfile
        from core.database import chat_db as cdb
        from core.nlp.generative.media_provider import MediaProvider
        from core.nlp.parser.command_parser import CommandParser
        from core.utils.attachments import MAX_STUDIO_ATTACHMENTS, parse_attached_files, serialize_attached_files
        from gui.windows.studio_frame import StudioFloatingDock, StudioUserMessage

        # 1. Serialization helper round-trips 1 and N files up to MAX_STUDIO_ATTACHMENTS (10)
        self.assertEqual(serialize_attached_files([]), "")
        self.assertEqual(serialize_attached_files(["/tmp/one.py"]), "/tmp/one.py")
        many_paths = [f"/tmp/file_{i}.py" for i in range(12)]
        self.assertEqual(len(parse_attached_files(many_paths)), MAX_STUDIO_ATTACHMENTS)
        ser = serialize_attached_files(many_paths[:5])
        self.assertTrue(ser.startswith("["))
        self.assertEqual(parse_attached_files(ser), many_paths[:5])

        # 2. Patched get_db_path gets an isolated DB instance without touching personal_data/sql/studio_chats.db,
        #    and delete_session compacts session IDs contiguously (1..N) while preserving messages.
        real_db_path = cdb.studio_db.db_path
        before_conn = sqlite3.connect(real_db_path)
        try:
            before_seq = before_conn.execute("SELECT name, seq FROM sqlite_sequence ORDER BY name").fetchall()
        finally:
            before_conn.close()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_db_file = os.path.join(tmp, "isolated_studio.db")
            with patch.object(cdb, "get_db_path", return_value=tmp_db_file):
                test_db = cdb.StudioChatDatabase()
                self.assertEqual(os.path.abspath(test_db.db_path), os.path.abspath(tmp_db_file))
                self.assertIsNot(test_db, cdb.studio_db)

                s1 = test_db.create_session("First")
                s2 = test_db.create_session("Second")
                s3 = test_db.create_session("Third")
                self.assertEqual([s1, s2, s3], [1, 2, 3])
                test_db.add_message(s2, "user", "Msg in second", attached_file=ser)
                test_db.add_message(s3, "user", "Msg in third")

                id_map = test_db.delete_session(s1)
                self.assertEqual(id_map.get(s2), 1)
                self.assertEqual(id_map.get(s3), 2)
                rem_ids = sorted(r["id"] for r in test_db.get_sessions())
                self.assertEqual(rem_ids, [1, 2])
                msgs_1 = test_db.get_messages(1)
                self.assertEqual(len(msgs_1), 1)
                self.assertEqual(msgs_1[0]["attached_file"], ser)

                # Creating next session uses compacted ID 3 instead of shifting to 4+
                s_next = test_db.create_session("Next")
                self.assertEqual(s_next, 3)

        after_conn = sqlite3.connect(real_db_path)
        try:
            after_seq = after_conn.execute("SELECT name, seq FROM sqlite_sequence ORDER BY name").fetchall()
        finally:
            after_conn.close()
        self.assertEqual(before_seq, after_seq)

        # 3. StudioFloatingDock supports up to 10 attachments incrementally + chip removal + StudioUserMessage pills
        dock = StudioFloatingDock(font_family="Sans Serif")
        added, dropped = dock.add_attachments([f"/tmp/f_{i}.py" for i in range(6)])
        self.assertEqual((added, dropped), (6, 0))
        self.assertEqual(len(dock.attached_files), 6)
        self.assertIn("6/10", dock.attach_count_lbl.text())

        # Adding duplicate + 6 more clamps cleanly at 10
        added2, dropped2 = dock.add_attachments(["/tmp/f_0.py"] + [f"/tmp/extra_{i}.md" for i in range(6)])
        self.assertEqual(added2, 4)
        self.assertEqual(dropped2, 2)
        self.assertEqual(len(dock.attached_files), 10)
        self.assertFalse(dock.attach_btn.isEnabled())

        dock.remove_attachment("/tmp/f_2.py")
        self.assertEqual(len(dock.attached_files), 9)
        self.assertTrue(dock.attach_btn.isEnabled())

        msg_w = StudioUserMessage(
            "Проверь файлы",
            user_name="Свят",
            font_family="Sans Serif",
            attached_file=serialize_attached_files([f"/tmp/a_{i}.py" for i in range(5)]),
        )
        self.assertEqual(len(msg_w.file_pills), 5)

        emitted = []
        dock.submit_requested.connect(lambda t, f, m: emitted.append((t, f, m)))
        dock.input_edit.setPlainText("Сравни код")
        dock._submit()
        self.assertEqual(len(emitted), 1)
        self.assertEqual(len(parse_attached_files(emitted[0][1])), 9)
        self.assertEqual(len(dock.attached_files), 0)

        # 4. CommandParser parses multi-file context & MediaProvider supports multiple ref images
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "alpha.py"
            p2 = Path(tmp) / "beta.cs"
            p1.write_text("print('alpha')", encoding="utf-8")
            p2.write_text("class Beta {}", encoding="utf-8")

            fake_llm = MagicMock()
            fake_llm.ask_with_context.return_value = "Оба файла изучены!"
            fake_llm.memory = MagicMock()
            with patch.object(CommandParser, "_load_model"):
                parser = CommandParser()
            parser.llm = fake_llm
            parser.detect_emotion = MagicMock(return_value="neutral")

            res = parser.process_command(
                "Сравни",
                is_voice=False,
                attached_file=serialize_attached_files([str(p1), str(p2)]),
            )
            self.assertIn("Оба файла", res["chat"])
            ctx_arg = fake_llm.ask_with_context.call_args.args[1]
            self.assertIn("alpha.py", ctx_arg)
            self.assertIn("beta.cs", ctx_arg)
            self.assertIn("print('alpha')", ctx_arg)
            self.assertIn("class Beta {}", ctx_arg)

            # MediaProvider multi-image payload check
            import base64
            img1 = Path(tmp) / "ref1.png"
            img2 = Path(tmp) / "ref2.png"
            tiny_png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=")
            img1.write_bytes(tiny_png)
            img2.write_bytes(tiny_png)

            mp = MediaProvider()
            captured_payloads = []

            def _fake_post(url, headers=None, json=None, timeout=None):
                captured_payloads.append(json)
                resp = MagicMock(status_code=200)
                resp.json.return_value = {"data": [{"b64_json": base64.b64encode(tiny_png).decode("ascii")}]}
                return resp

            with patch.object(mp, "_get_api_key", return_value="test-key"), \
                    patch("core.nlp.generative.media_provider.get_user_data_path", side_effect=lambda *p: os.path.join(tmp, *p)), \
                    patch("core.nlp.generative.media_provider.requests.post", side_effect=_fake_post):
                out_img = mp.generate_image("Смешай стили", ref_image_path=[str(img1), str(img2)])
                self.assertTrue(os.path.exists(out_img))
                content_parts = captured_payloads[0]["messages"][0]["content"]
                img_parts = [c for c in content_parts if c.get("type") == "image_url"]
                self.assertEqual(len(img_parts), 2)

    def test_15_main_window_modular_workers_and_tray_ipc_decomposition(self):
        import ast
        from gui.controllers.tray_ipc_controller import TrayIpcController
        from gui.windows import chat_window as cw_mod
        from gui.workers import chat_workers as workers_mod

        for cls_name in (
            "AudioVisualizerWorker",
            "CommandWorker",
            "AmbientChatterWorker",
            "TorrServerDownloadWorker",
            "VlcInstallWorker",
        ):
            self.assertIs(getattr(cw_mod, cls_name), getattr(workers_mod, cls_name))
            worker_cls = getattr(workers_mod, cls_name)
            self.assertTrue(callable(getattr(worker_cls, "stop", None)))

        cw_path = ROOT_DIR / "gui" / "windows" / "chat_window.py"
        cw_text = cw_path.read_text(encoding="utf-8")
        self.assertLess(len(cw_text.splitlines()), 5100)
        cw_defined = {
            node.name
            for node in ast.parse(cw_text).body
            if isinstance(node, ast.ClassDef)
        }
        self.assertNotIn("CommandWorker", cw_defined)
        self.assertNotIn("AudioVisualizerWorker", cw_defined)

        win = _TrayHostWindow()
        self.assertFalse(win.isVisible())
        ctrl = TrayIpcController(main_window=win, app=self.app)
        ctrl.setup_tray(self.app)
        self.assertIsNotNone(win.tray_icon)
        ctrl.wake_window()
        self.assertTrue(win.isVisible())

        ipc_name = f"AkiraTestIpc_{os.getpid()}"
        srv = ctrl.start_ipc_server(server_name=ipc_name)
        self.assertIsNotNone(srv)
        win.hide()
        self.assertTrue(TrayIpcController.wake_existing_instance(server_name=ipc_name))
        self.app.processEvents()
        self.assertTrue(win.isVisible())
        ctrl.shutdown()
        self.assertIsNone(ctrl.ipc_server)
        self.assertIsNone(win.tray_icon)
        win.close()

    def test_16_no_os_exit_and_chat_widgets_reexported(self):
        import ast
        from gui.widgets import chat_widgets as widgets_mod
        from gui.windows import chat_window as cw_mod

        for cls_name in (
            "AkiraMicWidget",
            "AkiraMiniMicWidget",
            "BackgroundFrame",
            "ChatFrame",
            "ChatHistoryFeed",
            "EmotionHoverButton",
            "ThinkingLabel",
        ):
            self.assertIs(getattr(cw_mod, cls_name), getattr(widgets_mod, cls_name))

        cw_path = ROOT_DIR / "gui" / "windows" / "chat_window.py"
        cw_text = cw_path.read_text(encoding="utf-8")
        self.assertLess(len(cw_text.splitlines()), 3500)
        tree = ast.parse(cw_text)
        os_exits = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_exit"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "os"
        ]
        self.assertEqual(os_exits, [])

        class _ExitProbe(cw_mod.MainWindow):
            def __init__(self):
                QWidget.__init__(self)
                self._is_shutting_down = False
                self.shutdown_called = 0

            def _save_exit_timestamp(self):
                return None

            def shutdown(self):
                self._is_shutting_down = True
                self.shutdown_called += 1

            def stop_new_year_song(self, fade_sec: float = 0.0):
                return False

        probe = _ExitProbe()
        with patch.object(self.app, "quit") as m_quit, \
                patch.object(self.app, "closeAllWindows") as m_close_all, \
                patch.object(cw_mod.volume_ducker, "force_restore"), \
                patch.object(cw_mod.activity_tracker, "stop"):
            probe.exit_app()
        self.assertEqual(probe.shutdown_called, 1)
        m_close_all.assert_called_once()
        m_quit.assert_called_once()
        probe.close()

    def test_17_focus_window_animation_blur_cleanup_reverse_and_close_guard(self):
        from PyQt6.QtCore import QPoint
        from PyQt6.QtWidgets import QGraphicsBlurEffect
        from gui.controllers.focus_animator import (
            FOCUS_BLUR_MAX_RADIUS,
            FOCUS_Y_OFFSET_PX,
            FocusWindowAnimator,
        )

        class _FocusWindowProbe(QWidget):
            def __init__(self):
                super().__init__()
                self.resize(320, 240)
                self.inner = QWidget(self)
                self.inner.setGeometry(0, 0, 320, 240)
                self.animator = FocusWindowAnimator(
                    self,
                    blur_target=self.inner,
                    instant_on_offscreen=False,
                )
                self.close_events_seen = 0
                self.before_close_calls = 0

            def closeEvent(self, event):
                self.close_events_seen += 1
                self.animator.handle_close_event(
                    event,
                    on_before_close=lambda: setattr(self, "before_close_calls", self.before_close_calls + 1),
                )

        win = _FocusWindowProbe()
        try:
            target_pos = QPoint(100, 100)
            start_pos = QPoint(100, 100 + FOCUS_Y_OFFSET_PX)
            win.setWindowOpacity(0.0)
            win.move(start_pos)
            win.show()

            open_done = []
            anim_open = win.animator.animate_open(
                start_pos=start_pos,
                end_pos=target_pos,
                start_opacity=0.0,
                on_finished=lambda: open_done.append(True),
            )
            self.assertIsInstance(anim_open, QParallelAnimationGroup)
            self.assertEqual(anim_open.animationCount(), 3)
            self.assertIsInstance(win.inner.graphicsEffect(), QGraphicsBlurEffect)
            self.assertEqual(
                win.inner.graphicsEffect().blurHints(),
                QGraphicsBlurEffect.BlurHint.PerformanceHint,
            )
            self.assertEqual(anim_open.animationAt(2).startValue(), FOCUS_BLUR_MAX_RADIUS)
            self.assertEqual(anim_open.animationAt(2).endValue(), 0.0)

            anim_open.stop()
            anim_open.finished.emit()
            self.app.processEvents()
            self.assertEqual(open_done, [True])
            self.assertAlmostEqual(win.windowOpacity(), 1.0, places=2)
            self.assertIsNone(win.inner.graphicsEffect())

            anim_close = win.animator.animate_close(
                start_pos=target_pos,
                end_pos=start_pos,
                clear_blur_on_finish=True,
            )
            self.assertIsInstance(anim_close, QParallelAnimationGroup)
            self.assertEqual(win.animator.active_direction, "close")
            self.assertIsInstance(win.inner.graphicsEffect(), QGraphicsBlurEffect)

            reversed_open = win.animator.animate_open(
                start_pos=win.pos(),
                end_pos=target_pos,
            )
            self.assertEqual(win.animator.active_direction, "open")
            reversed_open.stop()
            reversed_open.finished.emit()
            self.app.processEvents()
            self.assertAlmostEqual(win.windowOpacity(), 1.0, places=2)
            self.assertIsNone(win.inner.graphicsEffect())

            win.close()
            self.assertEqual(win.close_events_seen, 1)
            self.assertEqual(win.before_close_calls, 0)
            self.assertFalse(win.animator.allow_direct_close)

            win.close()
            self.assertEqual(win.close_events_seen, 2)
            self.assertEqual(win.before_close_calls, 0)

            active_close = win.animator.active_animation
            self.assertIsNotNone(active_close)
            active_close.stop()
            active_close.finished.emit()
            self.app.processEvents()
            self.assertEqual(win.before_close_calls, 1)
            self.assertTrue(win.animator.allow_direct_close)
            self.assertEqual(win.close_events_seen, 3)
            self.assertIsNone(win.inner.graphicsEffect())

            instant_win = QWidget()
            instant_inner = QWidget(instant_win)
            instant_anim = FocusWindowAnimator(
                instant_win,
                blur_target=instant_inner,
                instant_on_offscreen=True,
            )
            try:
                instant_done = []
                grp = instant_anim.animate_open(
                    start_pos=QPoint(10, 20),
                    end_pos=QPoint(10, 10),
                    start_opacity=0.0,
                    on_finished=lambda: instant_done.append(True),
                )
                self.assertEqual(grp.animationAt(0).duration(), 0)
                self.assertEqual(instant_done, [True])
                self.assertAlmostEqual(instant_win.windowOpacity(), 1.0, places=2)
                self.assertIsNone(instant_inner.graphicsEffect())
            finally:
                instant_win.close()
        finally:
            win.animator.stop_active()
            win.deleteLater()

    def test_18_settings_panel_focus_no_width_squeeze_and_sequential_mini_transition(self):
        from PyQt6.QtWidgets import QGraphicsBlurEffect, QGraphicsOpacityEffect, QGridLayout
        from gui.controllers.focus_animator import FocusWindowAnimator
        from gui.styles import get_main_style
        from gui.windows import chat_window as cw_mod
        from gui.windows.settings_window import SettingsFrame

        class _SettingsHostProbe(cw_mod.MainWindow):
            def __init__(self):
                QWidget.__init__(self)
                self.NORMAL_WIDTH = 380
                self.EXTENDED_WIDTH = 880
                self.WINDOW_HEIGHT = 560
                self.setFixedSize(self.NORMAL_WIDTH, self.WINDOW_HEIGHT)
                self.setStyleSheet(get_main_style("light"))
                self.content_layout = QGridLayout(self)
                self.content_layout.setContentsMargins(2, 42, 2, 2)
                self.content_layout.setSpacing(0)
                self.settings_panel = SettingsFrame()
                self.settings_panel.setObjectName("SettingsPanel")
                self.settings_panel.set_theme("light")
                self.settings_panel.setFixedHeight(500)
                self.settings_panel.setFixedWidth((self.NORMAL_WIDTH - 12) - 12)
                self.settings_panel.hide()
                self.content_layout.addWidget(
                    self.settings_panel,
                    0,
                    0,
                    Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                )
                self.right_panel = QWidget(self)
                self.right_panel.hide()
                self._settings_open = False
                self._pending_action = None
                self.is_mini_mode = False
                self._settings_focus_animator = FocusWindowAnimator(
                    self.settings_panel,
                    blur_target=self.settings_panel,
                    open_duration_ms=320,
                    close_duration_ms=260,
                    max_blur_radius=12.0,
                    y_offset_px=0,
                    use_opacity_effect=False,
                    opacity_property=b"transitionOpacity",
                    instant_on_offscreen=False,
                    parent=self,
                )

            def invalidate_taskbar_thumbnail(self):
                return None

        host = _SettingsHostProbe()
        try:
            self.assertFalse(any(c.is_expanded for c in host.settings_panel.cards))
            host.settings_panel.card_user.set_expanded(True)
            host.settings_panel.card_user.anim.stop()
            host.settings_panel.card_user._on_anim_finished()
            QWidget.show(host)
            self.app.processEvents()
            target_w = (host.NORMAL_WIDTH - 12) - 12
            host.toggle_settings()
            self.assertTrue(host._is_settings_open())
            self.assertEqual(host.settings_panel.minimumWidth(), target_w)
            self.assertEqual(host.settings_panel.maximumWidth(), target_w)
            self.assertIsInstance(host.settings_anim_group, QParallelAnimationGroup)
            self.assertIsInstance(host.settings_panel.graphicsEffect(), QGraphicsBlurEffect)
            self.assertNotIsInstance(host.settings_panel.graphicsEffect(), QGraphicsOpacityEffect)
            self.assertIsNone(host.settings_panel.scroll.graphicsEffect())
            self.assertEqual(
                host.settings_panel.graphicsEffect().blurHints(),
                QGraphicsBlurEffect.BlurHint.PerformanceHint,
            )

            host.settings_anim_group.setCurrentTime(220)
            self.app.processEvents()
            probe_btn = host.settings_panel.btn_portrait_clear
            probe_tl = probe_btn.mapTo(host, probe_btn.rect().topLeft())
            x_start = max(15, probe_tl.x() - 4)
            x_end = min(370, probe_tl.x() + probe_btn.width() + 4)
            y_start = max(45, probe_tl.y() - 4)
            y_end = min(host.height() - 10, probe_tl.y() + probe_btn.height() + 4)
            mid_img = host.grab().toImage()
            mid_pts = [
                (x, y)
                for y in range(y_start, y_end)
                for x in range(x_start, x_end)
                if mid_img.pixelColor(x, y).red() < 120
                and mid_img.pixelColor(x, y).green() < 120
                and mid_img.pixelColor(x, y).blue() < 120
            ]
            self.assertTrue(mid_pts)

            host.settings_anim_group.stop()
            host.settings_anim_group.finished.emit()
            self.app.processEvents()
            self.assertIsNone(host.settings_panel.graphicsEffect())
            self.assertIsNone(host.settings_panel.scroll.graphicsEffect())
            self.assertFalse(host.settings_panel._transition_active)

            fin_img = host.grab().toImage()
            fin_pts = [
                (x, y)
                for y in range(y_start, y_end)
                for x in range(x_start, x_end)
                if fin_img.pixelColor(x, y).red() < 120
                and fin_img.pixelColor(x, y).green() < 120
                and fin_img.pixelColor(x, y).blue() < 120
            ]
            self.assertTrue(fin_pts)
            mid_cx = sum(p[0] for p in mid_pts) / len(mid_pts)
            fin_cx = sum(p[0] for p in fin_pts) / len(fin_pts)
            mid_cy = sum(p[1] for p in mid_pts) / len(mid_pts)
            fin_cy = sum(p[1] for p in fin_pts) / len(fin_pts)
            self.assertLessEqual(abs(mid_cx - fin_cx), 1.5)
            self.assertLessEqual(abs(mid_cy - fin_cy), 1.5)
            self.assertLessEqual(abs(min(p[0] for p in mid_pts) - min(p[0] for p in fin_pts)), 2)
            self.assertLessEqual(abs(max(p[0] for p in mid_pts) - max(p[0] for p in fin_pts)), 2)

            host.toggle_settings()
            self.assertFalse(host._is_settings_open())
            self.assertEqual(host.settings_panel.minimumWidth(), target_w)
            self.assertEqual(host.settings_panel.maximumWidth(), target_w)

            host.toggle_settings()
            self.assertTrue(host._is_settings_open())
            self.assertEqual(host._get_settings_animator().active_direction, "open")
            host.settings_anim_group.stop()
            host.settings_anim_group.finished.emit()
            self.app.processEvents()
            self.assertIsNone(host.settings_panel.graphicsEffect())
            self.assertFalse(host.settings_panel._transition_active)

            host.toggle_settings()
            host.settings_anim_group.stop()
            host.settings_anim_group.finished.emit()
            self.app.processEvents()
            self.assertFalse(host.settings_panel.isVisible())
            self.assertEqual(host.settings_panel.minimumWidth(), target_w)
            self.assertIsNone(host.settings_panel.graphicsEffect())
        finally:
            host._get_settings_animator().stop_active()
            host.close()

        class _FakeMiniMic:
            target_emotion = "neutral"

            def __init__(self):
                self.pause_calls = []
                self.bloom_calls = 0
                self.intro_progress = 0.0
                self.morph_scale = 0.5

            def set_emotion(self, _e):
                return None

            def set_transition_paused(self, paused: bool):
                self.pause_calls.append(bool(paused))

            def trigger_morph_bloom(self, start_scale=0.3, duration=400):
                self.bloom_calls += 1

        class _FakeMiniWindow(QWidget):
            def __init__(self, events):
                super().__init__()
                self.mini_mic = _FakeMiniMic()
                self._events = events

            def show_at(self, x, y):
                self._events.append("mini_show")
                self.move(x, y)
                self.show()

            def hide(self):
                self._events.append("mini_hide")
                super().hide()

        class _MiniSeqProbe(cw_mod.MainWindow):
            def __init__(self, events):
                QWidget.__init__(self)
                self._events = events
                self.NORMAL_WIDTH = 380
                self.EXTENDED_WIDTH = 880
                self.WINDOW_HEIGHT = 560
                self.resize(self.NORMAL_WIDTH, self.WINDOW_HEIGHT)
                self.bg_frame = QWidget(self)
                self.bg_pause_calls = []
                self.bg_frame.set_transition_paused = lambda p: self.bg_pause_calls.append(bool(p))
                self.left_panel = _FakeMiniMic()
                self.left_panel.set_processing = lambda _v: None
                self.mini_window = _FakeMiniWindow(events)
                self.config = {}
                self.current_theme = "dark"
                self._is_mode_animating = False
                self._mini_transition_refs = []
                self._mini_main_animator = FocusWindowAnimator(
                    self,
                    blur_target=self.bg_frame,
                    open_duration_ms=230,
                    close_duration_ms=210,
                    max_blur_radius=10.0,
                    instant_on_offscreen=True,
                )
                self._mini_focus_animator = FocusWindowAnimator(
                    self.mini_window,
                    blur_target=None,
                    open_duration_ms=210,
                    close_duration_ms=190,
                    max_blur_radius=8.0,
                    instant_on_offscreen=True,
                )

            def update_title_icons(self):
                return None

            def _apply_collapsed_geometry(self, on_done=None):
                if callable(on_done):
                    on_done()

            def hide(self):
                self._events.append("main_hide")
                super().hide()

        seq_events = []
        seq_host = _MiniSeqProbe(seq_events)
        try:
            save_calls = []
            with patch.object(cw_mod, "load_config", return_value={}), \
                    patch.object(cw_mod, "save_config", side_effect=lambda cfg: save_calls.append(dict(cfg))):
                seq_host.show()
                seq_host.bg_pause_calls.clear()
                seq_host._start_mini_enter_transition()
                self.app.processEvents()
                self.assertIn("main_hide", seq_events)
                self.assertIn("mini_show", seq_events)
                self.assertLess(seq_events.index("mini_show"), seq_events.index("main_hide"))
                self.assertFalse(seq_host._is_mode_animating)
                self.assertEqual(seq_host.bg_pause_calls, [True, False])
                self.assertEqual(save_calls[-1].get("is_mini_mode"), True)
                self.assertEqual(seq_host.mini_window.mini_mic.bloom_calls, 0)
                self.assertEqual(seq_host.mini_window.mini_mic.intro_progress, 1.0)
                self.assertEqual(seq_host.mini_window.mini_mic.morph_scale, 1.0)

                seq_events.clear()
                seq_host.bg_pause_calls.clear()
                seq_host.restore_from_mini()
                self.app.processEvents()
                self.assertIn("mini_hide", seq_events)
                self.assertTrue(seq_host.isVisible())
                self.assertFalse(seq_host.mini_window.isVisible())
                self.assertFalse(seq_host._is_mode_animating)
                self.assertEqual(seq_host.bg_pause_calls, [True, False])
                self.assertEqual(save_calls[-1].get("is_mini_mode"), False)
                self.assertEqual(seq_host.left_panel.bloom_calls, 0)
                self.assertEqual(seq_host.left_panel.intro_progress, 1.0)
                self.assertEqual(seq_host.left_panel.morph_scale, 1.0)
        finally:
            seq_host.mini_window.close()
            seq_host.close()

    def test_19_combo_popup_design_and_slower_startup_tray_focus(self):
        from PyQt6.QtCore import QEasingCurve
        from gui.controllers.focus_animator import FOCUS_OPEN_DURATION_MS, FocusWindowAnimator
        from gui.controllers.tray_ipc_controller import TrayIpcController
        from gui.windows.settings_window import NoScrollComboBox, SettingsFrame

        combo = NoScrollComboBox()
        try:
            combo.addItem("Тёмная", "dark")
            combo.addItem("Светлая", "light")
            popup = combo._popup
            self.assertTrue(bool(popup.windowFlags() & Qt.WindowType.NoDropShadowWindowHint))
            self.assertTrue(popup.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))

            combo.set_theme("dark")
            self.assertEqual(popup.current_theme, "dark")
            self.assertEqual(popup.border_radius, 10.0)
            combo.set_theme("light")
            self.assertEqual(popup.current_theme, "light")

            combo.show()
            combo.showPopup()
            self.app.processEvents()
            self.assertTrue(combo._popup_open)
            self.assertTrue(popup.isVisible())
            self.assertGreaterEqual(popup.width(), combo.width())
            img = popup.grab().toImage()
            w, h = img.width(), img.height()
            self.assertGreater(img.pixelColor(w // 2, 1).alpha(), 200)
            self.assertGreater(img.pixelColor(w // 2, h - 2).alpha(), 200)
            popup.item_chosen.emit(1)
            self.app.processEvents()
            self.assertEqual(combo.currentData(), "light")
            self.assertFalse(combo._popup_open)
            self.assertFalse(popup.isVisible())
        finally:
            combo.close()

        settings = SettingsFrame()
        try:
            for attr in ("gender_combo", "combo_portrait_category", "theme_combo", "alarm_sound_combo"):
                self.assertIsInstance(getattr(settings, attr), NoScrollComboBox)
        finally:
            settings.close()

        self.assertGreaterEqual(FOCUS_OPEN_DURATION_MS, 600)
        probe = _TrayHostWindow()
        try:
            probe.is_mini_mode = False
            probe.show_calls = 0

            def _fake_show_normal():
                probe.show_calls += 1
                probe.setWindowOpacity(0.1)
                probe.show()

            probe.showNormal = _fake_show_normal
            probe.setWindowOpacity(0.0)
            ctrl = TrayIpcController(main_window=probe, app=self.app)
            ctrl.wake_window()
            self.assertEqual(probe.show_calls, 1)

            anim_probe = FocusWindowAnimator(probe, instant_on_offscreen=False)
            grp = anim_probe.animate_open(include_pos=False, include_opacity=True)
            self.assertEqual(grp.duration(), FOCUS_OPEN_DURATION_MS)
            self.assertEqual(grp.easingCurve().type(), QEasingCurve.Type.InOutCubic)
            anim_probe.stop_active()
        finally:
            probe.close()

    def test_no_scroll_combobox_closes_without_reopen_flicker(self):
        from gui.windows.settings_window import NoScrollComboBox
        from PyQt6.QtTest import QTest

        host = QWidget()
        host.resize(300, 160)
        combo = NoScrollComboBox(host)
        combo.setGeometry(20, 20, 140, 28)
        combo.addItem("Сигнал 1", "alarm_1")
        combo.addItem("Сигнал 2", "alarm_2")
        host.show()
        self.app.processEvents()
        try:
            # 1. Direct click while open closes popup instead of calling showPopup again.
            combo.showPopup()
            self.app.processEvents()
            self.assertTrue(combo._popup_open)
            self.assertTrue(combo._popup.isVisible())

            QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertFalse(combo._popup_open)
            self.assertFalse(combo._popup.isVisible())

            # 2. Windows Popup outside-click over owner suppresses replayed MouseButtonPress.
            combo.showPopup()
            self.app.processEvents()
            self.assertTrue(combo._popup.isVisible())

            owner_global = combo.mapToGlobal(combo.rect().center())
            popup_local = combo._popup.mapFromGlobal(owner_global)
            press_on_owner = QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                QPointF(popup_local),
                QPointF(owner_global),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(combo._popup, press_on_owner)
            self.assertTrue(combo._popup.testAttribute(Qt.WidgetAttribute.WA_NoMouseReplay))
            combo._popup.hide()
            self.app.processEvents()

            QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertFalse(combo._popup_open)
            self.assertFalse(combo._popup.isVisible())

            # 3. Subsequent intentional click reopens popup and outside click elsewhere does not set WA_NoMouseReplay.
            QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertTrue(combo._popup_open)
            self.assertTrue(combo._popup.isVisible())
            self.assertFalse(combo._popup.testAttribute(Qt.WidgetAttribute.WA_NoMouseReplay))

            outside_global = host.mapToGlobal(QPoint(250, 120))
            outside_local = combo._popup.mapFromGlobal(outside_global)
            press_outside = QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                QPointF(outside_local),
                QPointF(outside_global),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(combo._popup, press_outside)
            self.assertFalse(combo._popup.testAttribute(Qt.WidgetAttribute.WA_NoMouseReplay))
        finally:
            combo.hidePopup()
            host.close()

    def test_21_top_bar_icons_unclipped_and_viewbox_padded(self):
        from PyQt6.QtWidgets import QHBoxLayout
        from gui.widgets.chat_widgets import (
            CollapsibleToolbarGroup,
            EmotionHoverButton,
            SVG_CHAT,
            SVG_CHEVRON_RIGHT,
            SVG_GAMEPAD,
            SVG_MINI,
            SVG_MINIMIZE,
            SVG_POWER,
            SVG_SETTINGS,
            SVG_STUDIO,
            SVG_VOLUME,
            TitleBarFadeContainer,
            render_svg_icon,
        )

        tb = TitleBarFadeContainer()
        tb.setObjectName("TitleBtnsWidget")
        lay = QHBoxLayout(tb)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(3)
        grp = CollapsibleToolbarGroup(tb)
        btn_toggle = EmotionHoverButton(SVG_CHEVRON_RIGHT)
        grp.set_toggle_button(btn_toggle)
        grp_btns = [EmotionHoverButton(s) for s in (SVG_GAMEPAD, SVG_VOLUME, SVG_STUDIO, SVG_MINI)]
        for b in grp_btns:
            grp.add_button(b)
        grp.set_collapsed(False, animate=False)
        btn_chat = EmotionHoverButton(SVG_CHAT)
        btn_set = EmotionHoverButton(SVG_SETTINGS)
        btn_min = EmotionHoverButton(SVG_MINIMIZE)
        btn_pow = EmotionHoverButton(SVG_POWER)
        lay.addWidget(grp)
        for b in (btn_chat, btn_set, btn_min, btn_pow):
            lay.addWidget(b)
        tb.show()
        self.app.processEvents()
        try:
            self.assertGreaterEqual(tb.height(), 34)
            self.assertEqual(grp.height(), 28)
            self.assertLess(grp_btns[0].geometry().bottom(), grp.height())
            self.assertLess(btn_set.geometry().bottom(), tb.height() - 1)
            self.assertLess(btn_pow.geometry().bottom(), tb.height() - 1)

            all_btns = [btn_toggle] + grp_btns + [btn_chat, btn_set, btn_min, btn_pow]
            centers = [b.mapTo(tb, b.rect().center()).x() for b in all_btns]
            diffs = [centers[i] - centers[i - 1] for i in range(1, len(centers))]
            self.assertEqual(diffs, [31] * (len(all_btns) - 1))

            for svg in (SVG_SETTINGS, SVG_POWER, SVG_CHAT, SVG_VOLUME):
                img = render_svg_icon(svg, "#ded7c4", 16).pixmap(16, 16).toImage()
                clipped = sum(
                    1
                    for i in range(img.width())
                    if img.pixelColor(i, 0).alpha() > 200
                    or img.pixelColor(i, img.height() - 1).alpha() > 200
                    or img.pixelColor(0, i).alpha() > 200
                    or img.pixelColor(img.width() - 1, i).alpha() > 200
                )
                self.assertEqual(clipped, 0)
        finally:
            tb.close()

    def test_22_nickname_limit_and_studio_message_alignment(self):
        from PyQt6.QtGui import QColor
        from PyQt6.QtWidgets import QVBoxLayout, QWidget
        from core.utils.config import MAX_USER_NAME_LENGTH, sanitize_user_name
        from gui.dialogs.onboarding_wizard import OnboardingWizard
        from gui.windows.settings_window import SettingsFrame
        from gui.windows.studio_frame import SmoothScrollArea, StudioAkiraStream, StudioUserMessage

        self.assertEqual(MAX_USER_NAME_LENGTH, 12)
        self.assertEqual(sanitize_user_name("ОченьДлинноеИмяПользователя"), "ОченьДлинное")
        self.assertEqual(sanitize_user_name("   "), "друг")

        sf = SettingsFrame()
        wiz = OnboardingWizard(config={"user_name": "ОченьДлинноеИмяПользователя"})
        sc = SmoothScrollArea()
        try:
            self.assertEqual(sf.name_input.maxLength(), 12)
            self.assertEqual(wiz.name_input.maxLength(), 12)
            self.assertLessEqual(len(wiz.name_input.text()), 12)

            sc.setWidgetResizable(True)
            fw = QWidget()
            fw.setMinimumWidth(0)
            outer = QVBoxLayout(fw)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)
            mc = QWidget(fw)
            mc.setMinimumWidth(0)
            fl = QVBoxLayout(mc)
            fl.setContentsMargins(0, 4, 4, 8)
            fl.setSpacing(12)
            outer.addWidget(mc)
            outer.addStretch(1)
            sc.setWidget(fw)
            sc.resize(420, 400)

            um = StudioUserMessage(
                "Сообщение со ссылкой https://example.com/aaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                user_name="ОченьДлинноеИмяПользователя",
                font_family="Arial",
                parent=mc,
            )
            am = StudioAkiraStream("Ответ Акиры", QColor("#ffd54f"), font_family="Arial", parent=mc)
            fl.addWidget(um)
            fl.addWidget(am)
            sc.show()
            self.app.processEvents()
            self.app.processEvents()

            self.assertEqual(um.header.text(), "ОченьДлинное")
            self.assertLessEqual(fw.width(), sc.viewport().width())
            self.assertEqual(um.geometry().left(), am.geometry().left())
            self.assertEqual(um.geometry().right(), am.geometry().right())
        finally:
            sf.close()
            wiz.close()
            sc.close()

    def test_23_chat_history_feed_no_empty_void_after_many_cloud_messages(self):
        from PyQt6.QtWidgets import QVBoxLayout, QWidget
        from gui.widgets.chat_widgets import ChatFrame

        win = QWidget()
        win.resize(376, 560)
        lay = QVBoxLayout(win)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QWidget(), 1)
        cf = ChatFrame()
        cf.setFixedHeight(280)
        lay.addWidget(cf)
        win.show()
        self.app.processEvents()
        try:
            for idx in range(140):
                cf.chat_history.append(
                    f"Акира: Ответ {idx} " + "текст сообщения для заполнения высоты " * 6
                )
            self.app.processEvents()
            self.app.processEvents()

            fw = cf.chat_history.feed_widget
            first_w = cf.chat_history.feed_layout.itemAt(0).widget()
            last_w = cf.chat_history.feed_layout.itemAt(cf.chat_history.feed_layout.count() - 1).widget()
            self.assertEqual(cf.chat_history.feed_layout.count(), 140)
            self.assertGreaterEqual(first_w.height(), 100)
            self.assertLessEqual(fw.height() - last_w.geometry().bottom(), 20)
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
