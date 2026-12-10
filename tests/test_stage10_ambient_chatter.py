import io
import os
import sys
import time
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage10AmbientChatter(unittest.TestCase):
    def test_01_no_hash_comments_in_ambient_chatter_module(self):
        src = (ROOT_DIR / "services" / "ambient_chatter.py").read_text(encoding="utf-8")
        tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
        comments = [tok for tok in tokens if tok.type == tokenize.COMMENT]
        self.assertEqual(comments, [])

    def test_02_select_model_priority_kasumi_over_hikari(self):
        from services.ambient_chatter import select_ambient_model_slot

        self.assertEqual(select_ambient_model_slot(has_giga=True, has_routerai=False), "hikari")
        self.assertEqual(select_ambient_model_slot(has_giga=False, has_routerai=True), "kasumi")
        self.assertEqual(select_ambient_model_slot(has_giga=True, has_routerai=True), "kasumi")
        self.assertIsNone(select_ambient_model_slot(has_giga=False, has_routerai=False))

    def test_03_generate_phrase_uses_kasumi_when_routerai_connected_and_hikari_fallback(self):
        from services.ambient_chatter import AmbientChatterGenerator

        class _FakeLLM:
            def __init__(self, giga: bool, routerai: bool):
                self._giga = giga
                self._routerai = routerai
                self.used = []

            def get_key_status(self):
                return self._giga, self._routerai

            def _init_routerai(self):
                return self._routerai, ""

            def _init_gigachat(self):
                return self._giga, ""

            def _ask_routerai_slot(self, slot, messages):
                self.used.append(("routerai", slot, messages))
                return "**Знаешь ли ты**, что спутники мерцают?", "deepseek/deepseek-v4.1-flash"

            def _ask_gigachat(self, messages):
                self.used.append(("gigachat", "hikari", messages))
                return "Как проходит твой день?"

            @staticmethod
            def _is_system_prompt_leak(_txt):
                return False

            @staticmethod
            def _is_unexpected_english_reply(_txt, _u):
                return False

        with patch("services.ambient_chatter.load_config", return_value={"user_name": "Свят", "is_developer": True}):
            llm_both = _FakeLLM(giga=True, routerai=True)
            res = AmbientChatterGenerator.generate_phrase(llm_both, activity_summary="IDE: Python", recent_phrases=["Старая шутка"])
            self.assertIsNotNone(res)
            self.assertEqual(res[0], "Знаешь ли ты, что спутники мерцают?")
            self.assertEqual(llm_both.used[0][0], "routerai")
            self.assertEqual(llm_both.used[0][1], "kasumi")
            self.assertIn("Старая шутка", llm_both.used[0][2][0]["content"])

            llm_only_giga = _FakeLLM(giga=True, routerai=False)
            res2 = AmbientChatterGenerator.generate_phrase(llm_only_giga)
            self.assertEqual(res2[0], "Как проходит твой день?")
            self.assertEqual(llm_only_giga.used[0][0], "gigachat")

    def test_04_main_window_chatter_button_persistence_and_silence_gates(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from gui.windows.chat_window import MainWindow

        app = QApplication.instance() or QApplication(sys.argv)
        w = MainWindow({"is_ambient_chatter_enabled": True, "theme": "dark"})
        try:
            self.assertFalse(hasattr(w, "chatter_btn"))
            self.assertTrue(hasattr(w, "toolbar_toggle_btn"))
            self.assertTrue(w.is_ambient_chatter_enabled)

            w.ui_revealed = True
            w._last_user_interaction_ts = time.time() - 400
            with patch.object(w, "_is_media_actively_playing", return_value=False), \
                    patch.object(w, "_is_holiday_song_active", return_value=False):
                self.assertTrue(w._can_trigger_ambient_chatter())

                w.is_game_mode = True
                self.assertFalse(w._can_trigger_ambient_chatter())
                w.is_game_mode = False

                w.is_muted = True
                self.assertFalse(w._can_trigger_ambient_chatter())
                w.is_muted = False

            with patch.object(w, "_is_media_actively_playing", return_value=True):
                self.assertFalse(w._can_trigger_ambient_chatter())

            saved = {}
            with patch("gui.windows.chat_window.load_config", return_value={"is_ambient_chatter_enabled": True}), \
                    patch("gui.windows.chat_window.save_config", side_effect=lambda c: saved.update(c)):
                w.toggle_ambient_chatter()
                self.assertFalse(w.is_ambient_chatter_enabled)
                self.assertFalse(saved["is_ambient_chatter_enabled"])
                self.assertFalse(w._can_trigger_ambient_chatter())
        finally:
            w.shutdown()
            w.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
