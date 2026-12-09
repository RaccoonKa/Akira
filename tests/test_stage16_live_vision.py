import base64
import io
import os
import sys
import tempfile
import threading
import time
import tokenize
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import httpx
import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _make_textured_frame(seed: int = 1, w: int = 640, h: int = 360) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = rng.integers(30, 225, size=(h, w, 3), dtype=np.uint8)
    cv2.rectangle(img, (20 + (seed * 37) % 200, 30), (180 + (seed * 37) % 200, 220), (240, 80, 40), -1)
    cv2.circle(img, (int(w / 2), int(h / 2)), 45 + (seed % 5) * 12, (40, 220, 90), -1)
    return img


class TestStage16LiveVision(unittest.TestCase):
    def test_01_no_hash_comments_in_live_vision_modules(self):
        for rel in (
            "services/vision_observer.py",
            "services/model_resolver.py",
            "tests/test_stage16_live_vision.py",
        ):
            src = (ROOT_DIR / rel).read_text(encoding="utf-8")
            comments = [
                t for t in tokenize.generate_tokens(io.StringIO(src).readline)
                if t.type == tokenize.COMMENT
            ]
            self.assertEqual(comments, [], f"Found comments in {rel}: {comments}")

    def test_02_model_resolver_vision_slot_and_qwen_only_self_healing(self):
        from services.model_resolver import DEFAULT_SLOT_MODELS, ModelResolver, _score_candidate_for_slot

        self.assertEqual(DEFAULT_SLOT_MODELS["vision"], "qwen/qwen3-vl-30b-a3b-instruct")
        self.assertIsNone(_score_candidate_for_slot("openai/gpt-4o-mini", "vision"))
        self.assertIsNone(_score_candidate_for_slot("google/gemini-2.5-flash", "vision"))
        self.assertIsNone(_score_candidate_for_slot("qwen/qwen3-32b", "vision"))
        self.assertIsNotNone(_score_candidate_for_slot("qwen/qwen3-vl-8b-instruct", "vision"))
        self.assertIsNotNone(_score_candidate_for_slot("qwen/qwen2.5-vl-7b-instruct", "vision"))

        with tempfile.TemporaryDirectory(prefix="akira_mr_vis_") as tmp:
            cache_file = Path(tmp) / "models_cache.json"
            resolver = ModelResolver(cache_path=str(cache_file), auto_sync=False)
            self.assertEqual(resolver.get_model("vision"), "qwen/qwen3-vl-30b-a3b-instruct")

            class _FakeModelsResp:
                status_code = 200

                def json(self):
                    return {
                        "data": [
                            {"id": "openai/gpt-4o-mini"},
                            {"id": "qwen/qwen3-32b"},
                            {"id": "qwen/qwen3-vl-32b-instruct"},
                        ]
                    }

            class _FakeClient:
                def __init__(self, timeout=None):
                    self.timeout = timeout

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def get(self, url, headers=None):
                    if "/api/models-config" in url:
                        raise httpx.ConnectError("VPS unreachable")
                    return _FakeModelsResp()

            seen = []

            def _attempt(mid: str):
                seen.append(mid)
                if mid in (
                    "qwen/qwen3-vl-30b-a3b-instruct",
                    "qwen/qwen3-vl-8b-instruct",
                    "qwen/qwen2.5-vl-7b-instruct",
                ):
                    err = RuntimeError("HTTP 404 model not found")
                    err.status_code = 404
                    raise err
                return f"ok:{mid}"

            with patch("services.model_resolver.httpx.AsyncClient", _FakeClient):
                res, used = resolver.execute_sync_with_recovery("vision", "sk-test", _attempt)

            self.assertEqual(res, "ok:qwen/qwen3-vl-32b-instruct")
            self.assertEqual(used, "qwen/qwen3-vl-32b-instruct")
            self.assertEqual(
                seen,
                [
                    "qwen/qwen3-vl-30b-a3b-instruct",
                    "qwen/qwen3-vl-8b-instruct",
                    "qwen/qwen2.5-vl-7b-instruct",
                    "qwen/qwen3-vl-32b-instruct",
                ],
            )

    def test_03_auto_detail_selection_low_vs_high_and_encoding_dimensions(self):
        from services.vision_observer import (
            encode_frame_jpeg_data_url,
            is_motion_vision_query,
            select_vision_detail_mode,
        )

        self.assertEqual(select_vision_detail_mode("что вокруг меня происходит"), "low")
        self.assertEqual(select_vision_detail_mode("как я выгляжу сегодня"), "low")
        self.assertEqual(select_vision_detail_mode("кто рядом со мной"), "low")
        self.assertEqual(select_vision_detail_mode("прочитай, что тут написано"), "high")
        self.assertEqual(select_vision_detail_mode("что за предмет у меня в руках"), "high")
        self.assertEqual(select_vision_detail_mode("посмотри поближе на этикетку"), "high")

        self.assertTrue(is_motion_vision_query("что сейчас было"))
        self.assertTrue(is_motion_vision_query("что промелькнуло за спиной"))
        self.assertTrue(is_motion_vision_query("что я только что показал"))
        self.assertFalse(is_motion_vision_query("как я выгляжу"))

        hd_frame = _make_textured_frame(seed=7, w=1920, h=1080)
        low_url = encode_frame_jpeg_data_url(hd_frame, detail="low")
        high_url = encode_frame_jpeg_data_url(hd_frame, detail="high")
        self.assertTrue(low_url.startswith("data:image/jpeg;base64,"))
        self.assertTrue(high_url.startswith("data:image/jpeg;base64,"))

        low_img = cv2.imdecode(np.frombuffer(base64.b64decode(low_url.split(",", 1)[1]), dtype=np.uint8), cv2.IMREAD_COLOR)
        high_img = cv2.imdecode(np.frombuffer(base64.b64decode(high_url.split(",", 1)[1]), dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertLessEqual(low_img.shape[1], 640)
        self.assertLessEqual(low_img.shape[0], 360)
        self.assertLessEqual(high_img.shape[1], 1280)
        self.assertLessEqual(high_img.shape[0], 720)

    def test_04_strict_privacy_block_and_zero_cost_idle_default(self):
        from core.utils.config import DEFAULT_CONFIG
        from services.vision_observer import VISION_DISABLED_REPLY, VisionObserver

        self.assertFalse(DEFAULT_CONFIG["live_vision_enabled"])
        self.assertFalse(DEFAULT_CONFIG["live_vision_ambient_enabled"])

        obs = VisionObserver()
        fake_llm = MagicMock()
        disabled_cfg = {"live_vision_enabled": False, "live_vision_ambient_enabled": True, "api_keys": {"routerai": "sk-1"}}
        with patch("services.vision_observer.open_video_capture", side_effect=AssertionError("Camera must not open")):
            ok, msg = obs.inspect_scene("что у меня в руках", llm=fake_llm, cfg=disabled_cfg)
            self.assertFalse(ok)
            self.assertEqual(msg, VISION_DISABLED_REPLY)
            fake_llm.ask_vision.assert_not_called()

            amb = obs.process_ambient_frame(_make_textured_frame(1), cfg=disabled_cfg, llm=fake_llm)
            self.assertIsNone(amb)
            fake_llm.call_vision_raw.assert_not_called()

        zero_cost_cfg = {"live_vision_enabled": True, "live_vision_ambient_enabled": False, "api_keys": {"routerai": "sk-1"}}
        with patch("services.vision_observer.get_system_idle_seconds", return_value=0.0):
            amb2 = obs.process_ambient_frame(_make_textured_frame(2), cfg=zero_cost_cfg, now_mono=100.0, llm=fake_llm)
            self.assertIsNone(amb2)
            fake_llm.call_vision_raw.assert_not_called()
            self.assertEqual(len(obs.get_ring_frames(count=1, max_age_sec=5.0, now_mono=100.5)), 1)

    def test_05_ring_buffer_instant_capture_and_two_frame_motion_query(self):
        from services.vision_observer import VisionObserver

        obs = VisionObserver()
        now_m = time.monotonic()
        obs.push_ring_frame(_make_textured_frame(10), now_mono=now_m - 0.6)
        obs.push_ring_frame(_make_textured_frame(11), now_mono=now_m - 0.1)

        calls = []

        class _FakeLLM:
            def ask_vision(self, user_text, image_data_urls, detail="low", max_tokens=90, **_kw):
                calls.append((user_text, len(image_data_urls), detail, max_tokens))
                return "Вижу чашку кофе."

        cfg = {"live_vision_enabled": True, "live_vision_ambient_enabled": False, "api_keys": {"routerai": "sk-1"}}
        with tempfile.TemporaryDirectory(prefix="akira_vis_ring_") as tmp:
            from services.usage_tracker import UsageTracker
            tracker = UsageTracker(db_path=str(Path(tmp) / "usage.db"))
            with patch("services.vision_observer.get_usage_tracker", return_value=tracker), \
                    patch("services.vision_observer.open_video_capture", side_effect=AssertionError("Should use ring buffer")):
                ok1, ans1 = obs.inspect_scene("как я выгляжу", llm=_FakeLLM(), cfg=cfg)
                self.assertTrue(ok1)
                self.assertEqual(ans1, "Вижу чашку кофе.")
                self.assertEqual(calls[-1], ("как я выгляжу", 1, "low", 220))

                ok2, _ = obs.inspect_scene("прочитай, что тут написано", llm=_FakeLLM(), cfg=cfg)
                self.assertTrue(ok2)
                self.assertEqual(calls[-1], ("прочитай, что тут написано", 1, "high", 360))

                ok3, _ = obs.inspect_scene("что я только что показал", llm=_FakeLLM(), cfg=cfg)
                self.assertTrue(ok3)
                self.assertEqual(calls[-1], ("что я только что показал", 2, "low", 220))

    def test_06_finops_guardrails_cooldown_dhash_darkness_game_mode_and_budget(self):
        from services.usage_tracker import UsageTracker
        from services.vision_observer import VisionObserver

        with tempfile.TemporaryDirectory(prefix="akira_vis_finops_") as tmp:
            tracker = UsageTracker(db_path=str(Path(tmp) / "usage.db"))
            obs = VisionObserver(ambient_cooldown_sec=25.0, max_ambient_per_hour=60, dhash_threshold=8)
            fake_llm = MagicMock()
            fake_llm.call_vision_raw.return_value = "Пользователь работает за столом."

            cfg = {
                "live_vision_enabled": True,
                "live_vision_ambient_enabled": True,
                "is_game_mode": False,
                "daily_budget_limit_rub": 50.0,
                "api_keys": {"routerai": "sk-1"},
            }
            frame_a = _make_textured_frame(seed=101)
            frame_b = _make_textured_frame(seed=202)
            dark_frame = np.zeros((360, 640, 3), dtype=np.uint8)

            with patch("services.vision_observer.get_usage_tracker", return_value=tracker), \
                    patch("services.vision_observer.get_system_idle_seconds", return_value=0.0):
                self.assertIsNone(obs.process_ambient_frame(dark_frame, cfg=cfg, now_mono=10.0, llm=fake_llm))
                self.assertEqual(fake_llm.call_vision_raw.call_count, 0)

                game_cfg = dict(cfg, is_game_mode=True)
                self.assertIsNone(obs.process_ambient_frame(frame_a, cfg=game_cfg, now_mono=20.0, llm=fake_llm))
                self.assertEqual(fake_llm.call_vision_raw.call_count, 0)

                res1 = obs.process_ambient_frame(frame_a, cfg=cfg, now_mono=30.0, llm=fake_llm)
                self.assertEqual(res1, "Пользователь работает за столом.")
                self.assertEqual(fake_llm.call_vision_raw.call_count, 1)
                self.assertEqual(obs.get_fresh_scene_context(cfg=cfg, now_mono=40.0), "Пользователь работает за столом.")

                self.assertIsNone(obs.process_ambient_frame(frame_b, cfg=cfg, now_mono=45.0, llm=fake_llm))
                self.assertEqual(fake_llm.call_vision_raw.call_count, 1)

                res2 = obs.process_ambient_frame(frame_b, cfg=cfg, now_mono=60.0, llm=fake_llm)
                self.assertEqual(res2, "Пользователь работает за столом.")
                self.assertEqual(fake_llm.call_vision_raw.call_count, 2)

                self.assertIsNone(obs.process_ambient_frame(frame_a, cfg=cfg, now_mono=95.0, llm=fake_llm))
                self.assertEqual(fake_llm.call_vision_raw.call_count, 2)

                tracker.record_usage("chat", "kasumi", "deepseek/deepseek-v4.1-flash", prompt_tokens=100, completion_tokens=50, cost_rub=60.0)
                frame_c = _make_textured_frame(seed=303)
                self.assertIsNone(obs.process_ambient_frame(frame_c, cfg=cfg, now_mono=130.0, llm=fake_llm))
                self.assertEqual(fake_llm.call_vision_raw.call_count, 2)

    def test_07_base64_stripped_from_llm_history_and_studio_db(self):
        from core.database.chat_db import StudioChatDatabase
        from core.nlp.generative.llm_provider import LLMProvider
        from services.usage_tracker import UsageTracker

        with tempfile.TemporaryDirectory(prefix="akira_vis_b64_") as tmp:
            tracker = UsageTracker(db_path=str(Path(tmp) / "usage.db"))
            db = StudioChatDatabase(db_path=str(Path(tmp) / "studio.db"))
            sid = db.create_session("Vision test")
            fake_b64 = "data:image/jpeg;base64," + ("A" * 2048)
            db.add_message(sid, "user", f"Посмотри {fake_b64}")
            msgs = db.get_messages(sid)
            self.assertNotIn("data:image/jpeg;base64,", msgs[0]["content"])

            llm = LLMProvider.__new__(LLMProvider)
            llm.max_history = 10
            llm.history = []
            llm.compact_history = []
            llm.max_compact_history = 14
            llm._history_lock = threading.RLock()
            llm.active_model = "kasumi"
            llm.base_system_prompt = "Ты Акира."
            llm._routerai_api_key = "sk-test"
            llm.memory = SimpleNamespace(
                get_memory_context=lambda: "",
                extract_facts_async=lambda *a, **kw: None,
            )
            llm.lore_rag = SimpleNamespace(get_relevant_lore=lambda _q: "")
            llm._init_system_prompt = lambda: None
            llm._init_routerai = lambda: (True, "")

            fake_resp = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="На фото кружка с чаем!", reasoning=""))],
                usage=SimpleNamespace(prompt_tokens=320, completion_tokens=18, cost=0.04),
            )
            fake_client = SimpleNamespace(
                chat=SimpleNamespace(
                    completions=SimpleNamespace(create=lambda **_kw: fake_resp)
                )
            )
            llm.routerai_client = fake_client

            with patch("core.nlp.generative.llm_provider.get_usage_tracker", return_value=tracker), \
                    patch("core.nlp.generative.llm_provider.get_model_resolver") as mock_mr:
                mock_mr.return_value.execute_sync_with_recovery.side_effect = lambda slot, key, fn: (fn("qwen/qwen3-vl-30b-a3b-instruct"), "qwen/qwen3-vl-30b-a3b-instruct")
                ans = llm.ask_vision("что у меня в руках", [fake_b64], detail="high", max_tokens=320)

            self.assertIn("кружка", ans)
            self.assertEqual(
                LLMProvider._trim_to_complete_sentence("Ты в наушниках. Ты смотришь вниз,"),
                "Ты в наушниках.",
            )
            from services.persona_provider import PersonaProvider
            prompt_txt = PersonaProvider(cache_path=Path(tmp) / "p.json").build_system_prompt(
                {"user_name": "Свят", "user_gender": "male"},
                git_author_string="Akira <a@b.c>",
                allow_remote=False,
            )
            self.assertIn("Живое зрение", prompt_txt)
            for item in llm.history + llm.compact_history:
                self.assertNotIn("data:image/", item["content"])
                self.assertNotIn("base64,", item["content"])
            stats = tracker.get_stats()
            self.assertEqual(stats["by_source_today"]["akira"]["requests"], 1)
            self.assertEqual(stats["by_source_today"]["akira"]["prompt_tokens"], 320)

    def test_08_command_parser_routing_and_settings_privacy_toggles(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QMainWindow
        from core.nlp.parser.command_parser import CommandParser
        from gui.windows.settings_window import SettingsFrame

        parser = CommandParser.__new__(CommandParser)
        self.assertEqual(parser._check_rules("что у меня в руках"), "vision_inspect")
        self.assertEqual(parser._check_rules("прочитай, что тут написано на этом длинном листе бумаги пожалуйста"), "vision_inspect")
        self.assertEqual(parser._check_rules("что сейчас было за моей спиной"), "vision_inspect")

        from core.utils.config import DEFAULT_CONFIG
        app = QApplication.instance() or QApplication(sys.argv)
        host = QMainWindow()
        with patch("gui.windows.settings_window.load_config", return_value=dict(DEFAULT_CONFIG)):
            panel = SettingsFrame(host)
        emitted = []
        spoken = []
        panel.live_vision_state_changed.connect(lambda en, amb: emitted.append((en, amb)))
        panel.speak_requested.connect(spoken.append)
        try:
            self.assertTrue(hasattr(panel, "live_vision_toggle"))
            self.assertTrue(hasattr(panel, "live_vision_ambient_toggle"))
            self.assertFalse(panel.live_vision_toggle.isChecked())
            self.assertFalse(panel.live_vision_ambient_toggle.isChecked())
            self.assertFalse(panel.live_vision_ambient_toggle.isEnabled())

            panel.routerai_key = ""
            with patch("gui.windows.settings_window.load_config", return_value=dict(DEFAULT_CONFIG)), \
                    patch("gui.windows.settings_window.save_config"):
                panel.live_vision_toggle.setChecked(True)
                app.processEvents()
                self.assertFalse(panel.live_vision_toggle.isChecked())
                self.assertFalse(panel.live_vision_ambient_toggle.isEnabled())
                self.assertEqual(emitted, [])
                self.assertIn(
                    "Подключи Router AI, чтобы я смогла наблюдать за обстановкой через твою камеру",
                    spoken,
                )

            panel.routerai_key = "sk-test"
            with patch("gui.windows.settings_window.load_config", return_value=dict(DEFAULT_CONFIG)), \
                    patch("gui.windows.settings_window.save_config"):
                panel.live_vision_toggle.setChecked(True)
                app.processEvents()
                self.assertTrue(panel.live_vision_toggle.isChecked())
                self.assertTrue(panel.live_vision_ambient_toggle.isEnabled())
                self.assertIn((True, False), emitted)

            import datetime
            from audio.tts import is_night_whisper_hours
            self.assertFalse(is_night_whisper_hours(datetime.datetime(2026, 12, 9, 20, 59)))
            self.assertTrue(is_night_whisper_hours(datetime.datetime(2026, 12, 9, 21, 0)))
            self.assertTrue(is_night_whisper_hours(datetime.datetime(2026, 12, 9, 23, 59)))
            self.assertTrue(is_night_whisper_hours(datetime.datetime(2026, 12, 10, 0, 0)))
            self.assertTrue(is_night_whisper_hours(datetime.datetime(2026, 12, 10, 6, 59)))
            self.assertFalse(is_night_whisper_hours(datetime.datetime(2026, 12, 10, 7, 0)))
        finally:
            panel.deleteLater()
            host.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
