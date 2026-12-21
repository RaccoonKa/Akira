import os
import tempfile
import time
import tokenize
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from PyQt6.QtWidgets import QApplication

from core.nlp.generative.llm_provider import LLMProvider
from core.utils.config import DEFAULT_CONFIG
from gui.windows.settings_window import SettingsFrame
from gui.windows.studio_frame import StudioHistoryDrawer
from services.ide_bridge_server import (
    AKIRA_IDE_SYSTEM_CORE,
    IdeBridgeServer,
    detect_tool_call_loop,
    trim_ide_messages,
)
from services.usage_tracker import UsageTracker


class TestFinOpsAndContextEngineering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "usage_test.db")
        UsageTracker.clear_instances()
        self.tracker = UsageTracker(db_path=self.db_path)

    def tearDown(self):
        UsageTracker.clear_instances()
        self.tmp_dir.cleanup()

    def test_01_zero_comments_in_new_modules(self):
        targets = [
            os.path.join(os.getcwd(), "services", "usage_tracker.py"),
            os.path.join(os.getcwd(), "services", "ide_bridge_server.py"),
            os.path.abspath(__file__),
        ]
        for path in targets:
            with tokenize.open(path) as f:
                comments = [
                    (tok.start[0], tok.string)
                    for tok in tokenize.generate_tokens(f.readline)
                    if tok.type == tokenize.COMMENT
                ]
            self.assertEqual(comments, [], f"Found comments in {path}: {comments}")

    def test_02_default_budget_config_and_sqlite_aggregation(self):
        self.assertEqual(float(DEFAULT_CONFIG["daily_budget_limit_rub"]), 50.0)
        self.assertEqual(float(DEFAULT_CONFIG["ide_session_limit_rub"]), 25.0)

        now_ts = time.time() - 5.0
        older_month_ts = now_ts - (5 * 86400)
        expired_ts = now_ts - (40 * 86400)
        self.tracker._session_started_at = older_month_ts - 1.0
        self.tracker._ide_session_started_at = now_ts - 1.0

        payload_ide = {
            "usage": {
                "prompt_tokens": 2000,
                "completion_tokens": 500,
                "prompt_tokens_details": {"cached_tokens": 1200},
                "cost": 1.25,
            }
        }
        self.tracker.record_from_response_payload(
            payload_ide,
            source="ide_bridge",
            slot="ginga",
            model_slug="deepseek/deepseek-v3.2",
            timestamp=now_ts,
        )

        usage_obj = SimpleNamespace(
            prompt_tokens=1000,
            completion_tokens=200,
            prompt_tokens_details=SimpleNamespace(cached_tokens=300),
            cost=0.75,
        )
        self.tracker.record_from_usage_object(
            usage_obj,
            source="studio",
            slot="kasumi",
            model_slug="deepseek/deepseek-chat",
            timestamp=now_ts,
        )

        self.tracker.record_usage(
            source="chat",
            slot="kasumi",
            model_slug="deepseek/deepseek-chat",
            prompt_tokens=500,
            cached_tokens=100,
            completion_tokens=100,
            cost_rub=2.50,
            timestamp=older_month_ts,
        )
        self.tracker.record_usage(
            source="ide_bridge",
            slot="ginga",
            model_slug="deepseek/deepseek-v3.2",
            prompt_tokens=5000,
            cached_tokens=0,
            completion_tokens=500,
            cost_rub=9.99,
            timestamp=expired_ts,
        )

        stats = self.tracker.get_stats(now_ts=now_ts)
        self.assertAlmostEqual(stats["today"]["cost_rub"], 2.00, places=4)
        self.assertEqual(stats["today"]["prompt_tokens"], 3000)
        self.assertEqual(stats["today"]["cached_tokens"], 1500)
        self.assertEqual(stats["today"]["completion_tokens"], 700)
        self.assertAlmostEqual(stats["today"]["cache_hit_pct"], 50.0, places=2)

        self.assertAlmostEqual(stats["month_30d"]["cost_rub"], 4.50, places=4)
        self.assertAlmostEqual(stats["by_source_30d"]["ide_bridge"]["cost_rub"], 1.25, places=4)
        self.assertAlmostEqual(stats["by_source_30d"]["akira"]["cost_rub"], 3.25, places=4)

        self.assertAlmostEqual(stats["session"]["cost_rub"], 4.50, places=4)
        self.assertAlmostEqual(stats["ide_session"]["cost_rub"], 1.25, places=4)

        self.tracker.reset_session_counters()
        stats_after = self.tracker.get_stats(now_ts=now_ts)
        self.assertEqual(stats_after["session"]["cost_rub"], 0.0)
        self.assertEqual(stats_after["ide_session"]["cost_rub"], 0.0)

    def test_03_circuit_breaker_daily_and_ide_session_and_llm_provider(self):
        now_ts = time.time()
        cfg = {"daily_budget_limit_rub": 5.0, "ide_session_limit_rub": 2.0}

        self.tracker.record_usage(
            source="chat",
            slot="kasumi",
            model_slug="deepseek/deepseek-chat",
            cost_rub=1.5,
            timestamp=now_ts,
        )
        ok_chat, _ = self.tracker.check_budget(source="chat", cfg=cfg, now_ts=now_ts)
        ok_ide, _ = self.tracker.check_budget(source="ide_bridge", cfg=cfg, now_ts=now_ts)
        self.assertTrue(ok_chat)
        self.assertTrue(ok_ide)

        self.tracker.record_usage(
            source="ide_bridge",
            slot="ginga",
            model_slug="deepseek/deepseek-v3.2",
            cost_rub=2.1,
            timestamp=now_ts,
        )
        ok_ide_after, msg_ide = self.tracker.check_budget(source="ide_bridge", cfg=cfg, now_ts=now_ts)
        ok_chat_after, _ = self.tracker.check_budget(source="chat", cfg=cfg, now_ts=now_ts)
        self.assertFalse(ok_ide_after)
        self.assertIn("IDE Bridge", msg_ide)
        self.assertTrue(ok_chat_after)

        self.tracker.record_usage(
            source="chat",
            slot="kasumi",
            model_slug="deepseek/deepseek-chat",
            cost_rub=2.0,
            timestamp=now_ts,
        )
        ok_daily, msg_daily = self.tracker.check_budget(source="chat", cfg=cfg, now_ts=now_ts)
        self.assertFalse(ok_daily)
        self.assertIn("дневной лимит", msg_daily.lower())

        alerts = []
        self.tracker.register_budget_alert_callback(lambda reason: alerts.append(reason))
        llm = LLMProvider.__new__(LLMProvider)
        llm.active_model = "kasumi"
        llm.history = []
        llm.max_history = 20
        llm.WARM_PROMPT_LEAK_REPLIES = ["нет"]
        llm._is_prompt_extraction_attempt = lambda _t: False
        llm._resolve_effective_model = lambda m: m

        called_upstream = {"n": 0}
        llm._ask_routerai_slot = lambda *_a, **_kw: called_upstream.__setitem__("n", called_upstream["n"] + 1)

        with patch("core.nlp.generative.llm_provider.get_usage_tracker", return_value=self.tracker):
            with patch("services.usage_tracker.load_config", return_value=cfg):
                reply = llm.ask("Привет, проверь бюджет", source="studio")

        self.assertEqual(called_upstream["n"], 0)
        self.assertIn("дневной лимит", reply.lower())
        self.assertTrue(len(alerts) >= 1)

        self.tracker.allow_budget_bypass_today()
        ok_bypass, _ = self.tracker.check_budget(source="chat", cfg=cfg, now_ts=now_ts)
        self.assertTrue(ok_bypass)

    def test_04_ide_bridge_context_trimming_keeps_system_and_last_six(self):
        long_old_tool = "TOOL_HEAD_" + ("X" * 2400) + "_TOOL_TAIL"
        long_old_user = "USER_HEAD_" + ("Y" * 2100) + "_USER_TAIL"
        long_recent_tool = "RECENT_HEAD_" + ("Z" * 2200) + "_RECENT_TAIL"

        msgs = [
            {"role": "system", "content": AKIRA_IDE_SYSTEM_CORE},
            {"role": "user", "content": long_old_user},
            {"role": "tool", "content": long_old_tool, "tool_call_id": "t1"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "step 4"},
            {"role": "assistant", "content": "step 5"},
            {"role": "tool", "content": long_recent_tool, "tool_call_id": "t2"},
            {"role": "assistant", "content": "step 7"},
            {"role": "user", "content": "step 8"},
            {"role": "assistant", "content": "step 9"},
        ]
        trimmed = trim_ide_messages(msgs, keep_recent=6, max_chars=1500)

        self.assertEqual(trimmed[0]["content"], AKIRA_IDE_SYSTEM_CORE)
        self.assertIn("сокращено", trimmed[1]["content"])
        self.assertIn("символов для экономии контекста", trimmed[1]["content"])
        self.assertLess(len(trimmed[1]["content"]), 1000)
        self.assertIn("сокращено", trimmed[2]["content"])
        self.assertEqual(trimmed[6]["content"], long_recent_tool)
        self.assertEqual(len(trimmed), len(msgs))
        self.assertEqual(msgs[1]["content"], long_old_user)

    def test_05_ide_bridge_loop_guard_and_budget_http_and_usage(self):
        loop_msgs = [
            {"role": "user", "content": "inspect project"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.py"}'}}
                ],
            },
            {"role": "tool", "tool_call_id": "1", "content": "err"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "2", "type": "function", "function": {"name": "read_file", "arguments": '{ "path":"a.py" }'}}
                ],
            },
            {"role": "tool", "tool_call_id": "2", "content": "err"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "3", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}}
                ],
            },
            {"role": "tool", "tool_call_id": "3", "content": "err"},
        ]
        looped, tool_name, _ = detect_tool_call_loop(loop_msgs)
        self.assertTrue(looped)
        self.assertEqual(tool_name, "read_file")

        upstream_calls = {"count": 0}

        def _handler(request: httpx.Request) -> httpx.Response:
            upstream_calls["count"] += 1
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-ok",
                    "object": "chat.completion",
                    "model": "deepseek/deepseek-v3.2",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Готово"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 1200,
                        "completion_tokens": 300,
                        "prompt_tokens_details": {"cached_tokens": 800},
                        "cost": 0.42,
                    },
                },
            )

        real_async_client = httpx.AsyncClient
        srv = IdeBridgeServer(preferred_port=11980, lore_rag=None)
        try:
            with patch(
                "services.ide_bridge_server.httpx.AsyncClient",
                side_effect=lambda *a, **kw: real_async_client(transport=httpx.MockTransport(_handler)),
            ):
                srv.start(timeout=2.0)
                with patch("services.ide_bridge_server.get_routerai_api_key", return_value="sk-test"):
                    with patch("services.ide_bridge_server.get_usage_tracker", return_value=self.tracker):
                        r_loop = httpx.post(
                            f"{srv.base_url}/chat/completions",
                            json={"model": "akira-auto", "messages": loop_msgs},
                            timeout=5.0,
                        )
                        self.assertEqual(r_loop.status_code, 200)
                        self.assertEqual(upstream_calls["count"], 0)
                        self.assertIn("Loop Guard", r_loop.json()["choices"][0]["message"]["content"])

                        with patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}):
                            r_ok = httpx.post(
                                f"{srv.base_url}/chat/completions",
                                json={"model": "akira-ginga", "messages": [{"role": "user", "content": "hi"}]},
                                timeout=5.0,
                            )
                        self.assertEqual(r_ok.status_code, 200)
                        self.assertEqual(upstream_calls["count"], 1)
                        stats = self.tracker.get_stats()
                        self.assertEqual(stats["today"]["cached_tokens"], 800)
                        self.assertAlmostEqual(stats["ide_session"]["cost_rub"], 0.42, places=4)

                        with patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 0.10}):
                            r_blocked = httpx.post(
                                f"{srv.base_url}/chat/completions",
                                json={"model": "akira-ginga", "messages": [{"role": "user", "content": "hi"}]},
                                timeout=5.0,
                            )
                        self.assertEqual(r_blocked.status_code, 429)
                        self.assertEqual(upstream_calls["count"], 1)
                        self.assertEqual(r_blocked.json()["error"]["type"], "budget_limit_exceeded")
        finally:
            srv.stop()

    def test_06_prompt_caching_prefix_and_studio_phrase_rotation_and_settings_finops(self):
        llm = LLMProvider.__new__(LLMProvider)
        llm.base_system_prompt = "STATIC_AKIRA_CORE_PROMPT"
        llm._init_system_prompt = lambda: None
        llm._should_search_studio_history = lambda _t: False
        llm.lore_rag = SimpleNamespace(get_relevant_lore=lambda _q: "lore bit")
        llm.memory = SimpleNamespace(get_memory_context=lambda: "\n\nfact line")

        hist_turn_1 = [{"role": "user", "content": "Привет"}]
        hist_turn_2 = [
            {"role": "user", "content": "Привет"},
            {"role": "assistant", "content": "Здравствуй"},
            {"role": "user", "content": "Как дела?"},
        ]
        m1 = llm._build_routerai_messages("Привет", hist_turn_1, source="studio")
        m2 = llm._build_routerai_messages("Как дела?", hist_turn_2, source="studio")

        self.assertEqual(m1[0]["role"], "system")
        self.assertEqual(m1[0]["content"], "STATIC_AKIRA_CORE_PROMPT")
        self.assertEqual(m1[0]["content"], m2[0]["content"])
        self.assertEqual(m2[-1], {"role": "user", "content": "Как дела?"})
        self.assertEqual(m2[-2]["role"], "system")
        self.assertIn("lore bit", m2[-2]["content"])

        drawer = StudioHistoryDrawer("Segoe UI")
        fake_sessions = [{"id": 1, "title": "Чат 1", "updated_at": "12:00"}]
        calls = {"n": 0}
        orig_rand = drawer.randomize_new_chat_text

        def _spy_rand():
            calls["n"] += 1
            return orig_rand()

        drawer.randomize_new_chat_text = _spy_rand
        drawer.refresh_sessions(fake_sessions, active_id=1)
        drawer.refresh_sessions(fake_sessions, active_id=1)
        self.assertGreaterEqual(calls["n"], 2)

        with patch("gui.windows.settings_window.load_config", return_value=dict(DEFAULT_CONFIG)):
            panel = SettingsFrame()
            self.assertEqual(panel.input_daily_budget.text(), "50")
            self.assertEqual(panel.input_ide_budget.text(), "25")
            self.assertIn("Сегодня:", panel.lbl_finops_today.text())
            self.assertIn("За 30 дней:", panel.lbl_finops_month.text())
            panel.deleteLater()

    def test_07_routerai_billing_cost_parsing_and_fallback_and_eval_live_trace(self):
        from core.logger import get_trace_id
        from services.usage_tracker import estimate_fallback_cost_rub, extract_usage_metrics
        from tests.eval_persona import EVAL_CASES, run_live_evals

        metrics_str = extract_usage_metrics(
            {
                "prompt_tokens": 1500,
                "completion_tokens": 400,
                "prompt_tokens_details": {"cached_tokens": 500},
                "completion_tokens_details": {"reasoning_tokens": 200},
                "cost": "0.1840",
            },
            model_slug="deepseek/deepseek-v4.1-flash",
        )
        self.assertEqual(metrics_str["cost_source"], "api")
        self.assertAlmostEqual(metrics_str["cost_rub"], 0.184, places=6)
        self.assertEqual(metrics_str["cached_tokens"], 500)
        self.assertEqual(metrics_str["reasoning_tokens"], 200)

        metrics_extra = extract_usage_metrics(
            SimpleNamespace(
                prompt_tokens=1000,
                completion_tokens=250,
                model_extra={"total_cost": "0,245 ₽"},
            ),
            model_slug="deepseek/deepseek-chat",
        )
        self.assertEqual(metrics_extra["cost_source"], "api")
        self.assertAlmostEqual(metrics_extra["cost_rub"], 0.245, places=6)

        metrics_nested = extract_usage_metrics(
            {
                "prompt_tokens": 1000,
                "completion_tokens": 300,
                "cost": None,
                "cost_details": {"upstream_inference_cost": 0.312},
            },
            model_slug="deepseek/deepseek-v4.1-flash",
        )
        self.assertEqual(metrics_nested["cost_source"], "api")
        self.assertAlmostEqual(metrics_nested["cost_rub"], 0.312, places=6)

        metrics_fallback = extract_usage_metrics(
            {
                "prompt_tokens": 10000,
                "cached_tokens": 2000,
                "completion_tokens": 1000,
                "completion_tokens_details": {"reasoning_tokens": 1500},
            },
            model_slug="deepseek/deepseek-v4.1-flash",
        )
        self.assertEqual(metrics_fallback["cost_source"], "fallback")
        expected_fb = estimate_fallback_cost_rub(
            "deepseek/deepseek-v4.1-flash", 10000, 2000, 1000, 1500
        )
        self.assertGreater(expected_fb, 0.0)
        self.assertAlmostEqual(metrics_fallback["cost_rub"], expected_fb, places=8)

        self.tracker.record_usage(
            source="memory",
            slot="kasumi",
            model_slug="deepseek/deepseek-v4.1-flash",
            prompt_tokens=1800,
            completion_tokens=120,
            cost_rub=0.055,
        )
        stats_now = self.tracker.get_stats()
        self.assertAlmostEqual(stats_now["by_source_30d"]["akira"]["cost_rub"], 0.055, places=6)

        fake_llm = SimpleNamespace(
            set_model=lambda _m: None,
            clear_history=lambda: None,
            memory=SimpleNamespace(extract_facts_async=lambda *a, **kw: None),
        )

        def _fake_ask(prompt_text, source="compact"):
            matched = next(c for c in EVAL_CASES if c.prompt == prompt_text)
            self.tracker.record_from_response_payload(
                {
                    "usage": {
                        "prompt_tokens": 800,
                        "completion_tokens": 120,
                        "cost": 0.07,
                    }
                },
                source=source,
                slot="kasumi",
                model_slug="deepseek/deepseek-v4.1-flash",
                trace_id=get_trace_id(),
            )
            return matched.sample_good_reply

        fake_llm.ask = _fake_ask
        with patch("tests.eval_persona.get_usage_tracker", return_value=self.tracker):
            eval_results, eval_summary = run_live_evals(llm_instance=fake_llm)

        expected_total = round(len(EVAL_CASES) * 0.07, 6)
        self.assertAlmostEqual(eval_summary["cost_rub"], expected_total, places=4)
        self.assertTrue(all(abs(r.cost_rub - 0.07) < 1e-6 for r in eval_results))

    def test_08_concurrent_llm_history_access_is_thread_safe(self):
        import threading

        llm = LLMProvider(max_history=8)
        llm.active_model = "kasumi"
        llm.lore_rag = SimpleNamespace(get_relevant_lore=lambda _q: "")
        llm.memory = SimpleNamespace(
            get_memory_context=lambda: "",
            extract_facts_async=lambda *a, **kw: None,
        )
        llm.routerai_client = object()
        llm._routerai_api_key = "sk-concurrent"
        llm.get_key_status = lambda: (False, True)
        llm._init_routerai = lambda: (True, "")

        def _fake_slot(_slot, messages, usage_source="chat"):
            self.assertIsInstance(messages, list)
            time.sleep(0.01)
            last_user = next(
                (m["content"] for m in reversed(messages) if m.get("role") == "user"),
                "",
            )
            return f"Ответ Акиры на: {last_user[:24]}", "deepseek/deepseek-v4.1-flash"

        llm._ask_routerai_slot = _fake_slot

        errors = []
        barrier = threading.Barrier(6)

        def _worker(idx: int):
            try:
                barrier.wait(timeout=3.0)
                if idx % 3 == 0:
                    llm.ask(f"Вопрос номер {idx}")
                elif idx % 3 == 1:
                    llm.ask_with_context(f"Файл {idx}", "содержимое", file_names=["f.txt"])
                else:
                    llm.merge_cloud_history(
                        [
                            {"id": idx * 10 + 1, "role": "user", "content": f"Облако {idx}", "created_at": idx * 10 + 1},
                            {"id": idx * 10 + 2, "role": "assistant", "content": f"Облако-ответ {idx}", "created_at": idx * 10 + 2},
                        ]
                    )
            except Exception as exc:
                errors.append(exc)

        with patch("core.nlp.generative.llm_provider.get_usage_tracker", return_value=self.tracker):
            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertLessEqual(len(llm.history), llm.max_history)
        self.assertGreater(len(llm.history), 0)
        self.assertEqual(len(llm.history) % 2, 0)
        for idx in range(0, len(llm.history), 2):
            self.assertEqual(llm.history[idx]["role"], "user")
            self.assertEqual(llm.history[idx + 1]["role"], "assistant")

    def test_09_ide_recent_giant_tool_trim_and_aborted_stream_usage(self):
        import json

        giant_recent_tool = "HEAD_LOG_" + ("A" * 12000) + "_TAIL_LOG"
        msgs = [
            {"role": "system", "content": AKIRA_IDE_SYSTEM_CORE},
            {"role": "user", "content": "check logs"},
            {"role": "tool", "tool_call_id": "t_giant", "content": giant_recent_tool},
            {"role": "assistant", "content": "done"},
        ]
        trimmed = trim_ide_messages(msgs, keep_recent=6)
        self.assertIn("HEAD_LOG_", trimmed[2]["content"])
        self.assertIn("_TAIL_LOG", trimmed[2]["content"])
        self.assertIn("truncated", trimmed[2]["content"])
        self.assertLess(len(trimmed[2]["content"]), 4500)

        class _AbortedStreamCtx:
            status_code = 200
            headers = {"content-type": "text/event-stream"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def aiter_lines(self):
                chunk = json.dumps(
                    {
                        "id": "cmpl-abort-1",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {"content": "part"}, "finish_reason": None}],
                        "usage": {
                            "prompt_tokens": 900,
                            "completion_tokens": 150,
                            "prompt_tokens_details": {"cached_tokens": 300},
                            "cost": 0.19,
                        },
                    }
                )
                yield f"data: {chunk}"
                yield ""
                raise ConnectionResetError("client closed socket mid-stream")

        srv = IdeBridgeServer(preferred_port=11985, lore_rag=None)
        try:
            srv.start(timeout=2.0)
            with patch("services.ide_bridge_server.get_routerai_api_key", return_value="sk-test"), \
                    patch("services.ide_bridge_server.get_usage_tracker", return_value=self.tracker), \
                    patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}), \
                    patch.object(srv._http_client, "stream", return_value=_AbortedStreamCtx()):
                try:
                    with httpx.stream(
                        "POST",
                        f"{srv.base_url}/chat/completions",
                        json={"model": "akira-ginga", "stream": True, "messages": [{"role": "user", "content": "stream test"}]},
                        timeout=5.0,
                    ) as resp:
                        _ = resp.read()
                except Exception:
                    pass

            stats = self.tracker.get_stats()
            self.assertEqual(stats["today"]["prompt_tokens"], 900)
            self.assertEqual(stats["today"]["completion_tokens"], 150)
            self.assertEqual(stats["today"]["cached_tokens"], 300)
            self.assertAlmostEqual(stats["ide_session"]["cost_rub"], 0.19, places=4)
        finally:
            srv.stop()

    def test_10_memory_extraction_and_translation_force_kasumi_and_respect_budget(self):
        from core.nlp.generative.memory import MemoryManager
        from services.model_resolver import get_model_resolver

        resolver = get_model_resolver()
        expected_kasumi = resolver.get_model("kasumi")
        expected_background = resolver.get_model("background")

        seen_models = []
        seen_max_tokens = []

        class _Completions:
            def create(self, **kwargs):
                seen_models.append(kwargs.get("model"))
                seen_max_tokens.append(kwargs.get("max_tokens"))
                msg = SimpleNamespace(content='{"action": "NONE"}', reasoning="")
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                    usage={"prompt_tokens": 250, "completion_tokens": 20, "cost": 0.03},
                )

        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
        mem_dir = os.path.join(self.tmp_dir.name, "mem_background")
        os.makedirs(mem_dir, exist_ok=True)
        with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: os.path.join(mem_dir, *p)), \
                patch("services.usage_tracker.get_usage_tracker", return_value=self.tracker), \
                patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}):
            mm = MemoryManager()
            mm._extract_worker_traced(
                fake_client,
                "google/gemini-4-neon",
                "Я сегодня тестирую новый финопс модуль",
                "Отлично!",
            )

        self.assertEqual(seen_models, [expected_background])
        self.assertGreaterEqual(seen_max_tokens[0], 700)
        stats = self.tracker.get_stats()
        self.assertAlmostEqual(stats["today"]["cost_rub"], 0.03, places=5)

        seen_models.clear()
        self.tracker.record_usage(source="chat", slot="uchuu", model_slug="google/gemini-4-neon", cost_rub=60.0)
        with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: os.path.join(mem_dir, *p)), \
                patch("services.usage_tracker.get_usage_tracker", return_value=self.tracker), \
                patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}):
            mm._extract_worker_traced(
                fake_client,
                "google/gemini-4-neon",
                "Я обновил свой рабочий ноутбук вчера вечером",
                "Круто!",
            )
        self.assertEqual(seen_models, [])

        self.tracker.clear_budget_bypass()
        UsageTracker.clear_instances()
        fresh_db = os.path.join(self.tmp_dir.name, "usage_tr.db")
        fresh_tracker = UsageTracker(db_path=fresh_db)

        llm = LLMProvider.__new__(LLMProvider)
        llm.giga_client = None
        llm.routerai_client = object()
        llm.WARM_PROMPT_LEAK_REPLIES = ["нет"]
        llm._is_system_prompt_leak = lambda _t: False
        llm._is_unexpected_english_reply = lambda _t, _u: False
        tr_slots = []

        def _fake_tr_slot(slot, _msgs, usage_source="chat"):
            tr_slots.append((slot, usage_source))
            return "Привет, друг!", expected_kasumi

        llm._ask_routerai_slot = _fake_tr_slot
        with patch("core.nlp.generative.llm_provider.get_usage_tracker", return_value=fresh_tracker), \
                patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}):
            translated = llm._translate_draft_to_russian("uchuu", "hi", "Hello friend!", usage_source="studio")
        self.assertEqual(translated, "Привет, друг!")
        self.assertEqual(tr_slots, [("kasumi", "studio")])

        fresh_tracker.record_usage(source="chat", slot="uchuu", model_slug="google/gemini-4-neon", cost_rub=60.0)
        tr_slots.clear()
        with patch("core.nlp.generative.llm_provider.get_usage_tracker", return_value=fresh_tracker), \
                patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}):
            blocked = llm._translate_draft_to_russian("uchuu", "hi", "Hello friend!", usage_source="studio")
        self.assertIsNone(blocked)
        self.assertEqual(tr_slots, [])

    def test_11_usage_tracker_ttl_cache_and_invalidation_on_record(self):
        self.tracker.record_usage(
            source="chat",
            slot="kasumi",
            model_slug="deepseek/deepseek-v4.1-flash",
            prompt_tokens=400,
            completion_tokens=100,
            cost_rub=1.25,
        )

        cfg_loads = {"n": 0}

        def _counting_load():
            cfg_loads["n"] += 1
            return {"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}

        with patch("services.usage_tracker.load_config", side_effect=_counting_load):
            ok_first, _ = self.tracker.check_budget(source="chat")
            self.assertTrue(ok_first)
            self.assertEqual(cfg_loads["n"], 1)

            with patch.object(
                self.tracker,
                "_get_connection",
                side_effect=AssertionError("DB queried unexpectedly inside TTL window"),
            ):
                cached_stats = self.tracker.get_stats()
                self.assertAlmostEqual(cached_stats["today"]["cost_rub"], 1.25, places=5)
                ok_cached, _ = self.tracker.check_budget(source="chat")
                self.assertTrue(ok_cached)
            self.assertEqual(cfg_loads["n"], 1)

            self.tracker.record_usage(
                source="chat",
                slot="kasumi",
                model_slug="deepseek/deepseek-v4.1-flash",
                prompt_tokens=200,
                completion_tokens=50,
                cost_rub=0.75,
            )
            fresh_stats = self.tracker.get_stats()
            self.assertAlmostEqual(fresh_stats["today"]["cost_rub"], 2.00, places=5)
            self.tracker._stats_cache_expires_at = time.monotonic() - 1.0
            expired_stats = self.tracker.get_stats()
            self.assertAlmostEqual(expired_stats["today"]["cost_rub"], 2.00, places=5)

    def test_12_main_chat_stays_deepseek_while_background_uses_deepseek_chain(self):
        from core.nlp.generative.memory import BACKGROUND_EXTRACTION_MAX_TOKENS, MemoryManager
        from services.model_resolver import ModelResolver

        resolver = ModelResolver(cache_path=os.path.join(self.tmp_dir.name, "models_bg.json"), auto_sync=False)
        self.assertEqual(resolver.get_model("kasumi"), "deepseek/deepseek-v4.1-flash")
        self.assertEqual(resolver.get_model("background"), "deepseek/deepseek-v4.1-flash-1214")

        chat_models = []
        llm = LLMProvider.__new__(LLMProvider)
        llm.routerai_client = object()
        llm._routerai_api_key = "sk-test"
        llm.ROUTERAI_MODELS = dict(LLMProvider.ROUTERAI_MODELS)
        llm._ask_routerai = lambda slug, _msgs, **_kw: chat_models.append(slug) or "Привет!"

        with patch("core.nlp.generative.llm_provider.get_model_resolver", return_value=resolver):
            ans, used_chat = llm._ask_routerai_slot("kasumi", [{"role": "user", "content": "Привет"}])
            llm.get_key_status = lambda: (False, True)
            llm._init_routerai = lambda: (True, "")
            ext_client, ext_model = llm._get_memory_extraction_target()
        self.assertIs(ext_client, llm.routerai_client)
        self.assertEqual(ext_model, "deepseek/deepseek-v4.1-flash-1214")
        self.assertEqual(ans, "Привет!")
        self.assertEqual(used_chat, "deepseek/deepseek-v4.1-flash")
        self.assertEqual(chat_models, ["deepseek/deepseek-v4.1-flash"])
        self.assertEqual(resolver.get_model("background"), "deepseek/deepseek-v4.1-flash-1214")

        seen_calls = []

        class _CompletionsFallback:
            def create(self, **kwargs):
                seen_calls.append({
                    "model": kwargs.get("model"),
                    "max_tokens": kwargs.get("max_tokens"),
                    "extra_body": kwargs.get("extra_body"),
                })
                if kwargs.get("model") == "deepseek/deepseek-v4.1-flash-1214":
                    raise RuntimeError("503 temporary backend error")
                if kwargs.get("model") == "deepseek/deepseek-v4-flash-0731":
                    raise RuntimeError("503 secondary backend error")
                msg = SimpleNamespace(content='{"action": "NONE"}', reasoning="")
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                    usage={"prompt_tokens": 200, "completion_tokens": 12, "cost": 0.01},
                )

        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_CompletionsFallback()))
        mem_dir = os.path.join(self.tmp_dir.name, "mem_fb")
        os.makedirs(mem_dir, exist_ok=True)
        with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: os.path.join(mem_dir, *p)), \
                patch("services.model_resolver.get_model_resolver", return_value=resolver), \
                patch("services.usage_tracker.get_usage_tracker", return_value=self.tracker), \
                patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}):
            mm = MemoryManager()
            ok = mm._extract_worker_traced(
                fake_client,
                "deepseek/deepseek-v4.1-flash",
                "Я сегодня тестирую фоновый экстрактор памяти",
                "Отлично!",
            )

        self.assertTrue(ok)
        self.assertEqual(
            [c["model"] for c in seen_calls],
            [
                "deepseek/deepseek-v4.1-flash-1214",
                "deepseek/deepseek-v4-flash-0731",
                "deepseek/deepseek-chat",
            ],
        )
        self.assertGreaterEqual(BACKGROUND_EXTRACTION_MAX_TOKENS, 2500)
        self.assertTrue(all(c["max_tokens"] == BACKGROUND_EXTRACTION_MAX_TOKENS for c in seen_calls))
        self.assertTrue(all(c["extra_body"] == {"reasoning": {"enabled": False}} for c in seen_calls))

    def test_13_memory_queue_throttling_dedup_and_bounded_retries(self):
        import threading
        from core.nlp.generative.memory import MemoryManager
        from services.model_resolver import ModelResolver

        resolver = ModelResolver(cache_path=os.path.join(self.tmp_dir.name, "models_q.json"), auto_sync=False)
        mem_dir = os.path.join(self.tmp_dir.name, "mem_queue")
        os.makedirs(mem_dir, exist_ok=True)

        state_lock = threading.Lock()
        active = {"cur": 0, "max": 0, "calls": 0}

        class _ThrottledCompletions:
            def create(self, **kwargs):
                with state_lock:
                    active["cur"] += 1
                    active["calls"] += 1
                    if active["cur"] > active["max"]:
                        active["max"] = active["cur"]
                try:
                    time.sleep(0.01)
                    msg = SimpleNamespace(content='{"action": "NONE"}', reasoning="")
                    return SimpleNamespace(
                        choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                        usage={"prompt_tokens": 100, "completion_tokens": 10, "cost": 0.005},
                    )
                finally:
                    with state_lock:
                        active["cur"] -= 1

        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_ThrottledCompletions()))
        with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: os.path.join(mem_dir, *p)), \
                patch("services.model_resolver.get_model_resolver", return_value=resolver), \
                patch("services.usage_tracker.get_usage_tracker", return_value=self.tracker), \
                patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}):
            mm = MemoryManager()
            mm._queue_delay_sec = 0.0
            mm._retry_base_delay_sec = 0.01

            pairs = [
                ("Я переехал в Новосибирск недавно", "Здорово!"),
                ("  я  переехал в новосибирск недавно ", "Здорово!"),
                ("Моё любимое блюдо теперь рамен", "Записала!"),
                ("Я купил новую видеокарту вчера", "Поздравляю!"),
                ("Моё любимое блюдо теперь рамен", "Записала!"),
            ]
            for u, a in pairs:
                mm.extract_facts_async(fake_client, "deepseek/deepseek-v4.1-flash", u, a)

            self.assertTrue(mm.flush_extraction_queue(timeout=5.0))
            self.assertEqual(active["max"], 1)
            self.assertEqual(active["calls"], 3)

            retry_calls = {"n": 0}

            class _AlwaysTruncatedOrFailing:
                def create(self, **kwargs):
                    retry_calls["n"] += 1
                    raise RuntimeError("503 service unavailable")

            failing_client = SimpleNamespace(chat=SimpleNamespace(completions=_AlwaysTruncatedOrFailing()))
            mm._max_extraction_attempts = 2
            mm.extract_facts_async(failing_client, "deepseek/deepseek-v4.1-flash", "Уникальная фраза про работу в пятницу", "Ок!")
            self.assertTrue(mm.flush_extraction_queue(timeout=5.0))
            self.assertEqual(retry_calls["n"], 6)

            enqueued_after_exhaustion = mm.extract_facts_async(
                failing_client,
                "deepseek/deepseek-v4.1-flash",
                "Уникальная фраза про работу в пятницу",
                "Ок!",
            )
            self.assertFalse(enqueued_after_exhaustion)

    def test_14_reasoning_truncation_emits_explicit_warning(self):
        from services.usage_tracker import log_if_reasoning_truncated

        truncated_resp = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="length",
                    message=SimpleNamespace(content="", reasoning="thinking steps..."),
                )
            ],
            usage={
                "prompt_tokens": 900,
                "completion_tokens": 560,
                "completion_tokens_details": {"reasoning_tokens": 560},
            },
        )
        with self.assertLogs("akira.usage_tracker", level="WARNING") as cm:
            flagged = log_if_reasoning_truncated(
                truncated_resp,
                model_slug="deepseek/deepseek-v4.1-flash",
                source="memory",
                slot="kasumi",
            )
        self.assertTrue(flagged)
        joined_logs = "\n".join(cm.output)
        self.assertIn("finish_reason=length", joined_logs)
        self.assertIn("completion_tokens=560", joined_logs)
        self.assertIn("reasoning_tokens=560", joined_logs)
        self.assertIn("empty_content=True", joined_logs)

        normal_resp = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content='{"action": "NONE"}', reasoning=""),
                )
            ],
            usage={"prompt_tokens": 200, "completion_tokens": 12},
        )
        self.assertFalse(log_if_reasoning_truncated(normal_resp, model_slug="deepseek/deepseek-v4.1-flash-1214"))


if __name__ == "__main__":
    unittest.main()
