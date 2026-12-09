import datetime
import io
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage17CrossDeviceContinuity(unittest.TestCase):
    def test_01_no_hash_comments_in_cross_device_continuity(self):
        target = ROOT_DIR / "services" / "cross_device_continuity.py"
        src = target.read_text(encoding="utf-8")
        comments = [
            tok.string
            for tok in tokenize.generate_tokens(io.StringIO(src).readline)
            if tok.type == tokenize.COMMENT
        ]
        self.assertEqual(comments, [])

    def test_02_ttl_4h_window_and_min_gap_3min_selection(self):
        from services.cross_device_continuity import (
            CROSS_DEVICE_TTL_SEC,
            MIN_SWITCH_GAP_SEC,
            format_elapsed_ru,
            select_continuity_candidate,
        )

        self.assertEqual(CROSS_DEVICE_TTL_SEC, 14400)
        self.assertEqual(MIN_SWITCH_GAP_SEC, 180)
        self.assertEqual(format_elapsed_ru(9600), "2 часа 40 минут назад")
        self.assertEqual(format_elapsed_ru(3600), "1 час назад")

        now_ts = 1_760_000_000.0
        too_fresh = [{"id": 10, "role": "user", "content": "Привет", "created_at": now_ts - 120}]
        self.assertIsNone(select_continuity_candidate(too_fresh, now_ts=now_ts, state={}))

        too_old = [{"id": 11, "role": "user", "content": "Старое", "created_at": now_ts - 14401}]
        self.assertIsNone(select_continuity_candidate(too_old, now_ts=now_ts, state={}))

        valid_tail = [
            {"id": 20, "role": "user", "content": "Пойду полежу, обещаю не трогать код", "created_at": now_ts - 4200},
            {"id": 21, "role": "assistant", "content": "Отдыхай давай!", "created_at": now_ts - 4180},
        ]
        cand = select_continuity_candidate(valid_tail, now_ts=now_ts, state={})
        self.assertIsNotNone(cand)
        self.assertEqual(cand["event_id"], "tg:21")
        self.assertEqual(len(cand["tail"]), 2)

        only_assistant = [
            {"id": 30, "role": "assistant", "content": "Пинг 1", "created_at": now_ts - 1000},
            {"id": 31, "role": "assistant", "content": "Пинг 2", "created_at": now_ts - 900},
        ]
        self.assertIsNone(select_continuity_candidate(only_assistant, now_ts=now_ts, state={}))

    def test_03_watermark_prevents_groundhog_day_on_reboots(self):
        from services.cross_device_continuity import (
            load_continuity_state,
            mark_tg_event_greeted,
            select_continuity_candidate,
        )

        with tempfile.TemporaryDirectory(prefix="akira_cd_wm_") as tmp:
            with patch(
                "services.cross_device_continuity.get_user_data_path",
                side_effect=lambda *p: str(Path(tmp).joinpath(*p)),
            ):
                now_ts = 1_760_000_000.0
                msgs = [
                    {"id": 51, "role": "user", "content": "Я скоро приду", "created_at": now_ts - 1800},
                ]
                cand = select_continuity_candidate(msgs, now_ts=now_ts)
                self.assertIsNotNone(cand)
                self.assertEqual(cand["event_id"], "tg:51")

                mark_tg_event_greeted(cand["event_id"], now_ts=now_ts)
                saved = load_continuity_state()
                self.assertEqual(saved["last_greeted_tg_event_id"], "tg:51")

                self.assertIsNone(select_continuity_candidate(msgs, now_ts=now_ts + 30))

                msgs.append({"id": 52, "role": "user", "content": "Уже сажусь за комп", "created_at": now_ts - 600})
                cand2 = select_continuity_candidate(msgs, now_ts=now_ts)
                self.assertIsNotNone(cand2)
                self.assertEqual(cand2["event_id"], "tg:52")

    def test_04_finops_budget_and_timeout_fallback(self):
        from services.cross_device_continuity import generate_continuity_greeting
        from services.usage_tracker import UsageTracker

        with tempfile.TemporaryDirectory(prefix="akira_cd_finops_") as tmp:
            tracker = UsageTracker(db_path=str(Path(tmp) / "usage.db"))
            cand = {
                "event_id": "tg:77",
                "age_sec": 3600.0,
                "latest_ts": 1_760_000_000.0,
                "tail": [
                    {"id": 77, "role": "user", "content": "Обещаю спать, код не трогаю", "created_at": 1_760_000_000.0}
                ],
            }
            cfg = {"user_name": "Свят", "user_gender": "male", "api_keys": {"routerai": "sk-test"}}

            with patch("services.usage_tracker.get_usage_tracker", return_value=tracker), \
                    patch.object(tracker, "check_budget", return_value=(False, "Лимит исчерпан")):
                res = generate_continuity_greeting(cand, cfg=cfg)
                self.assertIsNone(res)

            with patch("services.usage_tracker.get_usage_tracker", return_value=tracker), \
                    patch("services.model_resolver.get_model_resolver") as mock_mr, \
                    patch("openai.OpenAI") as mock_openai:
                mock_openai.return_value = MagicMock()
                mock_mr.return_value.execute_sync_with_recovery.side_effect = TimeoutError("timed out")
                res_timeout = generate_continuity_greeting(cand, cfg=cfg, timeout_sec=3.0)
                self.assertIsNone(res_timeout)

            fake_resp = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="А кто-то обещал отдыхать и не трогать код! 😉"))],
                usage=SimpleNamespace(prompt_tokens=140, completion_tokens=22, cost=0.01),
            )
            fake_client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_kw: fake_resp))
            )
            fake_llm = SimpleNamespace(_init_routerai=lambda: (True, ""), routerai_client=fake_client)
            with patch("services.usage_tracker.get_usage_tracker", return_value=tracker), \
                    patch("services.model_resolver.get_model_resolver") as mock_mr:
                mock_mr.return_value.execute_sync_with_recovery.side_effect = (
                    lambda slot, key, fn: (fn("deepseek/deepseek-chat"), "deepseek/deepseek-chat")
                )
                ans = generate_continuity_greeting(
                    cand,
                    cfg=cfg,
                    llm=fake_llm,
                    now_dt=datetime.datetime(2026, 12, 9, 22, 15),
                )
            self.assertIn("обещал отдыхать", ans)
            stats = tracker.get_stats()
            self.assertEqual(stats["by_source_today"]["akira"]["requests"], 1)
            self.assertEqual(stats["by_source_today"]["akira"]["prompt_tokens"], 140)

    def test_05_desktop_handoff_payload_and_night_whisper_game_mode(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from services.telegram.telegram_bot import build_context_snapshot_payload

        llm = LLMProvider.__new__(LLMProvider)
        llm.max_history = 10
        llm.history = []
        llm.compact_history = []
        llm.max_compact_history = 14
        llm._history_lock = __import__("threading").RLock()
        llm.memory = SimpleNamespace(get_memory_summary=lambda max_chars=2000: "Любит кофе")

        llm._record_compact_turn("Пойду спать, завтра допишу", "Спокойной ночи!", source="compact")
        llm.record_assistant_message("С возвращением! Всё-таки не спится?", source="compact")
        parser = SimpleNamespace(llm=llm)

        with patch("services.telegram.telegram_bot.load_git_commits", return_value=[]):
            payload = build_context_snapshot_payload(parser=parser, device_offline_transition=True)
        self.assertTrue(payload["device_offline_transition"])
        self.assertEqual(payload["continuity_ttl_sec"], 14400)
        self.assertGreaterEqual(len(payload["recent_session_messages"]), 3)
        self.assertIn("created_at", payload["recent_session_messages"][-1])

        from gui.windows.chat_window import MainWindow

        spoken_calls = []
        chat_msgs = []
        pushed = []
        fake_win = SimpleNamespace(
            _cross_device_greeting_pending=True,
            _startup_greeting_deferred=True,
            _initial_greeting_handled=False,
            _is_shutting_down=False,
            is_game_mode=False,
            is_muted=False,
            config={"is_whisper_mode": False},
            chat_history=SimpleNamespace(add_akira_message=lambda txt, emotion="happy": chat_msgs.append(txt)),
            command_parser=parser,
            speak_reply=lambda txt, is_whisper=False: spoken_calls.append((txt, is_whisper)),
        )
        with tempfile.TemporaryDirectory(prefix="akira_cd_ui_") as tmp, \
                patch("services.cross_device_continuity.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                patch("audio.tts.is_night_whisper_hours", return_value=True), \
                patch("services.telegram.telegram_bot.push_context_snapshot_to_server", side_effect=lambda force=False: pushed.append(force)):
            MainWindow._on_cross_device_greeting_ready(fake_win, "Тс-с, снова за компьютером?", "tg:901")
        self.assertEqual(chat_msgs, ["Тс-с, снова за компьютером?"])
        self.assertEqual(spoken_calls, [("Тс-с, снова за компьютером?", True)])
        self.assertEqual(pushed, [True])

        spoken_calls.clear()
        fake_win.is_game_mode = True
        with tempfile.TemporaryDirectory(prefix="akira_cd_game_") as tmp, \
                patch("services.cross_device_continuity.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                patch("services.telegram.telegram_bot.push_context_snapshot_to_server"):
            MainWindow._on_cross_device_greeting_ready(fake_win, "Тихое сообщение в игре", "tg:902")
        self.assertEqual(spoken_calls, [])


if __name__ == "__main__":
    unittest.main()
