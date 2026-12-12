import os
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path


class TestStage24ContextWindowAndEmpathy(unittest.TestCase):
    def test_01_zero_comments_in_stage24_files(self):
        repo_root = Path(__file__).resolve().parents[1]
        targets = [
            repo_root / "tests" / "test_stage24_context_window_and_empathy.py",
        ]
        for path in targets:
            with tokenize.open(path) as fh:
                comments = [
                    (tok.start[0], tok.string)
                    for tok in tokenize.generate_tokens(fh.readline)
                    if tok.type == tokenize.COMMENT
                ]
            self.assertEqual(comments, [], f"Forbidden comments in {path}: {comments}")

    def test_02_history_window_60_messages_and_28k_char_trimming(self):
        from core.nlp.generative.llm_provider import LLMProvider

        llm = LLMProvider()
        self.assertEqual(llm.max_history, 60)
        self.assertEqual(llm.max_compact_history, 60)
        self.assertEqual(llm.max_history_chars, 28000)

        short_msgs = [
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg-{i}"}
            for i in range(75)
        ]
        trimmed_60 = LLMProvider.trim_messages_by_window(short_msgs, max_messages=60, max_chars=28000)
        self.assertEqual(len(trimmed_60), 60)
        self.assertEqual(trimmed_60[0]["content"], "msg-15")
        self.assertEqual(trimmed_60[-1]["content"], "msg-74")

        heavy_msgs = [
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"{i:02d}-" + ("x" * 1197)}
            for i in range(50)
        ]
        trimmed_chars = LLMProvider.trim_messages_by_window(
            heavy_msgs,
            max_messages=60,
            max_chars=28000,
            min_guaranteed=12,
        )
        self.assertGreaterEqual(len(trimmed_chars), 12)
        self.assertLess(len(trimmed_chars), 50)
        self.assertLessEqual(sum(len(m["content"]) for m in trimmed_chars), 28000)
        self.assertEqual(trimmed_chars[-1]["content"], heavy_msgs[-1]["content"])

        giant_msgs = [
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"g{i}-" + ("y" * 4000)}
            for i in range(20)
        ]
        trimmed_min = LLMProvider.trim_messages_by_window(
            giant_msgs,
            max_messages=60,
            max_chars=28000,
            min_guaranteed=12,
        )
        self.assertEqual(len(trimmed_min), 12)
        self.assertEqual(trimmed_min[0]["content"], giant_msgs[8]["content"])
        self.assertEqual(trimmed_min[-1]["content"], giant_msgs[-1]["content"])

    def test_03_cloud_sync_pull_and_replace_keep_60_messages(self):
        from core.nlp.generative.llm_provider import LLMProvider

        llm = LLMProvider()
        incoming = [
            {
                "id": i + 1,
                "role": "user" if i % 2 == 0 else "assistant",
                "content": f"cloud-{i + 1}",
                "created_at": 1700000000 + i,
            }
            for i in range(70)
        ]
        added = llm.merge_cloud_history(incoming, extract_facts=False)
        self.assertEqual(added, 70)
        self.assertEqual(len(llm.history), 60)
        self.assertEqual(len(llm.compact_history), 60)

        snap = llm.export_compact_snapshot()
        self.assertEqual(len(snap), 60)
        self.assertEqual(snap[0]["content"], "cloud-11")
        self.assertEqual(snap[-1]["content"], "cloud-70")

        replaced = llm.replace_synced_context(incoming)
        self.assertEqual(replaced, 60)
        self.assertEqual(len(llm.history), 60)
        self.assertEqual(llm.history[0]["content"], "cloud-11")
        self.assertEqual(llm.history[-1]["content"], "cloud-70")

    def test_04_tts_strips_warm_comfort_actions_and_keeps_chat_display(self):
        from audio.tts import TTSThread
        from core.utils.text_cleaner import clean_chat_display_text, clean_voice_text

        tts = TTSThread()
        raw = (
            "*крепко обнимаю* Побудь просто рядом. *глажу по голове* "
            "*накрываю тёплым пледом* Сделай глоток тёплого чая."
        )
        segments = tts._parse_speech_and_laugh_segments(raw)
        spoken = " ".join(seg[1] for seg in segments if seg[0] != "laugh" and seg[1]).lower()
        self.assertIn("побудь просто рядом", spoken)
        self.assertIn("глоток тёплого чая", spoken)
        self.assertNotIn("пледом", spoken)
        self.assertNotIn("глажу", spoken)
        self.assertNotIn("обнимаю", spoken)
        self.assertNotIn("*", spoken)

        self.assertEqual(clean_voice_text("*накрываю тёплым пледом*"), "")
        self.assertEqual(clean_voice_text("*глажу по голове*"), "")

        display = clean_chat_display_text(raw)
        self.assertIn("*накрываю тёплым пледом*", display)
        self.assertIn("*глажу по голове*", display)
        self.assertIn("*крепко обнимаю*", display)

    def test_05_persona_and_manifesto_have_warm_harbor_and_tg_dialog_notice(self):
        from PyQt6.QtWidgets import QApplication
        from services.persona_provider import PersonaProvider
        from gui.dialogs.telegram_pair_dialog import TelegramPairDialog

        with tempfile.TemporaryDirectory() as td:
            provider = PersonaProvider(cache_path=Path(td) / "persona.json")
            prompt = provider.build_system_prompt(
                cfg={"assistant_name": "Акира", "user_name": "Свят", "user_gender": "male"},
                git_author_string="Akira <akira@local>",
                allow_remote=False,
            )
            self.assertIn("РЕЖИМ ТЁПЛОЙ ГАВАНИ", prompt)
            self.assertIn("токсичного позитива", prompt)
            self.assertIn("*накрываю тёплым пледом*", prompt)

        repo_root = Path(__file__).resolve().parents[1]
        tpl_text = (repo_root / "assets" / "akira_manifesto.template.md").read_text(encoding="utf-8")
        self.assertIn("Раздел 25", tpl_text)
        self.assertIn("Режим тёплой гавани", tpl_text)

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication(sys.argv)
        dlg = TelegramPairDialog("Arial", theme="dark")
        try:
            self.assertTrue(hasattr(dlg, "approval_notice_lbl"))
            notice_text = dlg.approval_notice_lbl.text().lower()
            self.assertIn("одобрения", notice_text)
            self.assertIn("вручную", notice_text)
        finally:
            dlg.reject()
            dlg.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
