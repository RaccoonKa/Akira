import ast
import asyncio
import io
import json
import os
import sys
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import websockets

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class TestActivationHwFingerprintAndRevocation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_01_hw_fingerprint_stable_format_and_propagated_everywhere(self):
        from core.utils import config as cfg_mod
        from services import hub_memory_sync as mem_mod
        from services.telegram import telegram_bot as tg_mod

        fp1 = cfg_mod.get_hw_fingerprint()
        fp2 = cfg_mod.get_hw_fingerprint()
        self.assertEqual(fp1, fp2)
        self.assertRegex(fp1, r"^[0-9a-f]{64}$")

        with patch.object(cfg_mod, "get_hub_base_url", return_value="https://hub.example.test"):
            ws_url = tg_mod.resolve_telegram_ws_url("dev-hw-1", include_hw_fingerprint=True)
            self.assertEqual(ws_url, f"wss://hub.example.test/ws/dev-hw-1?hw_fingerprint={fp1}")

        captured_headers = []
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {"cards_block": "memory-ok"}

        class _FakeClient:
            def __init__(self, timeout=None):
                self.timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def post(self, url, json=None, headers=None):
                captured_headers.append(("POST", url, dict(headers or {}), json))
                return fake_resp

            def get(self, url, params=None, headers=None):
                captured_headers.append(("GET", url, dict(headers or {}), params))
                return fake_resp

        cfg = {"hub_url": "https://hub.example.test", "device_uuid": "dev-hw-1", "activation_token": "tok-1"}
        mem_mod.clear_memory_cards_cache()
        with patch.object(mem_mod, "get_hub_base_url", return_value="https://hub.example.test"), \
                patch.object(mem_mod.httpx, "Client", _FakeClient):
            ok = mem_mod.ingest_desktop_turn_blocking("привет", "привет!", cfg=cfg)
            self.assertTrue(ok)
            cards = mem_mod.fetch_memory_cards_block("привет", cache_ttl_sec=0, cfg=cfg)
            self.assertEqual(cards, "memory-ok")

        self.assertEqual(len(captured_headers), 2)
        self.assertEqual(captured_headers[0][0], "POST")
        self.assertEqual(captured_headers[0][2].get("X-Hw-Fingerprint"), fp1)
        self.assertEqual(captured_headers[1][0], "GET")
        self.assertEqual(captured_headers[1][2].get("X-Hw-Fingerprint"), fp1)

        from gui.dialogs.onboarding_wizard import OnboardingWizard
        wiz = OnboardingWizard({"hub_url": "https://hub.example.test", "device_uuid": "dev-hw-1"})
        act_calls = []

        class _FakeActClient:
            def __init__(self, timeout=None):
                self.timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def post(self, url, json=None):
                act_calls.append((url, dict(json or {})))
                resp = MagicMock()
                resp.status_code = 403
                resp.content = b'{"code":"key_hw_mismatch","detail":"Key bound to another machine"}'
                resp.json.return_value = {"code": "key_hw_mismatch", "detail": "Key bound to another machine"}
                return resp

        try:
            wiz.activation_key_input.setText("AKIRA-TEST-KEY1-0001")
            with patch("gui.dialogs.onboarding_wizard.get_hub_base_url", return_value="https://hub.example.test"), \
                    patch("gui.dialogs.onboarding_wizard.httpx.Client", _FakeActClient):
                wiz._start_activation()
                for _ in range(30):
                    self.app.processEvents()
                    if act_calls and not wiz._activation_in_progress:
                        break
                    import time
                    time.sleep(0.02)
            self.assertEqual(len(act_calls), 1)
            self.assertEqual(act_calls[0][1].get("hw_fingerprint"), fp1)
            self.assertEqual(wiz.activation_status_lbl.text(), "Key bound to another machine")
        finally:
            wiz.close()
            wiz.deleteLater()
            self.app.processEvents()

    def test_02_ws_access_revoked_action_and_close_4003_stop_reconnect_and_clear_token(self):
        from core.utils import config as cfg_mod
        from services.telegram import telegram_bot as tg_mod

        stored_cfg = {"activation_token": "live-token-123", "device_uuid": "dev-rev-1"}

        def _fake_load():
            return dict(stored_cfg)

        def _fake_save(d):
            stored_cfg.clear()
            stored_cfg.update(d)

        connect_attempts = []
        revoked_signals = []

        class _RevokeMsgWs:
            def __init__(self):
                self.closed = False
                self.close_code = None
                self.close_reason = ""
                self._sent = False

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                self.closed = True
                return False

            async def recv(self):
                if not self._sent:
                    self._sent = True
                    return json.dumps({"action": "access_revoked", "reason": "Отозвано админом"})
                raise websockets.ConnectionClosed(None, None)

            async def send(self, msg):
                return None

            async def close(self):
                self.closed = True

        def _fake_connect_msg(url, **kwargs):
            connect_attempts.append(url)
            return _RevokeMsgWs()

        bot = tg_mod.TelegramBotThread()
        bot.access_revoked.connect(lambda reason: revoked_signals.append(reason))
        with patch.object(cfg_mod, "load_config", side_effect=_fake_load), \
                patch.object(cfg_mod, "save_config", side_effect=_fake_save), \
                patch.object(tg_mod, "load_config", side_effect=_fake_load), \
                patch.object(tg_mod, "get_device_uuid", return_value="dev-rev-1"), \
                patch.object(tg_mod, "resolve_telegram_ws_url", return_value="wss://hub.example.test/ws/dev-rev-1?hw_fingerprint=abc"), \
                patch.object(tg_mod.websockets, "connect", side_effect=_fake_connect_msg):
            asyncio.run(bot._client_loop())

        self.assertEqual(len(connect_attempts), 1)
        self.assertEqual(stored_cfg.get("activation_token"), "")
        self.assertTrue(bot._revoked)
        self.assertFalse(bot._running)
        self.assertEqual(len(revoked_signals), 1)

        stored_cfg["activation_token"] = "live-token-456"
        connect_attempts_4003 = []
        revoked_signals_4003 = []

        class _Close4003Error(websockets.ConnectionClosed):
            def __init__(self):
                Exception.__init__(self, "closed 4003")
                self.code = 4003
                self.reason = "Key bound to another device"

        class _Close4003Ws:
            def __init__(self):
                self.closed = False
                self.close_code = 4003
                self.close_reason = "Key bound to another device"

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                self.closed = True
                return False

            async def recv(self):
                raise _Close4003Error()

            async def send(self, msg):
                return None

            async def close(self):
                self.closed = True

        def _fake_connect_4003(url, **kwargs):
            connect_attempts_4003.append(url)
            return _Close4003Ws()

        bot2 = tg_mod.TelegramBotThread()
        bot2.access_revoked.connect(lambda reason: revoked_signals_4003.append(reason))
        with patch.object(cfg_mod, "load_config", side_effect=_fake_load), \
                patch.object(cfg_mod, "save_config", side_effect=_fake_save), \
                patch.object(tg_mod, "load_config", side_effect=_fake_load), \
                patch.object(tg_mod, "get_device_uuid", return_value="dev-rev-1"), \
                patch.object(tg_mod, "resolve_telegram_ws_url", return_value="wss://hub.example.test/ws/dev-rev-1?hw_fingerprint=abc"), \
                patch.object(tg_mod.websockets, "connect", side_effect=_fake_connect_4003):
            asyncio.run(bot2._client_loop())

        self.assertEqual(len(connect_attempts_4003), 1)
        self.assertEqual(stored_cfg.get("activation_token"), "")
        self.assertTrue(bot2._revoked)
        self.assertFalse(bot2._running)
        self.assertEqual(len(revoked_signals_4003), 1)

    def test_03_memory_api_403_revocation_clears_token_and_invokes_callback(self):
        from core.utils import config as cfg_mod
        from services import hub_memory_sync as mem_mod

        for err_code in ("access_revoked", "key_hw_mismatch", "key_used_other_device"):
            stored_cfg = {"activation_token": "tok-mem-999", "device_uuid": "dev-mem-1"}
            cb_events = []

            def _cb(reason, code):
                cb_events.append((reason, code))

            class _Fake403Client:
                def __init__(self, timeout=None):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, params=None, headers=None):
                    resp = MagicMock()
                    resp.status_code = 403
                    resp.json.return_value = {"code": err_code, "detail": f"Revoked: {err_code}"}
                    return resp

            cfg_mod.register_access_revoked_callback(_cb)
            mem_mod.clear_memory_cards_cache()
            try:
                with patch.object(cfg_mod, "load_config", side_effect=lambda: dict(stored_cfg)), \
                        patch.object(cfg_mod, "save_config", side_effect=lambda d: stored_cfg.update(d)), \
                        patch.object(mem_mod, "get_hub_base_url", return_value="https://hub.example.test"), \
                        patch.object(mem_mod.httpx, "Client", _Fake403Client):
                    out = mem_mod.fetch_memory_cards_block("тест", cache_ttl_sec=0, cfg=stored_cfg)
                    self.assertEqual(out, "")
            finally:
                cfg_mod.unregister_access_revoked_callback(_cb)

            self.assertEqual(stored_cfg.get("activation_token"), "", err_code)
            self.assertEqual(len(cb_events), 1, err_code)
            self.assertEqual(cb_events[0][1], err_code)

    def test_04_zero_comments_b006_and_double_slashes_in_new_files(self):
        checked = (
            Path("services/hub_memory_sync.py"),
            Path("tests/test_activation_hw_revocation.py"),
        )
        forbidden_marker = "TO" + "DO"
        for path in checked:
            src = path.read_text(encoding="utf-8")
            self.assertNotIn("https://" + "185", src)
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in list(node.args.defaults) + [
                        d for d in node.args.kw_defaults if d is not None
                    ]:
                        self.assertNotIsInstance(default, (ast.List, ast.Dict, ast.Set), f"{path}:{node.lineno}")
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                self.assertNotEqual(tok.type, tokenize.COMMENT, f"Comment in {path}:{tok.start[0]}")
                if tok.type == tokenize.STRING:
                    self.assertNotIn(forbidden_marker, tok.string, f"Marker in {path}:{tok.start[0]}")


if __name__ == "__main__":
    unittest.main()
