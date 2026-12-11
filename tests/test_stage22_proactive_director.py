import asyncio
import datetime
import io
import os
import sys
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent


def _find_comments(path: Path) -> list[tuple[int, str]]:
    found = []
    source = path.read_text(encoding="utf-8")
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            found.append((tok.start[0], tok.string))
    return found


class TestStage22ProactiveDirector(unittest.TestCase):
    def test_01_zero_comments_and_config_default(self):
        comments = _find_comments(ROOT_DIR / "services" / "proactive_director.py")
        self.assertEqual(comments, [], f"Unexpected comments: {comments}")

        from core.utils.config import DEFAULT_CONFIG
        self.assertEqual(DEFAULT_CONFIG.get("chattiness_mode"), "balanced")

    def test_02_proactive_dispatch_urgent_bypasses_game_mode_and_whisper(self):
        from services.proactive_director import deliver_proactive_dispatch_to_main_window

        mw = MagicMock()
        mw._is_shutting_down = False
        mw.is_game_mode = True
        mw.is_muted = True
        mw.tts_thread.isRunning.return_value = True
        mw._is_user_actively_chatting.return_value = True
        mw.config = {"is_whisper_mode": True}

        delivered = deliver_proactive_dispatch_to_main_window(
            mw,
            {
                "action": "proactive_dispatch",
                "category": "urgent",
                "text": "В комнате замечен посторонний!",
                "whisper": True,
                "timestamp": 1765440000.0,
            },
            now=datetime.datetime(2026, 12, 11, 23, 15),
        )
        self.assertTrue(delivered)
        mw.chat_history.add_akira_message.assert_called_once()
        shown_text = mw.chat_history.add_akira_message.call_args[0][0]
        self.assertIn("⚠️", shown_text)
        mw.speak_reply.assert_called_once_with("В комнате замечен посторонний!", is_whisper=False)

    def test_03_proactive_dispatch_banter_care_gates_and_whisper(self):
        from services.proactive_director import deliver_proactive_dispatch_to_main_window

        mw = MagicMock()
        mw._is_shutting_down = False
        mw.is_game_mode = True
        mw.is_muted = False
        mw.tts_thread.isRunning.return_value = False
        mw._is_user_actively_chatting.return_value = False
        mw.config = {"is_whisper_mode": False}

        blocked = deliver_proactive_dispatch_to_main_window(
            mw,
            {"action": "proactive_dispatch", "category": "banter", "text": "Как настроение?", "whisper": False},
            now=datetime.datetime(2026, 12, 11, 14, 0),
        )
        self.assertFalse(blocked)
        mw.speak_reply.assert_not_called()

        mw.is_game_mode = False
        ok_whisper = deliver_proactive_dispatch_to_main_window(
            mw,
            {"action": "proactive_dispatch", "category": "banter", "text": "Шепчу по секрету", "whisper": True},
            now=datetime.datetime(2026, 12, 11, 14, 0),
        )
        self.assertTrue(ok_whisper)
        mw.speak_reply.assert_called_with("Шепчу по секрету", is_whisper=True)

        mw.speak_reply.reset_mock()
        mw.is_muted = True
        care_silent = deliver_proactive_dispatch_to_main_window(
            mw,
            {"action": "proactive_dispatch", "category": "care", "text": "Выпей тёплого чая", "whisper": False},
            now=datetime.datetime(2026, 12, 11, 15, 0),
        )
        self.assertTrue(care_silent)
        mw.speak_reply.assert_not_called()

    def test_04_ws_dispatch_activity_ping_throttle_and_chattiness_setting(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from gui.windows.settings_window import SettingsFrame
        from services.telegram import telegram_bot as tg_mod

        app = QApplication.instance() or QApplication(sys.argv)
        enqueued = []
        tg_mod._last_activity_ping_mono = 0.0

        with patch.object(tg_mod, "_enqueue_message", side_effect=lambda p: enqueued.append(p)):
            self.assertTrue(tg_mod.send_user_activity_ping(now_mono=100.0))
            self.assertFalse(tg_mod.send_user_activity_ping(now_mono=130.0))
            self.assertTrue(tg_mod.send_user_activity_ping(now_mono=165.0))
            self.assertEqual([m["action"] for m in enqueued], ["user_activity_ping", "user_activity_ping"])

            enqueued.clear()
            tg_mod.send_proactive_event("spark", "desktop_task_done", {"text": "Сборка готова"}, delay_sec=5)
            self.assertEqual(enqueued[0]["action"], "push_proactive_event")
            self.assertEqual(enqueued[0]["category"], "spark")
            self.assertEqual(enqueued[0]["delay_sec"], 5)

            enqueued.clear()
            tg_mod.send_chattiness_mode("chatty")
            self.assertEqual(enqueued[0], {"action": "set_chattiness_mode", "mode": "chatty"})

        client = tg_mod.TelegramBotThread()
        received = []
        client.proactive_dispatch_received.connect(lambda p: received.append(p))
        asyncio.run(
            client._handle_server_message(
                {
                    "action": "proactive_dispatch",
                    "category": "spark",
                    "text": "Идея для проекта!",
                    "whisper": False,
                    "timestamp": 1765440000.0,
                }
            )
        )
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["category"], "spark")

        saved_cfg = {}
        pushed_modes = []
        fake_cfg = {"theme": "dark", "chattiness_mode": "balanced", "api_keys": {}, "modules": {}}
        with patch("gui.windows.settings_window.load_config", side_effect=lambda: dict(fake_cfg)), \
                patch("gui.windows.settings_window.save_config", side_effect=lambda c: saved_cfg.update(c)), \
                patch("services.telegram.telegram_bot.send_chattiness_mode", side_effect=lambda m: pushed_modes.append(m)):
            sf = SettingsFrame()
            try:
                idx = sf.chattiness_combo.findData("chatty")
                self.assertGreaterEqual(idx, 0)
                sf.chattiness_combo.setCurrentIndex(idx)
                sf.save_settings()
                self.assertEqual(saved_cfg.get("chattiness_mode"), "chatty")
                self.assertIn("chatty", pushed_modes)
            finally:
                sf.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
