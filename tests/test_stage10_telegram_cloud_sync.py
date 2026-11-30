import asyncio
import io
import json
import os
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage10TelegramCloudSync(unittest.TestCase):
    def test_01_no_hash_comments_in_new_telegram_sync_blocks(self):
        test_src = Path(__file__).read_text(encoding="utf-8")
        tokens = list(tokenize.generate_tokens(io.StringIO(test_src).readline))
        self.assertEqual([t for t in tokens if t.type == tokenize.COMMENT], [])

        bot_src = (ROOT_DIR / "services" / "telegram" / "telegram_bot.py").read_text(encoding="utf-8")
        start = bot_src.index("def build_cloud_profile_payload")
        end = bot_src.index("class DownloadWatcher")
        bot_tokens = list(tokenize.generate_tokens(io.StringIO(bot_src[start:end]).readline))
        self.assertEqual([t for t in bot_tokens if t.type == tokenize.COMMENT], [])

    def test_02_pairing_pending_rejected_and_success_cloud_sync(self):
        from core.utils.config import DEFAULT_CONFIG
        from services.telegram import telegram_bot as tg_mod

        self.assertTrue(DEFAULT_CONFIG["telegram_cloud_chat_enabled"])

        with tempfile.TemporaryDirectory(prefix="akira_tg_sync_") as tmp:
            pairing_file = Path(tmp) / "pairing_session.json"
            stored_cfg = {
                "user_name": "Светозар",
                "user_gender": "male",
                "is_developer": True,
                "telegram_cloud_chat_enabled": True,
                "api_keys": {"routerai": "sk-router-123"},
            }
            sent_ws_messages = []

            class _FakeWS:
                closed = False

                async def send(self, raw_msg: str):
                    sent_ws_messages.append(json.loads(raw_msg))

            bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
            bot.ws = _FakeWS()
            bot.loop = asyncio.new_event_loop()

            try:
                with patch.object(tg_mod, "PAIRING_PATH", pairing_file), \
                        patch.object(tg_mod, "load_config", return_value=stored_cfg), \
                        patch.object(tg_mod, "save_config", side_effect=lambda c: stored_cfg.update(c)):

                    asyncio.run(bot._handle_server_message({
                        "action": "pairing_pending",
                        "user_id": 777,
                        "user_name": "Alice",
                    }))
                    sess_pending = json.loads(pairing_file.read_text(encoding="utf-8"))
                    self.assertEqual(sess_pending["status"], "approval_pending")
                    self.assertNotIn("telegram_admin_id", stored_cfg["api_keys"])

                    asyncio.run(bot._handle_server_message({
                        "action": "pairing_rejected",
                        "user_id": 777,
                    }))
                    sess_rej = json.loads(pairing_file.read_text(encoding="utf-8"))
                    self.assertEqual(sess_rej["status"], "rejected")
                    self.assertNotIn("telegram_admin_id", stored_cfg["api_keys"])

                    asyncio.run(bot._handle_server_message({
                        "action": "pairing_success",
                        "user_id": 999,
                        "user_name": "Свят",
                    }))
                    sess_ok = json.loads(pairing_file.read_text(encoding="utf-8"))
                    self.assertEqual(sess_ok["status"], "paired")
                    self.assertEqual(stored_cfg["api_keys"]["telegram_admin_id"], 999)
                    self.assertEqual(len(sent_ws_messages), 1)
                    pkt = sent_ws_messages[0]
                    self.assertEqual(pkt["action"], "sync_cloud_profile")
                    self.assertEqual(pkt["routerai_key"], "sk-router-123")
                    self.assertEqual(pkt["user_name"], "Светозар")
                    self.assertEqual(pkt["user_gender"], "male")
                    self.assertTrue(pkt["is_developer"])
                    self.assertTrue(pkt["cloud_enabled"])

                    tg_mod.is_cloud_profile_synced = False
                    asyncio.run(bot._handle_server_message({"action": "cloud_profile_synced"}))
                    self.assertTrue(tg_mod.is_cloud_profile_synced)
            finally:
                bot.loop.close()

    def test_03_dialog_statuses_and_settings_cloud_toggle(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QLabel, QMainWindow
        from gui.dialogs.telegram_pair_dialog import TelegramPairDialog
        from gui.windows.settings_window import SettingsFrame
        from services.telegram import telegram_bot as tg_mod

        app = QApplication.instance() or QApplication(sys.argv)
        with tempfile.TemporaryDirectory(prefix="akira_tg_ui_") as tmp:
            sess_file = Path(tmp) / "pairing_session.json"
            with patch("gui.dialogs.telegram_pair_dialog.get_user_data_path", return_value=str(sess_file)), \
                    patch("gui.dialogs.telegram_pair_dialog.register_pairing_token"), \
                    patch("gui.dialogs.telegram_pair_dialog.load_config", return_value={"theme": "dark"}):
                dlg = TelegramPairDialog("Arian")
                try:
                    sess_file.write_text(json.dumps({"status": "approval_pending", "user_id": 1, "user_name": "Test"}), encoding="utf-8")
                    dlg._check_pairing_status()
                    self.assertIn("Ожидание подтверждения доступа Создателем", dlg.status_lbl.text())
                    self.assertTrue(dlg.poll_timer.isActive())

                    sess_file.write_text(json.dumps({"status": "rejected", "user_id": 1}), encoding="utf-8")
                    dlg._check_pairing_status()
                    self.assertIn("Заявка на подключение отклонена Создателем", dlg.status_lbl.text())
                    self.assertFalse(dlg.poll_timer.isActive())
                finally:
                    dlg.close()
                    dlg.deleteLater()

        host = QMainWindow()
        panel = SettingsFrame(host)
        try:
            self.assertTrue(hasattr(panel, "telegram_cloud_toggle"))
            self.assertTrue(hasattr(panel, "lbl_tg_cloud_status"))
            panel.routerai_key = ""
            panel.telegram_cloud_toggle.setChecked(True)
            panel._update_telegram_cloud_status_ui()
            self.assertIn("Нужен ключ RouterAI", panel.lbl_tg_cloud_status.text())

            tg_mod.is_cloud_profile_synced = False
            panel.routerai_key = "sk-live"
            panel._update_telegram_cloud_status_ui()
            self.assertEqual(panel.lbl_tg_cloud_status.text(), "✓ Готов к синхронизации")

            tg_mod.is_cloud_profile_synced = True
            panel._update_telegram_cloud_status_ui()
            self.assertIn("синхронизирован", panel.lbl_tg_cloud_status.text())

            label_texts = [lbl.text() for lbl in panel.findChildren(QLabel)]
            self.assertIn("Облачный чат в Telegram", label_texts)
            self.assertFalse(any("когда ПК выключен" in t for t in label_texts))

            panel.set_theme("light")
            self.assertEqual(panel.telegram_cloud_toggle.theme, "light")
            self.assertEqual(panel.telegram_cloud_toggle.theme, panel.autostart_toggle.theme)

            panel.set_theme("dark")
            self.assertEqual(panel.telegram_cloud_toggle.theme, "dark")
            self.assertEqual(panel.telegram_cloud_toggle.theme, panel.autostart_toggle.theme)
        finally:
            panel.deleteLater()
            host.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
