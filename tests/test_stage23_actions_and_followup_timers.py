import tempfile
import unittest
from pathlib import Path


class TestStage23ActionsAndFollowupTimers(unittest.TestCase):
    def test_01_tts_preserves_laugh_strips_actions_and_chat_keeps_actions(self):
        from audio.tts import TTSThread
        from core.utils.text_cleaner import clean_chat_display_text, clean_voice_text

        tts = TTSThread()
        raw = "Привет! *крепко обнимаю* *смеется* Всё будет хорошо! *целую в щёчку*"
        segments = tts._parse_speech_and_laugh_segments(raw)

        laugh_segments = [seg for seg in segments if seg[0] == "laugh"]
        self.assertGreaterEqual(len(laugh_segments), 1)

        spoken_joined = " ".join(seg[1] for seg in segments if seg[0] != "laugh" and seg[1]).lower()
        self.assertIn("привет", spoken_joined)
        self.assertIn("хорошо", spoken_joined)
        self.assertNotIn("обнимаю", spoken_joined)
        self.assertNotIn("целую", spoken_joined)
        self.assertNotIn("*", spoken_joined)

        giggle_segments = tts._parse_speech_and_laugh_segments("*хихикает* Ну ты даёшь!")
        self.assertTrue(any(seg[0] == "laugh" for seg in giggle_segments))

        self.assertEqual(clean_voice_text("*крепко обнимаю*"), "")

        chat_display = clean_chat_display_text(
            "Привет! *крепко обнимаю* *смеется* *целую в щёчку* [[FOLLOWUP: 20m | тест]]"
        )
        self.assertIn("*крепко обнимаю*", chat_display)
        self.assertIn("*целую в щёчку*", chat_display)
        self.assertNotIn("*смеется*", chat_display)
        self.assertNotIn("FOLLOWUP", chat_display)

    def test_02_extract_and_schedule_followup_tag_and_natural_promises(self):
        from services.proactive_director import extract_and_schedule_followup

        calls = []

        def fake_send(**kwargs):
            calls.append(kwargs)

        cleaned = extract_and_schedule_followup(
            "Хорошо, разбужу тебя! [[FOLLOWUP: 20m | разбудить]]",
            send_event_cb=fake_send,
        )
        self.assertEqual(cleaned, "Хорошо, разбужу тебя!")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["category"], "spark")
        self.assertEqual(calls[0]["source"], "desktop_followup")
        self.assertEqual(calls[0]["payload"], {"text": "разбудить"})
        self.assertEqual(calls[0]["delay_sec"], 1200)

        calls.clear()
        cleaned_nat = extract_and_schedule_followup(
            "Договорились, напишу через полчаса!",
            send_event_cb=fake_send,
        )
        self.assertEqual(cleaned_nat, "Договорились, напишу через полчаса!")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["delay_sec"], 1800)

        calls.clear()
        extract_and_schedule_followup("Проверю через полтора часа.", send_event_cb=fake_send)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["delay_sec"], 5400)

        calls.clear()
        extract_and_schedule_followup("Ок [[FOLLOWUP: 1m | рано]]", send_event_cb=fake_send)
        self.assertEqual(calls[0]["delay_sec"], 120)

        calls.clear()
        extract_and_schedule_followup("Ок [[FOLLOWUP: 24h | поздно]]", send_event_cb=fake_send)
        self.assertEqual(calls[0]["delay_sec"], 43200)

    def test_03_persona_prompt_contains_emojis_actions_and_followup_rule(self):
        from services.persona_provider import PersonaProvider

        with tempfile.TemporaryDirectory() as td:
            provider = PersonaProvider(cache_path=Path(td) / "persona.json")
            prompt = provider.build_system_prompt(
                cfg={"assistant_name": "Акира", "user_name": "Свят", "user_gender": "male"},
                git_author_string="Akira <akira@local>",
                allow_remote=False,
            )
            self.assertIn("*крепко обнимаю*", prompt)
            self.assertIn("[[FOLLOWUP:", prompt)
            self.assertIn("🫂", prompt)


if __name__ == "__main__":
    unittest.main()
