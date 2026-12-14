import io
import json
import os
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage8IdeBridge(unittest.TestCase):
    def test_01_no_hash_comments_in_ide_bridge_module(self):
        src = (ROOT_DIR / "services" / "ide_bridge_server.py").read_text(encoding="utf-8")
        import tokenize

        tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
        comment_tokens = [tok for tok in tokens if tok.type == tokenize.COMMENT]
        self.assertEqual(comment_tokens, [], f"Found comments in ide_bridge_server.py: {comment_tokens}")

    def test_02_git_author_and_auto_routing(self):
        from core.utils import config as cfg_mod
        from services.ide_bridge_server import resolve_target_routerai_model

        self.assertEqual(cfg_mod.AKIRA_GIT_AUTHOR_NAME, "Akira")
        self.assertEqual(cfg_mod.AKIRA_GIT_AUTHOR_EMAIL, "362359100+akira-mira@users.noreply.github.com")
        self.assertEqual(cfg_mod.AKIRA_GIT_AUTHOR_STRING, "Akira <362359100+akira-mira@users.noreply.github.com>")

        self.assertEqual(resolve_target_routerai_model("akira-kasumi", {"messages": []}), "deepseek/deepseek-v4.1-flash")
        self.assertEqual(resolve_target_routerai_model("akira-ginga", {"messages": []}), "deepseek/deepseek-v4-pro-0813")
        self.assertEqual(resolve_target_routerai_model("akira-uchuu", {"messages": []}), "google/gemini-4-neon")

        self.assertEqual(
            resolve_target_routerai_model("akira-auto", {"messages": [{"role": "user", "content": "hi"}]}),
            "deepseek/deepseek-v4.1-flash",
        )
        self.assertEqual(
            resolve_target_routerai_model(
                "akira-auto",
                {"messages": [{"role": "user", "content": "fix bug"}], "tools": [{"type": "function"}]},
            ),
            "deepseek/deepseek-v4-pro-0813",
        )
        self.assertEqual(
            resolve_target_routerai_model(
                "akira-auto",
                {"messages": [{"role": "user", "content": "analyze deadlock architecture in async pipeline"}]},
            ),
            "google/gemini-4-neon",
        )

    def test_03_models_port_fallback_and_non_stream_tools_forwarding(self):
        from services.ide_bridge_server import IdeBridgeServer

        class _FakeLore:
            def search_lore(self, query: str) -> str:
                return "Раздел 15 — Код без комментариев и обязательный --author Akira."

        captured = {}

        class _MockResp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self.headers = {"content-type": "application/json"}
                self.content = json.dumps(payload).encode("utf-8")

        async def _fake_post(url, headers=None, json=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return _MockResp(
                200,
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "model": json["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {"name": "read_file", "arguments": '{"path":"main.py"}'},
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                },
            )

        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = blocker.getsockname()[1]

        srv = IdeBridgeServer(preferred_port=busy_port, lore_rag=_FakeLore())
        try:
            self.assertTrue(srv.start(timeout=5.0))
            self.assertTrue(srv.is_running)
            self.assertNotEqual(srv.port, busy_port)
            self.assertGreater(srv.port, busy_port)

            models_resp = httpx.get(f"{srv.base_url}/models", timeout=5.0)
            self.assertEqual(models_resp.status_code, 200)
            model_ids = [m["id"] for m in models_resp.json()["data"]]
            self.assertEqual(model_ids, ["akira-auto", "akira-kasumi", "akira-ginga", "akira-uchuu"])
            self.assertFalse(any("hikari" in m or "gigachat" in m for m in model_ids))

            fake_cfg = {"api_keys": {"routerai": "sk-real-routerai-secret"}}
            with patch("services.ide_bridge_server.load_config", return_value=fake_cfg), \
                    patch.object(srv._http_client, "post", side_effect=_fake_post):
                chat_resp = httpx.post(
                    f"{srv.base_url}/chat/completions",
                    headers={"Authorization": "Bearer any-dummy-ide-key"},
                    json={
                        "model": "akira-ginga",
                        "stream": False,
                        "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {}}}],
                        "tool_choice": "auto",
                        "messages": [
                            {"role": "system", "content": "IDE ROOT SYSTEM PROMPT"},
                            {"role": "user", "content": "Поправь файл и закоммить изменения"},
                        ],
                    },
                    timeout=5.0,
                )

            self.assertEqual(chat_resp.status_code, 200)
            self.assertEqual(captured["headers"]["Authorization"], "Bearer sk-real-routerai-secret")
            sent = captured["json"]
            self.assertEqual(sent["model"], "deepseek/deepseek-v4-pro-0813")
            self.assertEqual(sent["tool_choice"], "auto")
            self.assertEqual(sent["tools"][0]["function"]["name"], "read_file")
            self.assertEqual(len(sent["messages"]), 3)
            self.assertEqual(sent["messages"][0]["role"], "system")
            self.assertIn("Akira <362359100+akira-mira@users.noreply.github.com>", sent["messages"][0]["content"])
            self.assertIn("Гиперфокус", sent["messages"][0]["content"])
            self.assertNotIn("Раздел 15", sent["messages"][0]["content"])
            self.assertEqual(sent["messages"][1]["content"], "IDE ROOT SYSTEM PROMPT")

            body = chat_resp.json()
            self.assertEqual(body["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "read_file")
        finally:
            srv.stop()
            blocker.close()

    def test_04_streaming_sse_tool_calls_forwarding(self):
        from services.ide_bridge_server import IdeBridgeServer

        class _FakeStreamCtx:
            def __init__(self):
                self.status_code = 200
                self.headers = {"content-type": "text/event-stream"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def aiter_lines(self):
                chunk1 = json.dumps(
                    {
                        "id": "chatcmpl-stream-1",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "role": "assistant",
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_s1",
                                            "type": "function",
                                            "function": {"name": "run_cmd", "arguments": '{"cmd":'},
                                        }
                                    ],
                                },
                            }
                        ],
                    }
                )
                chunk2 = json.dumps(
                    {
                        "id": "chatcmpl-stream-1",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"git status"}'}}]},
                                "finish_reason": "tool_calls",
                            }
                        ],
                    }
                )
                for item in (f"data: {chunk1}", "", f"data: {chunk2}", "", "data: [DONE]", ""):
                    yield item

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()

        srv = IdeBridgeServer(preferred_port=port, lore_rag=None)
        try:
            self.assertTrue(srv.start(timeout=5.0))
            with patch("services.ide_bridge_server.load_config", return_value={"api_keys": {"routerai": "sk-test"}}), \
                    patch.object(srv._http_client, "stream", return_value=_FakeStreamCtx()):
                with httpx.stream(
                    "POST",
                    f"{srv.base_url}/chat/completions",
                    headers={"Authorization": "Bearer dummy"},
                    json={
                        "model": "akira-auto",
                        "stream": True,
                        "tools": [{"type": "function", "function": {"name": "run_cmd", "parameters": {}}}],
                        "messages": [{"role": "user", "content": "Run git status"}],
                    },
                    timeout=5.0,
                ) as resp:
                    self.assertEqual(resp.status_code, 200)
                    self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
                    raw_text = resp.read().decode("utf-8")

            self.assertIn('"tool_calls"', raw_text)
            self.assertIn("run_cmd", raw_text)
            self.assertIn("data: [DONE]", raw_text)
        finally:
            srv.stop()

    def test_05_settings_panel_ide_bridge_ui_and_copy(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QMainWindow
        from PyQt6.QtGui import QGuiApplication
        from gui.windows.settings_window import API_GUIDES, SettingsFrame

        app = QApplication.instance() or QApplication(sys.argv)
        host_win = QMainWindow()

        class _StubBridge:
            is_running = True
            base_url = "http://127.0.0.1:11435/v1"

        host_win.ide_bridge_server = _StubBridge()
        panel = SettingsFrame(host_win)
        panel.update_ide_bridge_status_ui()
        self.assertIn("АКТИВЕН", panel.lbl_ide_bridge_status.text())
        self.assertIn("127.0.0.1:11435/v1", panel.lbl_ide_bridge_status.text())
        panel._copy_ide_bridge_url()
        self.assertEqual(QGuiApplication.clipboard().text(), "http://127.0.0.1:11435/v1")
        self.assertIn("ide_bridge", API_GUIDES)
        self.assertIn("@akira-mira", API_GUIDES["ide_bridge"]["text"])
        panel.deleteLater()
        host_win.deleteLater()
        app.processEvents()

    def test_06_no_sticky_uchuu_on_long_tool_chain_and_lore_prefix_cache(self):
        from services.ide_bridge_server import (
            AKIRA_IDE_SYSTEM_CORE,
            build_augmented_messages,
            resolve_target_routerai_model,
        )

        long_tool_chain = [
            {"role": "user", "content": "analyze deadlock architecture and fix bug"},
        ]
        for idx in range(16):
            long_tool_chain.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": f"call_{idx}", "type": "function", "function": {"name": "run", "arguments": "{}"}}
                    ],
                }
            )
            long_tool_chain.append(
                {
                    "role": "tool",
                    "tool_call_id": f"call_{idx}",
                    "content": ("X" * 1600) + f" step {idx}",
                }
            )

        selected = resolve_target_routerai_model(
            "akira-auto",
            {"messages": long_tool_chain, "tools": [{"type": "function"}]},
        )
        self.assertEqual(selected, "deepseek/deepseek-v4-pro-0813")
        self.assertNotEqual(selected, "google/gemini-4-neon")

        class _SpyLore:
            def __init__(self):
                self.calls = []

            def get_relevant_lore(self, query: str) -> str:
                self.calls.append(query)
                return "Манифест: код без комментариев"

        spy_lore = _SpyLore()
        aug_tool = build_augmented_messages(long_tool_chain, lore_rag=spy_lore)
        self.assertEqual(len(spy_lore.calls), 0)
        self.assertEqual(aug_tool[0]["content"], AKIRA_IDE_SYSTEM_CORE)

        aug_user = build_augmented_messages(
            [
                {"role": "system", "content": "IDE ROOT"},
                {"role": "user", "content": "проверь правило кода"},
            ],
            lore_rag=spy_lore,
        )
        self.assertEqual(len(spy_lore.calls), 0)
        self.assertEqual(aug_user[0]["content"], AKIRA_IDE_SYSTEM_CORE)
        self.assertEqual(aug_user[1]["role"], "system")
        self.assertEqual(aug_user[1]["content"], "IDE ROOT")
        self.assertEqual(aug_user[-1]["role"], "user")


if __name__ == "__main__":
    unittest.main()
