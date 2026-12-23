import io
import os
import sys
import tokenize
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage19WindowNavigation(unittest.TestCase):
    def test_01_no_hash_comments_in_window_navigator(self):
        target = ROOT_DIR / "gui" / "controllers" / "window_navigator.py"
        src = target.read_text(encoding="utf-8")
        comments = [
            tok.string
            for tok in tokenize.generate_tokens(io.StringIO(src).readline)
            if tok.type == tokenize.COMMENT
        ]
        self.assertEqual(comments, [])

    def test_02_parse_all_move_commands_and_no_music_conflicts(self):
        from gui.controllers.window_navigator import parse_window_move_command

        self.assertEqual(parse_window_move_command("сдвинься влево"), "left")
        self.assertEqual(parse_window_move_command("к правому краю"), "right")
        self.assertEqual(parse_window_move_command("уйди вверх"), "top")
        self.assertEqual(parse_window_move_command("вниз"), "bottom")
        self.assertEqual(parse_window_move_command("вернись в центр"), "center")
        self.assertEqual(parse_window_move_command("по центру"), "center")
        self.assertEqual(parse_window_move_command("в правый верхний угол"), "top_right")
        self.assertEqual(parse_window_move_command("в верхний правый угол"), "top_right")
        self.assertEqual(parse_window_move_command("сдвинься в правый угол"), "top_right")
        self.assertEqual(parse_window_move_command("в левый угол"), "top_left")
        self.assertEqual(parse_window_move_command("в уголок"), "dodge")
        self.assertEqual(parse_window_move_command("в нижний левый угол"), "bottom_left")
        self.assertEqual(parse_window_move_command("чуть левее"), "nudge_left")
        self.assertEqual(parse_window_move_command("подвинься правее"), "nudge_right")
        self.assertEqual(parse_window_move_command("немного выше"), "nudge_up")
        self.assertEqual(parse_window_move_command("чуть ниже"), "nudge_down")
        self.assertEqual(parse_window_move_command("отойди, закрыла обзор"), "dodge")
        self.assertEqual(parse_window_move_command("на второй монитор"), "next_screen")
        self.assertEqual(parse_window_move_command("на следующий монитор"), "next_screen")

        self.assertIsNone(parse_window_move_command("следующий трек"))
        self.assertIsNone(parse_window_move_command("перемотай трек на 30 секунд вперёд"))
        self.assertIsNone(parse_window_move_command("сделай звук потише"))

    def test_03_clamping_edges_nudge_dodge_and_multi_monitor(self):
        from PyQt6.QtCore import QPoint, QRect
        from gui.controllers.window_navigator import compute_target_position, pick_move_phrase

        avail = QRect(0, 0, 1920, 1040)
        win_w, win_h = 380, 560

        pos_left, _ = compute_target_position("left", QPoint(700, 300), win_w, win_h, avail)
        self.assertEqual(pos_left, QPoint(16, 300))

        pos_right, _ = compute_target_position("right", QPoint(200, 300), win_w, win_h, avail)
        self.assertEqual(pos_right, QPoint(1919 - 380 - 16, 300))

        pos_nudge_clamped, _ = compute_target_position("nudge_left", QPoint(50, 100), win_w, win_h, avail)
        self.assertEqual(pos_nudge_clamped.x(), 16)

        pos_dodge, _ = compute_target_position(
            "dodge",
            QPoint(200, 200),
            win_w,
            win_h,
            avail,
            cursor_pos=QPoint(100, 100),
        )
        self.assertEqual(pos_dodge.x(), 1919 - 380 - 16)
        self.assertEqual(pos_dodge.y(), 1039 - 560 - 16)

        pos_dodge_alt, _ = compute_target_position(
            "dodge",
            pos_dodge,
            win_w,
            win_h,
            avail,
            cursor_pos=QPoint(100, 100),
        )
        self.assertEqual(pos_dodge_alt.x(), 16)

        pos_single, is_single = compute_target_position(
            "next_screen",
            QPoint(400, 200),
            win_w,
            win_h,
            avail,
            screens_avail=[avail],
            current_screen_idx=0,
        )
        self.assertIsNone(pos_single)
        self.assertTrue(is_single)
        self.assertIn("один монитор", pick_move_phrase("next_screen", single_monitor=True))

        avail2 = QRect(1920, 0, 1920, 1040)
        pos_second, is_single2 = compute_target_position(
            "next_screen",
            QPoint(16, 16),
            win_w,
            win_h,
            avail,
            screens_avail=[avail, avail2],
            current_screen_idx=0,
        )
        self.assertFalse(is_single2)
        self.assertEqual(pos_second, QPoint(1920 + 16, 16))

    def test_04_whoosh_qproperty_animation_and_command_parser(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QEasingCurve, QPoint
        from PyQt6.QtWidgets import QApplication, QWidget
        from core.nlp.parser.command_parser import CommandParser
        from gui.controllers.window_navigator import WHOOSH_DURATION_MS, animate_window_to_position

        parser = CommandParser.__new__(CommandParser)
        self.assertEqual(parser._check_rules("в правый верхний угол"), "move_window")
        self.assertEqual(parser._check_rules("отойди в сторону"), "move_window")
        self.assertEqual(parser._check_rules("на следующий монитор"), "move_window")
        self.assertEqual(parser._check_rules("следующий трек"), "media_next_track")

        app = QApplication.instance() or QApplication(sys.argv)
        win = QWidget()
        win.resize(300, 300)
        win.move(100, 100)
        try:
            anim1 = animate_window_to_position(win, QPoint(400, 250), persist=False)
            self.assertEqual(anim1.duration(), WHOOSH_DURATION_MS)
            self.assertEqual(anim1.easingCurve().type(), QEasingCurve.Type.OutCubic)
            self.assertEqual(anim1.endValue(), QPoint(400, 250))

            anim2 = animate_window_to_position(win, QPoint(600, 300), persist=False)
            self.assertEqual(anim2.endValue(), QPoint(600, 300))
            anim2.setCurrentTime(WHOOSH_DURATION_MS)
            app.processEvents()
            self.assertEqual(win.pos(), QPoint(600, 300))
        finally:
            win.close()
            win.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
