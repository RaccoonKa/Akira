import ast
from pathlib import Path
import tempfile
import tokenize
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services.browser_media_detector import (
    parse_playerctl_lines,
    parse_yandex_browser_window_title,
)
from services.music_trivia import MusicTriviaService, get_active_music_track_info


class TestBrowserMediaDetector(unittest.TestCase):
    def test_01_playerctl_detects_yandex_music_and_ignores_vlc_and_youtube_video(self):
        raw = "\n".join(
            [
                "vlc\tPlaying\tDirector\tInterstellar\t\t",
                "firefox\tPlaying\tMrBeast\t100 Hours Video\t\thttps://www.youtube.com/watch?v=abc123",
                "firefox\tPlaying\tКино\tГруппа крови\tГруппа крови\thttps://music.yandex.ru/album/123",
            ]
        )
        info = parse_playerctl_lines(raw)
        self.assertIsNotNone(info)
        self.assertTrue(info["is_playing"])
        self.assertEqual(info["artist"], "Кино")
        self.assertEqual(info["title"], "Группа крови")
        self.assertEqual(info["source"], "yandex_music")
        self.assertTrue(info["via_browser"])

    def test_02_playerctl_handles_firefox_without_url_and_ignores_paused_when_playing_exists(self):
        raw = "\n".join(
            [
                "chromium\tPaused\tLinkin Park\tNumb\tMeteora\t",
                "firefox\tPlaying\tDaft Punk\tInstant Crush\tRandom Access Memories\t",
            ]
        )
        info = parse_playerctl_lines(raw)
        self.assertIsNotNone(info)
        self.assertTrue(info["is_playing"])
        self.assertEqual(info["artist"], "Daft Punk")
        self.assertEqual(info["title"], "Instant Crush")

    def test_03_windows_yandex_browser_title_parsing_and_boilerplate_rejection(self):
        parsed = parse_yandex_browser_window_title("Кукушка — Кино — Яндекс Музыка — Mozilla Firefox")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], "Кукушка")
        self.assertEqual(parsed["artist"], "Кино")
        self.assertEqual(parsed["source"], "yandex_music")

        self.assertIsNone(
            parse_yandex_browser_window_title("Яндекс Музыка — собираем музыку и подкасты для вас — Mozilla Firefox")
        )
        self.assertIsNone(parse_yandex_browser_window_title("GitHub - RaccoonKa/Akira - Google Chrome"))

    def test_04_music_trivia_falls_back_to_browser_now_playing(self):
        browser_track = {
            "is_playing": True,
            "title": "Звезда по имени Солнце",
            "artist": "Кино",
            "artists": ["Кино"],
            "album": "",
            "source": "yandex_music",
            "via_browser": True,
        }
        with patch("core.system.actions.ym_manager.get_currently_playing", return_value=None), patch(
            "core.system.actions.spotify_manager.get_currently_playing", return_value=None
        ), patch("services.browser_media_detector.get_browser_now_playing", return_value=browser_track):
            info = get_active_music_track_info()
        self.assertIsNotNone(info)
        self.assertEqual(info["title"], "Звезда по имени Солнце")
        self.assertEqual(info["artist"], "Кино")

    def test_05_yandex_editorial_priority_and_wikipedia_fallback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_wiki = MagicMock()
            fake_wiki.fetch_article_full.return_value = (
                "Adele",
                "Adele — британская певица, автор песен и обладательница пятнадцати премий Грэмми, "
                "выпустившая мультиплатиновые студийные альбомы и культовые синглы в жанре соул и поп-музыки.\n"
                "== История создания ==\n"
                "Певица Adele записала балладу Hello для альбома 25 в Лондоне в 2015 году, "
                "а музыкальный клип на этот сингл побил мировой рекорд просмотров за первые сутки.",
            )

            fake_track = SimpleNamespace(
                id="12345",
                title="Hello",
                short_description="",
                artists=[SimpleNamespace(id=777, name="Adele")],
            )
            fake_ym = MagicMock()
            fake_ym.search.return_value = SimpleNamespace(tracks=SimpleNamespace(results=[fake_track]))
            fake_ym.track_supplement.return_value = SimpleNamespace(description="")
            fake_ym.artists_about.return_value = SimpleNamespace(
                description=(
                    "Adele — британская соул-певица, чей альбом 25 стал одним из самых продаваемых "
                    "в истории мировой музыки и принёс ей пять премий Грэмми."
                )
            )

            svc = MusicTriviaService(
                db_path=str(Path(tmpdir) / "trivia_ym.db"),
                wiki_manager=fake_wiki,
                yandex_client=fake_ym,
            )
            reply = svc.get_trivia_for_track(
                {"title": "Hello", "artist": "Adele", "album": "25", "is_playing": True, "source": "yandex_music"},
                is_direct=False,
                cfg={"user_gender": "male"},
            )
            self.assertIsNotNone(reply)
            self.assertIn("Грэмми", reply)
            fake_wiki.fetch_article_full.assert_not_called()

            fake_ym_broken = MagicMock()
            fake_ym_broken.search.side_effect = RuntimeError("network down")
            svc_fb = MusicTriviaService(
                db_path=str(Path(tmpdir) / "trivia_fb.db"),
                wiki_manager=fake_wiki,
                yandex_client=fake_ym_broken,
            )
            reply_fb = svc_fb.get_trivia_for_track(
                {"title": "Hello", "artist": "Adele", "album": "25", "is_playing": True, "source": "yandex_music"},
                is_direct=False,
                cfg={"user_gender": "male"},
            )
            self.assertIsNotNone(reply_fb)
            self.assertIn("рекорд", reply_fb)
            fake_wiki.fetch_article_full.assert_called()

    def test_06_code_cleanliness_audit(self):
        root = Path(__file__).resolve().parents[1]
        marker_todo = "TO" + "DO"
        marker_fixme = "FIX" + "ME"
        marker_block_open = "/" + "*"
        marker_block_close = "*" + "/"
        marker_double_slash = "/" + "/"

        for path in (
            root / "services" / "browser_media_detector.py",
            root / "tests" / "test_browser_media_detector.py",
        ):
            source = path.read_text(encoding="utf-8")
            with path.open("rb") as fh:
                for tok in tokenize.tokenize(fh.readline):
                    self.assertNotEqual(tok.type, tokenize.COMMENT, f"Comment token in {path}:{tok.start}")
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
                stripped = (
                    line.replace("https:" + marker_double_slash, "")
                    .replace("http:" + marker_double_slash, "")
                    .replace("file:" + marker_double_slash, "")
                )
                self.assertNotIn(marker_double_slash, stripped)


if __name__ == "__main__":
    unittest.main()
