import os
import sys
import time
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class TestStage25ActivationAndHubMemory(unittest.TestCase):
    def test_01_zero_comments_in_new_modules(self):
        repo_root = Path(__file__).resolve().parents[1]
        targets = [
            repo_root / "services" / "hub_memory_sync.py",
            repo_root / "tests" / "test_stage25_activation_and_hub_memory.py",
        ]
        for path in targets:
            with tokenize.open(path) as fh:
                comments = [
                    (tok.start[0], tok.string)
                    for tok in tokenize.generate_tokens(fh.readline)
                    if tok.type == tokenize.COMMENT
                ]
            self.assertEqual(comments, [], f"Forbidden comments in {path}: {comments}")

    def test_02_onboarding_wizard_step01_activation_gate_escape_and_themes(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QKeyEvent
        from PyQt6.QtWidgets import QApplication
        from gui.dialogs.onboarding_wizard import OnboardingWizard

        app = QApplication.instance() or QApplication(sys.argv)
        wiz = OnboardingWizard({"theme": "dark", "activation_token": ""})
        try:
            self.assertEqual(wiz.stack.count(), 5)
            self.assertEqual(
                wiz.step_indicator.step_labels,
                ["01 АКТИВАЦИЯ", "02 ПРОФИЛЬ", "03 ИНТЕЛЛЕКТ", "04 СЕНСОРЫ", "05 ЗАПУСК"],
            )
            self.assertFalse(wiz.next_btn.isEnabled())

            wiz._go_next()
            self.assertEqual(wiz.stack.currentIndex(), 0)

            esc_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            wiz.keyPressEvent(esc_ev)
            self.assertFalse(esc_ev.isAccepted())

            wiz.apply_theme("light", initial=True)
            wiz.apply_theme("dark", initial=True)
        finally:
            wiz.reject()
            wiz.deleteLater()
            app.processEvents()

        wiz_ok = OnboardingWizard({
            "theme": "dark",
            "activation_token": "tok-existing-123",
            "activated_key": "AKIRA-1111-2222-3333",
        })
        try:
            self.assertTrue(wiz_ok._activation_verified)
            self.assertTrue(wiz_ok.next_btn.isEnabled())
            self.assertEqual(wiz_ok.activation_key_input.text(), "AKIRA-1111-2222-3333")
            self.assertIn("ПОДТВЕРЖДЁН", wiz_ok.activation_status_lbl.text())
        finally:
            wiz_ok.reject()
            wiz_ok.deleteLater()
            app.processEvents()

    def test_03_onboarding_activation_server_success_and_error(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from gui.dialogs.onboarding_wizard import OnboardingWizard

        app = QApplication.instance() or QApplication(sys.argv)
        saved_cfg = {}

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload
                self.content = b"{}"

            def json(self):
                return self._payload

        class _FakeClient:
            calls = []
            response = _FakeResp(200, {"status": "ok", "activation_token": "tok-new-999"})

            def __init__(self, timeout=8.0):
                self.timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def post(self, url, json=None):
                self.calls.append((url, json))
                return self.response

        wiz = OnboardingWizard({"theme": "dark", "activation_token": "", "device_uuid": "dev-42"})
        try:
            wiz.activation_key_input.setText("AKIRA-AAAA-BBBB-CCCC")
            with patch("gui.dialogs.onboarding_wizard.get_hub_base_url", return_value="https://hub.example.test"), \
                    patch("gui.dialogs.onboarding_wizard.httpx.Client", _FakeClient), \
                    patch("gui.dialogs.onboarding_wizard.load_config", return_value={"device_uuid": "dev-42"}), \
                    patch("gui.dialogs.onboarding_wizard.save_config", side_effect=lambda c: saved_cfg.update(c)):
                wiz._start_activation()
                deadline = time.time() + 3.0
                while wiz._activation_in_progress and time.time() < deadline:
                    app.processEvents()
                    time.sleep(0.02)
                app.processEvents()

            self.assertTrue(wiz._activation_verified)
            self.assertTrue(wiz.next_btn.isEnabled())
            self.assertEqual(saved_cfg.get("activation_token"), "tok-new-999")
            self.assertEqual(saved_cfg.get("activated_key"), "AKIRA-AAAA-BBBB-CCCC")
            self.assertEqual(saved_cfg.get("device_uuid"), "dev-42")
            self.assertEqual(_FakeClient.calls[0][0], "https://hub.example.test/api/activate")
            self.assertEqual(_FakeClient.calls[0][1]["key"], "AKIRA-AAAA-BBBB-CCCC")
            self.assertEqual(_FakeClient.calls[0][1]["device_uuid"], "dev-42")
        finally:
            wiz.reject()
            wiz.deleteLater()
            app.processEvents()

        _FakeClient.calls = []
        _FakeClient.response = _FakeResp(403, {"detail": "Ключ уже использован"})
        wiz_err = OnboardingWizard({"theme": "dark", "activation_token": "", "device_uuid": "dev-43"})
        try:
            wiz_err.activation_key_input.setText("AKIRA-USED-0000-0000")
            with patch("gui.dialogs.onboarding_wizard.get_hub_base_url", return_value="https://hub.example.test"), \
                    patch("gui.dialogs.onboarding_wizard.httpx.Client", _FakeClient):
                wiz_err._start_activation()
                deadline = time.time() + 3.0
                while wiz_err._activation_in_progress and time.time() < deadline:
                    app.processEvents()
                    time.sleep(0.02)
                app.processEvents()

            self.assertFalse(wiz_err._activation_verified)
            self.assertFalse(wiz_err.next_btn.isEnabled())
            self.assertIn("Ключ уже использован", wiz_err.activation_status_lbl.text())
        finally:
            wiz_err.reject()
            wiz_err.deleteLater()
            app.processEvents()

    def test_04_hub_memory_ingest_context_cache_and_activation_header(self):
        from core.utils.config import get_hub_request_headers
        from services import hub_memory_sync as hms

        headers = get_hub_request_headers(
            cfg={"activation_token": "tok-abc-123"},
            include_client_token=False,
        )
        self.assertEqual(headers.get("X-Activation-Token"), "tok-abc-123")

        post_calls = []
        get_calls = []

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        class _FakeClient:
            def __init__(self, timeout=4.0):
                self.timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def post(self, url, json=None, headers=None):
                post_calls.append((url, json, headers))
                return _FakeResp(200, {"status": "ok"})

            def get(self, url, params=None, headers=None):
                get_calls.append((url, params, headers))
                return _FakeResp(200, {"cards_block": "[КАРТОЧКИ ПАМЯТИ]\n- Проект Akira"})

        hms.clear_memory_cards_cache()
        fake_cfg = {"activation_token": "tok-abc-123", "device_uuid": "dev-777", "hub_url": "https://hub.example.test"}
        with patch.object(hms.httpx, "Client", _FakeClient), \
                patch("core.utils.config._read_private_json_file", return_value={}):
            ok = hms.ingest_desktop_turn_blocking("Привет", "Привет, Свят!", created_at=1700000000.0, cfg=fake_cfg)
            self.assertTrue(ok)
            self.assertEqual(len(post_calls), 1)
            url, body, req_headers = post_calls[0]
            self.assertEqual(url, "https://hub.example.test/api/memory/ingest")
            self.assertEqual(req_headers.get("X-Activation-Token"), "tok-abc-123")
            self.assertEqual(len(body["messages"]), 2)
            self.assertEqual(body["messages"][0]["role"], "user")
            self.assertEqual(body["messages"][1]["role"], "assistant")
            self.assertEqual(body["messages"][0]["device_uuid"], "dev-777")

            cards1 = hms.fetch_memory_cards_block("что по проекту", limit=5, cfg=fake_cfg)
            cards2 = hms.fetch_memory_cards_block("что по проекту", limit=5, cfg=fake_cfg)
            self.assertIn("Проект Akira", cards1)
            self.assertEqual(cards1, cards2)
            self.assertEqual(len(get_calls), 1)
            g_url, g_params, g_headers = get_calls[0]
            self.assertEqual(g_url, "https://hub.example.test/api/memory/context")
            self.assertEqual(g_params["device_uuid"], "dev-777")
            self.assertEqual(g_params["limit"], 5)
            self.assertEqual(g_headers.get("X-Activation-Token"), "tok-abc-123")

    def test_05_llm_prompt_has_russian_weekday_and_memory_cards(self):
        from core.nlp.generative.llm_provider import LLMProvider

        llm = LLMProvider()
        with patch("services.hub_memory_sync.fetch_memory_cards_block", return_value="[ВЕЧНЫЕ ЯКОРЯ]\n- Любит синтвейв"):
            dyn = llm._get_dynamic_context_prompt("как дела", source="compact")

        ru_weekdays = (
            "понедельник",
            "вторник",
            "среда",
            "четверг",
            "пятница",
            "суббота",
            "воскресенье",
        )
        self.assertTrue(any(day in dyn.lower() for day in ru_weekdays), f"Missing Russian weekday in: {dyn}")
        self.assertIn("Текущие дата и время:", dyn)
        self.assertIn("Любит синтвейв", dyn)

    def test_06_main_exits_when_wizard_closed_without_activation_token(self):
        import main as m

        fake_app = MagicMock()
        fake_tray = MagicMock()
        fake_wizard = MagicMock()
        fake_wizard.winId.return_value = 1

        with patch.object(m, "QApplication", return_value=fake_app), \
                patch.object(m, "_sanitize_linux_qt_env"), \
                patch.object(m, "_check_linux_qt_x11_prereqs"), \
                patch.object(m, "TrayIpcController") as tray_cls, \
                patch.object(m, "get_app_icon_path", return_value=""), \
                patch.object(m, "_build_multi_size_icon", return_value=MagicMock()), \
                patch.object(m, "apply_native_linux_icon"), \
                patch.object(m, "apply_native_windows_icon"), \
                patch.object(m, "load_config", return_value={"first_run": False, "is_configured": True, "activation_token": ""}), \
                patch.object(m, "OnboardingWizard", return_value=fake_wizard), \
                patch.object(m, "MainWindow") as main_win_cls:
            tray_cls.wake_existing_instance.return_value = False
            tray_cls.return_value = fake_tray
            with self.assertRaises(SystemExit) as se:
                m.main()
            self.assertEqual(se.exception.code, 0)
            fake_wizard.exec.assert_called_once()
            main_win_cls.assert_not_called()

    def test_07_hub_config_priority_and_legacy_ip_migration(self):
        import json
        import tempfile
        from core.utils import config as cfg_mod

        with tempfile.TemporaryDirectory(prefix="akira_hub_mig_") as tmp:
            tmp_path = Path(tmp)
            cfg_dir = tmp_path / "configs"
            cfg_dir.mkdir(parents=True)
            cfg_file = cfg_dir / "config.json"
            legacy_val = cfg_mod.LEGACY_HUB_URLS[0]
            cfg_file.write_text(json.dumps({"hub_url": legacy_val}), encoding="utf-8")

            private_dir = tmp_path / "private"
            private_dir.mkdir(parents=True)
            (private_dir / "hub_config.json").write_text(
                json.dumps({"hub_url": "https://akira-hub.duckdns.org/"}),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {}, clear=False), \
                    patch.object(cfg_mod, "USER_DATA_DIR", str(tmp_path)), \
                    patch.object(cfg_mod, "ROOT_DIR", str(tmp_path)), \
                    patch.object(cfg_mod, "CONFIG_DIR", str(cfg_dir)), \
                    patch.object(cfg_mod, "CONFIG_FILE", str(cfg_file)):
                os.environ.pop("AKIRA_HUB_URL", None)

                loaded = cfg_mod.load_config()
                self.assertEqual(loaded.get("hub_url"), "")
                raw_on_disk = json.loads(cfg_file.read_text(encoding="utf-8"))
                self.assertEqual(raw_on_disk.get("hub_url"), "")

                self.assertEqual(
                    cfg_mod.get_hub_base_url({"hub_url": "https://old.example.test"}),
                    "https://akira-hub.duckdns.org",
                )
                self.assertEqual(
                    cfg_mod.get_hub_base_url(None),
                    "https://akira-hub.duckdns.org",
                )

                with patch.object(cfg_mod, "_read_private_json_file", return_value={}):
                    self.assertEqual(cfg_mod.get_hub_base_url({"hub_url": legacy_val}), "")


if __name__ == "__main__":
    unittest.main()
