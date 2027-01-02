import ast
from pathlib import Path
import tokenize
import unittest
from unittest.mock import MagicMock

from services.cinema_voice_control import (
    CinemaVoiceController,
    parse_cinema_command,
)


class TestCinemaVoiceControl(unittest.TestCase):
    def test_01_parse_commands_and_reject_movie_dialogue(self):
        self.assertEqual(parse_cinema_command("Пауза!"), ("pause", {}))
        self.assertEqual(parse_cinema_command("поставь на паузу"), ("pause", {}))
        self.assertEqual(parse_cinema_command("Дальше"), ("resume", {}))
        self.assertEqual(parse_cinema_command("что он сказал?"), ("seek", {"direction": "backward", "seconds": 10}))
        self.assertEqual(parse_cinema_command("пропусти заставку"), ("seek", {"direction": "forward", "seconds": 85}))
        self.assertEqual(parse_cinema_command("назад на 2 минуты"), ("seek", {"direction": "backward", "seconds": 120}))
        self.assertEqual(parse_cinema_command("вперёд на полминуты"), ("seek", {"direction": "forward", "seconds": 30}))
        self.assertEqual(parse_cinema_command("перемотай вперед на 45 секунд"), ("seek", {"direction": "forward", "seconds": 45}))
        self.assertEqual(parse_cinema_command("тише"), ("volume", {"delta": -10}))
        self.assertEqual(parse_cinema_command("чуть громче"), ("volume", {"delta": 5}))
        self.assertEqual(parse_cinema_command("смени озвучку"), ("audio_track", {}))
        self.assertEqual(parse_cinema_command("выключи субтитры"), ("subtitles", {}))
        self.assertEqual(parse_cinema_command("обычная скорость"), ("speed_normal", {}))
        self.assertEqual(parse_cinema_command("следующая серия"), ("next_episode", {}))
        self.assertEqual(parse_cinema_command("закрой фильм"), ("stop", {}))

        self.assertIsNone(parse_cinema_command("Я хочу сделать паузу в наших отношениях навсегда"))
        self.assertIsNone(parse_cinema_command("Он пошёл вперёд по тёмному коридору"))
        self.assertIsNone(parse_cinema_command(""))

    def test_02_controller_works_without_voice_id_and_respects_toggle_and_vlc_state(self):
        ctrl = CinemaVoiceController(playing_cache_ttl_sec=0.0)
        fake_player = MagicMock()
        fake_player.is_playing.return_value = True
        fake_audio = MagicMock()

        ok_pause = ctrl.try_handle_phrase(
            "пауза",
            cfg={"cinema_voice_control": True},
            player=fake_player,
            audio_ctrl=fake_audio,
            speaker_verifier=None,
            blocking=True,
            force_refresh=True,
        )
        self.assertTrue(ok_pause)
        fake_player.pause.assert_called_once()

        ok_vol = ctrl.try_handle_phrase(
            "тише",
            cfg={"cinema_voice_control": True},
            player=fake_player,
            audio_ctrl=fake_audio,
            speaker_verifier=None,
            blocking=True,
            force_refresh=True,
        )
        self.assertTrue(ok_vol)
        fake_audio.volume_down.assert_called_once_with(10)

        ok_disabled = ctrl.try_handle_phrase(
            "дальше",
            cfg={"cinema_voice_control": False},
            player=fake_player,
            audio_ctrl=fake_audio,
            blocking=True,
            force_refresh=True,
        )
        self.assertFalse(ok_disabled)
        fake_player.resume.assert_not_called()

        fake_player.is_playing.return_value = False
        ok_inactive = ctrl.try_handle_phrase(
            "дальше",
            cfg={"cinema_voice_control": True},
            player=fake_player,
            audio_ctrl=fake_audio,
            blocking=True,
            force_refresh=True,
        )
        self.assertFalse(ok_inactive)
        fake_player.resume.assert_not_called()

    def test_03_optional_voice_id_respected_only_when_enrolled(self):
        ctrl = CinemaVoiceController(playing_cache_ttl_sec=0.0)
        fake_player = MagicMock()
        fake_player.is_playing.return_value = True

        verifier_off = MagicMock()
        verifier_off.is_enrolled.return_value = False
        self.assertTrue(
            ctrl.try_handle_phrase(
                "пауза",
                b"pcm",
                cfg={"cinema_voice_control": True},
                player=fake_player,
                speaker_verifier=verifier_off,
                blocking=True,
                force_refresh=True,
            )
        )
        verifier_off.verify.assert_not_called()

        verifier_on = MagicMock()
        verifier_on.is_enrolled.return_value = True
        verifier_on.verify.return_value = (False, "Stranger", 0.2, False)
        self.assertFalse(
            ctrl.try_handle_phrase(
                "дальше",
                b"pcm",
                cfg={"cinema_voice_control": True},
                player=fake_player,
                speaker_verifier=verifier_on,
                blocking=True,
                force_refresh=True,
            )
        )
        fake_player.resume.assert_not_called()

        verifier_on.verify.return_value = (True, "Owner", 0.92, True)
        self.assertTrue(
            ctrl.try_handle_phrase(
                "на весь экран",
                b"pcm",
                cfg={"cinema_voice_control": True},
                player=fake_player,
                speaker_verifier=verifier_on,
                blocking=True,
                force_refresh=True,
            )
        )
        fake_player.toggle_fullscreen.assert_called_once()

    def test_04_code_cleanliness_audit(self):
        root = Path(__file__).resolve().parents[1]
        marker_todo = "TO" + "DO"
        marker_fixme = "FIX" + "ME"
        marker_block_open = "/" + "*"
        marker_block_close = "*" + "/"
        marker_double_slash = "/" + "/"

        for path in (
            root / "services" / "cinema_voice_control.py",
            root / "tests" / "test_cinema_voice_control.py",
        ):
            source = path.read_text(encoding="utf-8")
            with path.open("rb") as fh:
                for tok in tokenize.tokenize(fh.readline):
                    self.assertNotEqual(tok.type, tokenize.COMMENT, f"Comment token found in {path}:{tok.start}")
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]:
                        self.assertNotIsInstance(default, (ast.List, ast.Dict, ast.Set))
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotEqual(node.func.id, "print")
            for line in source.splitlines():
                self.assertNotIn(marker_todo, line)
                self.assertNotIn(marker_fixme, line)
                self.assertNotIn(marker_block_open, line)
                self.assertNotIn(marker_block_close, line)
                stripped = line.replace("https:" + marker_double_slash, "").replace("http:" + marker_double_slash, "")
                self.assertNotIn(marker_double_slash, stripped)


if __name__ == "__main__":
    unittest.main()
