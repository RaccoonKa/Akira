import asyncio
import datetime
import io
import os
import tempfile
import time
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


class TestStage21CareStateAndEmpathy(unittest.TestCase):
    def test_01_zero_comments_and_manifesto_empathy_blocks(self):
        for rel in ("services/care_state.py", "services/persona_provider.py"):
            comments = _find_comments(ROOT_DIR / rel)
            self.assertEqual(comments, [], f"Unexpected comments in {rel}: {comments}")

        from services.persona_provider import PersonaProvider

        with tempfile.TemporaryDirectory() as td:
            provider = PersonaProvider(cache_path=Path(td) / "persona.json")
            prompt = provider.build_system_prompt(
                cfg={"assistant_name": "Акира", "user_name": "Свят", "user_gender": "male"},
                git_author_string="Akira <akira@local>",
                allow_remote=False,
            )
            self.assertIn("ЖИВАЯ ЛЮБОЗНАТЕЛЬНОСТЬ", prompt)
            self.assertIn("ЗАБОТА ПРИ НЕДОМОГАНИИ", prompt)
            self.assertIn("Вжух", prompt)

    def test_02_care_state_sqlite_persistence_prompt_block_and_recovery(self):
        from services.care_state import CARE_DISCUSS_INTERVAL_SEC, CareStateManager

        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "care_state.db")
            mgr = CareStateManager(db_path=db_path)
            self.assertFalse(mgr.get_state()["is_sick"])
            self.assertEqual(mgr.build_prompt_block(), ("", False))

            now_ts = 1700000000.0
            mgr.sync_from_payload(
                {
                    "is_sick": True,
                    "symptom_summary": "температура 38 и болит горло",
                    "started_at": now_ts - 3600.0,
                    "last_discussed_at": now_ts - 3600.0,
                    "should_ask_in_chat": True,
                }
            )

            mgr_reloaded = CareStateManager(db_path=db_path)
            st = mgr_reloaded.get_state()
            self.assertTrue(st["is_sick"])
            self.assertIn("температура 38", st["symptom_summary"])
            self.assertTrue(st["should_ask_in_chat"])

            block, should_ask = mgr_reloaded.build_prompt_block(now_ts=now_ts)
            self.assertIn("[СТАТУС ЗАБОТЫ О ЗДОРОВЬЕ]", block)
            self.assertIn("температура 38 и болит горло", block)
            self.assertTrue(should_ask)

            mgr_reloaded.mark_discussed(now_ts=now_ts)
            block_recent, should_ask_recent = mgr_reloaded.build_prompt_block(now_ts=now_ts + 600.0)
            self.assertIn("[СТАТУС ЗАБОТЫ О ЗДОРОВЬЕ]", block_recent)
            self.assertFalse(should_ask_recent)
            self.assertIn("не повторяй вопрос", block_recent)

            _, should_ask_later = mgr_reloaded.build_prompt_block(now_ts=now_ts + CARE_DISCUSS_INTERVAL_SEC + 10.0)
            self.assertTrue(should_ask_later)

            recovered = mgr_reloaded.check_user_recovery_message("Мне уже гораздо лучше, температура спала!", now_ts=now_ts + 700.0)
            self.assertTrue(recovered)
            self.assertFalse(mgr_reloaded.get_state()["is_sick"])
            self.assertEqual(mgr_reloaded.build_prompt_block(now_ts=now_ts + 700.0), ("", False))

    def test_03_websocket_care_state_sync_snapshot_and_checkin_prompt(self):
        from services.care_state import CareStateManager
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory() as td:
            mgr = CareStateManager(db_path=os.path.join(td, "care_ws.db"))
            client = tg_mod.TelegramBotThread()
            received_checkins = []
            client.care_checkin_requested.connect(lambda st: received_checkins.append(st))

            with patch("services.care_state.get_care_state_manager", return_value=mgr):
                asyncio.run(
                    client._handle_server_message(
                        {
                            "action": "care_state_sync",
                            "care_state": {
                                "is_sick": True,
                                "symptom_summary": "простуда и слабость",
                                "started_at": time.time() - 1000.0,
                                "should_ask_in_chat": True,
                            },
                        }
                    )
                )
                self.assertTrue(mgr.get_state()["is_sick"])
                self.assertEqual(mgr.get_state()["symptom_summary"], "простуда и слабость")

                asyncio.run(
                    client._handle_server_message(
                        {
                            "action": "care_checkin_prompt",
                            "care_state": {
                                "is_sick": True,
                                "symptom_summary": "простуда и слабость",
                                "should_ask_in_chat": True,
                            },
                        }
                    )
                )
                self.assertEqual(len(received_checkins), 1)
                self.assertTrue(received_checkins[0]["is_sick"])

                asyncio.run(
                    client._handle_server_message(
                        {
                            "action": "context_snapshot_synced",
                            "care_state": {
                                "is_sick": False,
                                "symptom_summary": "",
                                "should_ask_in_chat": False,
                            },
                        }
                    )
                )
                self.assertFalse(mgr.get_state()["is_sick"])

    def test_04_care_checkin_game_mode_block_and_night_whisper(self):
        from services.care_state import CareStateManager, deliver_care_checkin_to_main_window

        with tempfile.TemporaryDirectory() as td:
            mgr = CareStateManager(db_path=os.path.join(td, "care_deliver.db"))
            mgr.sync_from_payload({"is_sick": True, "symptom_summary": "насморк", "should_ask_in_chat": True})

            mw = MagicMock()
            mw._is_shutting_down = False
            mw.is_game_mode = True
            mw.is_muted = False
            mw.tts_thread.isRunning.return_value = False
            mw._is_user_actively_chatting.return_value = False
            mw.config = {"is_whisper_mode": False}

            with patch("services.care_state.get_care_state_manager", return_value=mgr), \
                    patch("services.telegram.telegram_bot.push_context_snapshot_to_server") as mock_push:
                blocked = deliver_care_checkin_to_main_window(mw, "Как ты себя чувствуешь?", now=datetime.datetime(2026, 12, 10, 15, 0))
                self.assertFalse(blocked)
                mw.speak_reply.assert_not_called()

                mw.is_game_mode = False
                ok_day = deliver_care_checkin_to_main_window(mw, "Как ты себя чувствуешь?", now=datetime.datetime(2026, 12, 10, 15, 0))
                self.assertTrue(ok_day)
                mw.speak_reply.assert_called_with("Как ты себя чувствуешь?", is_whisper=False)
                mock_push.assert_called_with(force=True)
                self.assertGreater(mgr.get_state()["last_discussed_at"], 0.0)

                ok_night = deliver_care_checkin_to_main_window(mw, "Тихо спрошу — как горло?", now=datetime.datetime(2026, 12, 10, 22, 15))
                self.assertTrue(ok_night)
                mw.speak_reply.assert_called_with("Тихо спрошу — как горло?", is_whisper=True)


if __name__ == "__main__":
    unittest.main()
