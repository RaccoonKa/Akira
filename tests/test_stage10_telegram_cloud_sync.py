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
            self.assertFalse(hasattr(panel, "telegram_cloud_toggle"))
            self.assertFalse(hasattr(panel, "lbl_tg_cloud_status"))
            self.assertFalse(hasattr(panel, "btn_capabilities"))

            label_texts = [lbl.text() for lbl in panel.findChildren(QLabel)]
            self.assertNotIn("Облачный чат в Telegram", label_texts)
            self.assertFalse(any("когда ПК выключен" in t for t in label_texts))

            saved_cfg = {}
            with patch("gui.windows.settings_window.load_config", return_value={"api_keys": {"telegram_admin_id": 42}, "modules": {}}), \
                 patch("gui.windows.settings_window.save_config", side_effect=lambda data: saved_cfg.update(data)), \
                 patch("services.telegram.telegram_bot.sync_cloud_profile_to_server"):
                panel.save_settings()
            self.assertTrue(saved_cfg.get("telegram_cloud_chat_enabled"))

            panel.set_theme("light")
            self.assertEqual(panel.autostart_toggle.theme, "light")
            self.assertEqual(panel.face_rec_toggle.theme, "light")

            panel.set_theme("dark")
            self.assertEqual(panel.autostart_toggle.theme, "dark")
            self.assertEqual(panel.face_rec_toggle.theme, "dark")
        finally:
            panel.deleteLater()
            host.deleteLater()
            app.processEvents()

    def test_04_pairing_path_migration_and_unified_hub_url_resolution(self):
        from core.system.actions import SystemActions
        from core.utils import config as cfg_mod
        from services.model_resolver import ModelResolver
        from services.telegram import telegram_bot as tg_mod

        self.assertTrue(
            str(tg_mod.DEFAULT_PAIRING_PATH).endswith(os.path.join("telegram", "pairing_session.json"))
        )

        with tempfile.TemporaryDirectory(prefix="akira_pair_mig_") as tmp:
            legacy_file = Path(tmp) / "pairing_session.json"
            target_file = Path(tmp) / "telegram" / "pairing_session.json"
            payload = {"token": "abc12345", "expires_at": 1999999999.0, "status": "pending"}
            legacy_file.write_text(json.dumps(payload), encoding="utf-8")

            with patch.object(tg_mod, "DEFAULT_PAIRING_PATH", target_file), \
                    patch.object(tg_mod, "PAIRING_PATH", target_file), \
                    patch.object(
                        tg_mod,
                        "get_user_data_path",
                        side_effect=lambda *p: str(Path(tmp).joinpath(*p)),
                    ):
                loaded = tg_mod._read_pairing_session()
                self.assertEqual(loaded, payload)
                self.assertTrue(target_file.exists())
                self.assertFalse(legacy_file.exists())

        with patch.dict(os.environ, {}, clear=False), \
                patch.object(cfg_mod, "_read_private_json_file", return_value={}):
            os.environ.pop("AKIRA_HUB_URL", None)
            self.assertEqual(
                cfg_mod.get_hub_base_url({"hub_url": "http://10.0.0.5:9000/"}),
                "http://10.0.0.5:9000",
            )
            self.assertEqual(
                cfg_mod.get_hub_ws_url("dev-1", {"hub_url": "http://10.0.0.5:9000"}),
                "ws://10.0.0.5:9000/ws/dev-1",
            )

        with patch.dict(os.environ, {"AKIRA_HUB_URL": "https://hub.example.test:8443/"}, clear=False):
            self.assertEqual(cfg_mod.get_hub_base_url({}), "https://hub.example.test:8443")
            self.assertEqual(
                cfg_mod.get_hub_ws_url("dev-2", {}),
                "wss://hub.example.test:8443/ws/dev-2",
            )
            resolver = ModelResolver(cache_path=str(Path(tempfile.gettempdir()) / "unused_mr.json"), auto_sync=False)
            self.assertEqual(resolver.vps_url, "https://hub.example.test:8443/api/models-config")

            seen_weather_urls = []

            class _OkWeatherResp:
                status_code = 200

                def json(self):
                    return {"status": "ok", "daily": [{"date": "2026-12-05", "temp_max": 5, "temp_min": 1, "code": 0}]}

            with patch("core.system.actions.weather_session.get", side_effect=lambda url, timeout=None, headers=None: (seen_weather_urls.append(url), _OkWeatherResp())[1]):
                w = SystemActions._fetch_weather_data("Калининград")
                self.assertIsNotNone(w)
                self.assertEqual(len(seen_weather_urls), 1)
                self.assertTrue(seen_weather_urls[0].startswith("https://hub.example.test:8443/api/weather?city="))

    def test_05_recent_commits_in_snapshot_and_push_git_commits_ws(self):
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory(prefix="akira_tg_commits_") as tmp:
            commits_file = Path(tmp) / "git_commits.json"
            sample_commits = [
                {
                    "seq_num": i,
                    "hash": f"{i:040x}",
                    "short_hash": f"{i:07x}",
                    "repo_name": "Akira",
                    "branch": "sources",
                    "author_name": "Akira",
                    "subject": f"commit #{i}",
                    "files_changed": 2,
                    "committed_at": 1796500000 - i,
                }
                for i in range(1, 51)
            ]
            commits_file.write_text(
                json.dumps({"version": 1, "commits": sample_commits}, ensure_ascii=False),
                encoding="utf-8",
            )

            class _FakeMemory:
                def get_memory_summary(self, max_chars=2000):
                    return "fact: developer"

            class _FakeLLM:
                memory = _FakeMemory()

                def export_compact_snapshot(self, max_messages=14, max_chars=1800):
                    return [{"role": "user", "content": "hi"}]

            class _FakeParser:
                llm = _FakeLLM()

            with patch(
                "core.system.git_commit_memory.get_user_data_path",
                return_value=str(commits_file),
            ):
                snapshot = tg_mod.build_context_snapshot_payload(parser=_FakeParser())
                self.assertEqual(snapshot["action"], "push_context_snapshot")
                self.assertIn("recent_commits", snapshot)
                self.assertEqual(len(snapshot["recent_commits"]), 50)
                self.assertEqual(snapshot["recent_commits"][0]["seq_num"], 1)
                self.assertEqual(snapshot["recent_commits"][49]["seq_num"], 50)

            sent_ws_messages = []

            class _FakeWS:
                closed = False

                async def send(self, raw_msg: str):
                    sent_ws_messages.append(json.loads(raw_msg))

            bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
            bot.ws = _FakeWS()
            loop = asyncio.new_event_loop()
            bot.loop = loop

            async def _run_bot_push():
                bot.loop = asyncio.get_running_loop()
                prev_client = tg_mod.active_ws_client
                tg_mod.active_ws_client = bot
                try:
                    ok = tg_mod.push_git_commits_to_server(sample_commits[:3], force=True)
                    self.assertTrue(ok)
                    await asyncio.sleep(0.05)

                    with patch.object(
                        tg_mod,
                        "scan_git_commits_with_diff",
                        return_value=(sample_commits[:2], [], False),
                    ):
                        self.assertFalse(tg_mod.scan_and_push_git_commits())

                    with patch.object(
                        tg_mod,
                        "scan_git_commits_with_diff",
                        return_value=(sample_commits[:2], [sample_commits[0]], True),
                    ):
                        self.assertTrue(tg_mod.scan_and_push_git_commits())
                        await asyncio.sleep(0.05)
                finally:
                    tg_mod.active_ws_client = prev_client

            try:
                loop.run_until_complete(_run_bot_push())
            finally:
                loop.close()

            self.assertEqual(len(sent_ws_messages), 2)
            self.assertEqual(sent_ws_messages[0]["action"], "push_git_commits")
            self.assertEqual(len(sent_ws_messages[0]["commits"]), 3)
            self.assertEqual(sent_ws_messages[1]["action"], "push_git_commits")
            self.assertEqual(len(sent_ws_messages[1]["commits"]), 2)

    def test_06_https_hub_url_converts_to_wss_without_port_8000(self):
        from core.utils import config as cfg_mod
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory(prefix="akira_wss_hub_") as tmp:
            tmp_path = Path(tmp)
            private_dir = tmp_path / "private"
            private_dir.mkdir(parents=True)
            (private_dir / "hub_config.json").write_text(
                json.dumps({"hub_url": "https://akira-hub.duckdns.org/"}),
                encoding="utf-8",
            )

            stale_cfg = {"hub_url": "http://10.0.0.99:8000"}
            with patch.dict(os.environ, {}, clear=False), \
                    patch.object(cfg_mod, "USER_DATA_DIR", str(tmp_path)), \
                    patch.object(cfg_mod, "ROOT_DIR", str(tmp_path)), \
                    patch.object(cfg_mod, "load_config", return_value=stale_cfg):
                os.environ.pop("AKIRA_HUB_URL", None)

                base = cfg_mod.get_hub_base_url()
                ws_url = cfg_mod.get_hub_ws_url("dev-https-1")
                tg_ws_url = tg_mod.resolve_telegram_ws_url("dev-https-1")

                self.assertEqual(base, "https://akira-hub.duckdns.org")
                self.assertEqual(ws_url, "wss://akira-hub.duckdns.org/ws/dev-https-1")
                self.assertEqual(tg_ws_url, "wss://akira-hub.duckdns.org/ws/dev-https-1")
                self.assertNotIn(":8000", ws_url)
                self.assertFalse(ws_url.startswith("ws://"))

                self.assertEqual(cfg_mod.get_hub_base_url(stale_cfg), "https://akira-hub.duckdns.org")

                with patch.object(cfg_mod, "_read_private_json_file", return_value={}):
                    http_ws = cfg_mod.get_hub_ws_url("dev-http-1", {"hub_url": "http://10.0.0.5:9000"})
                    self.assertEqual(http_ws, "ws://10.0.0.5:9000/ws/dev-http-1")

                https_ws = cfg_mod.get_hub_ws_url("dev-https-2", {"hub_url": "https://akira-hub.duckdns.org"})
                self.assertEqual(https_ws, "wss://akira-hub.duckdns.org/ws/dev-https-2")
                self.assertNotIn(":8000", https_ws)

    def test_07_play_music_ws_command_yandex_spotify_query_and_errors(self):
        from unittest.mock import MagicMock
        from services.telegram import telegram_bot as tg_mod

        queued_answers = []
        bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
        bot.ws = None

        fake_ym = MagicMock()
        fake_ym.play_my_wave.return_value = True
        fake_ym.play_query.return_value = "Ищу Кино Группа крови"

        fake_sp = MagicMock()
        fake_sp.play_my_wave.return_value = "Включаю твою волну в Spotify"
        fake_sp.play_query.return_value = "Включаю «Группа крови» — Кино в Spotify"

        with patch.object(tg_mod, "_enqueue_message", side_effect=queued_answers.append), \
                patch("core.system.actions.ym_manager", fake_ym), \
                patch("core.system.actions.spotify_manager", fake_sp):
            with patch.object(tg_mod, "load_config", return_value={"music_service": "yandex", "use_spotify": False}):
                asyncio.run(bot._handle_server_message({
                    "action": "play_music",
                    "req_id": "req-ym-default",
                    "payload": {"mode": "default", "query": ""},
                }))
                asyncio.run(bot._handle_server_message({
                    "action": "play_music",
                    "req_id": "req-ym-query",
                    "payload": {"mode": "search", "query": "Кино Группа крови"},
                }))

            with patch.object(tg_mod, "load_config", return_value={"music_service": "spotify", "use_spotify": True}):
                asyncio.run(bot._handle_server_message({
                    "action": "play_music",
                    "req_id": "req-sp-default",
                    "payload": {"mode": "default"},
                }))
                asyncio.run(bot._handle_server_message({
                    "action": "play_music",
                    "req_id": "req-sp-query",
                    "payload": {"query": "Кино"},
                }))

                fake_sp.play_my_wave.return_value = "Авторизуй Spotify в настройках Акиры (кнопка «Войти»)."
                asyncio.run(bot._handle_server_message({
                    "action": "play_music",
                    "req_id": "req-sp-err",
                    "payload": {"mode": "default"},
                }))

            with patch.object(tg_mod, "load_config", return_value={"music_service": "yandex", "use_spotify": False}):
                fake_ym.play_my_wave.return_value = "Чтобы я могла запустить Мою волну, пожалуйста, укажи токен Яндекс Музыки в настройках Акиры!"
                asyncio.run(bot._handle_server_message({
                    "action": "play_music",
                    "req_id": "req-ym-err",
                    "payload": {"mode": "default"},
                }))

        by_req = {item["req_id"]: item["payload"] for item in queued_answers}

        fake_ym.play_my_wave.assert_called()
        fake_ym.play_query.assert_called_once_with("Кино Группа крови")
        fake_sp.play_my_wave.assert_called()
        fake_sp.play_query.assert_called_once_with("Кино")

        self.assertEqual(by_req["req-ym-default"], {"text": "🎵 Включила «Мою волну» в Яндекс Музыке"})
        self.assertEqual(by_req["req-ym-query"], {"text": "🎵 Включила «Кино Группа крови» в Яндекс Музыке"})
        self.assertEqual(by_req["req-sp-default"], {"text": "🎵 Включила твою волну в Spotify"})
        self.assertEqual(by_req["req-sp-query"], {"text": "🎵 Включила «Группа крови» — Кино в Spotify"})
        self.assertIn("error", by_req["req-sp-err"])
        self.assertIn("Авторизуй Spotify", by_req["req-sp-err"]["error"])
        self.assertIn("error", by_req["req-ym-err"])
        self.assertIn("токен Яндекс Музыки", by_req["req-ym-err"]["error"])

    def test_08_sync_now_playing_payload_dedup_and_chat_context_injection(self):
        from unittest.mock import MagicMock
        from core.nlp.generative.llm_provider import LLMProvider
        from services.telegram import telegram_bot as tg_mod

        fake_sp = MagicMock()
        fake_ym = MagicMock()

        fake_sp.get_currently_playing.return_value = {
            "is_playing": True,
            "artist": "Кино",
            "title": "Спокойная ночь",
        }
        fake_ym.get_currently_playing.return_value = None

        with patch("core.system.actions.spotify_manager", fake_sp), \
                patch("core.system.actions.ym_manager", fake_ym), \
                patch.object(tg_mod, "load_config", return_value={"music_service": "spotify", "use_spotify": True}):
            sp_payload = tg_mod.build_now_playing_ws_payload()
            self.assertEqual(
                sp_payload,
                {
                    "action": "sync_now_playing",
                    "is_playing": True,
                    "artist": "Кино",
                    "track": "Спокойная ночь",
                    "service": "Spotify",
                },
            )

        fake_sp.get_currently_playing.return_value = {"is_playing": False, "artist": "Кино", "title": "Спокойная ночь"}
        fake_ym.get_currently_playing.return_value = {
            "is_playing": True,
            "artist": "Земфира",
            "title": "Искала",
        }
        with patch("core.system.actions.spotify_manager", fake_sp), \
                patch("core.system.actions.ym_manager", fake_ym), \
                patch.object(tg_mod, "load_config", return_value={"music_service": "yandex", "use_spotify": False}):
            ym_payload = tg_mod.build_now_playing_ws_payload()
            self.assertEqual(
                ym_payload,
                {
                    "action": "sync_now_playing",
                    "is_playing": True,
                    "artist": "Земфира",
                    "track": "Искала",
                    "service": "Яндекс Музыка",
                },
            )

        fake_ym.get_currently_playing.return_value = {"is_playing": False, "artist": "Земфира", "title": "Искала"}
        with patch("core.system.actions.spotify_manager", fake_sp), \
                patch("core.system.actions.ym_manager", fake_ym), \
                patch.object(tg_mod, "load_config", return_value={"music_service": "yandex", "use_spotify": False}):
            paused_payload = tg_mod.build_now_playing_ws_payload()
            self.assertEqual(paused_payload["action"], "sync_now_playing")
            self.assertFalse(paused_payload["is_playing"])
            self.assertEqual(paused_payload["artist"], "")
            self.assertEqual(paused_payload["track"], "")

        sent_ws = []

        class _FakeWS:
            closed = False

            async def send(self, raw_msg: str):
                sent_ws.append(json.loads(raw_msg))

        bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
        bot.ws = _FakeWS()
        bot._last_now_playing_key = None

        states = iter([
            {"is_playing": True, "artist": "Daft Punk", "track": "Veridis Quo", "service": "Spotify"},
            {"is_playing": True, "artist": "Daft Punk", "track": "Veridis Quo", "service": "Spotify"},
            {"is_playing": True, "artist": "Daft Punk", "track": "Voyager", "service": "Spotify"},
            {"is_playing": False, "artist": "", "track": "", "service": "Spotify"},
        ])
        with patch.object(tg_mod, "get_pc_now_playing_state", side_effect=lambda: next(states)):
            self.assertTrue(asyncio.run(bot._sync_now_playing_if_changed(force=False)))
            self.assertFalse(asyncio.run(bot._sync_now_playing_if_changed(force=False)))
            self.assertTrue(asyncio.run(bot._sync_now_playing_if_changed(force=False)))
            self.assertTrue(asyncio.run(bot._sync_now_playing_if_changed(force=False)))

        self.assertEqual(len(sent_ws), 3)
        self.assertEqual(sent_ws[0]["track"], "Veridis Quo")
        self.assertEqual(sent_ws[1]["track"], "Voyager")
        self.assertFalse(sent_ws[2]["is_playing"])

        captured_contexts = []
        llm = LLMProvider()

        class _FakeParser:
            def __init__(self, llm_obj):
                self.llm = llm_obj

            def process_command(self, text, *args, **kwargs):
                ctx = self.llm._get_dynamic_context_prompt(text, source="telegram", slot="kasumi")
                captured_contexts.append((text, ctx))
                return {"chat": "Классный трек!", "voice": "Классный трек!"}

        queued_answers = []
        fake_parser = _FakeParser(llm)
        with patch.object(tg_mod, "get_command_parser", return_value=fake_parser), \
                patch.object(tg_mod, "push_context_snapshot_to_server"), \
                patch.object(tg_mod, "_enqueue_message", side_effect=queued_answers.append), \
                patch.object(
                    tg_mod,
                    "get_pc_now_playing_state",
                    return_value={"is_playing": True, "artist": "Кино", "track": "Группа крови", "service": "Spotify"},
                ), \
                patch("services.hub_memory_sync.fetch_memory_cards_block", return_value=""):
            asyncio.run(bot._handle_server_message({
                "action": "chat",
                "req_id": "req-chat-music",
                "payload": {"text": "как тебе настроение?"},
            }))

        self.assertEqual(len(captured_contexts), 1)
        self.assertEqual(captured_contexts[0][0], "как тебе настроение?")
        self.assertIn("Сейчас на ПК играет музыка (Spotify): Кино — Группа крови.", captured_contexts[0][1])
        self.assertEqual(queued_answers[0]["req_id"], "req-chat-music")
        self.assertEqual(queued_answers[0]["payload"], {"text": "Классный трек!"})


if __name__ == "__main__":
    unittest.main()
