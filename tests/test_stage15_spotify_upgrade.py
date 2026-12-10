import io
import os
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage15SpotifyUpgrade(unittest.TestCase):
    def test_01_no_hash_comments_in_spotify_modules(self):
        for rel in (
            "services/spotify/spotify_manager.py",
            "gui/dialogs/spotify_auth_dialog.py",
            "tests/test_stage15_spotify_upgrade.py",
        ):
            src = (ROOT_DIR / rel).read_text(encoding="utf-8")
            comments = [
                t for t in tokenize.generate_tokens(io.StringIO(src).readline)
                if t.type == tokenize.COMMENT
            ]
            self.assertEqual(comments, [], f"Found comments in {rel}: {comments}")

    def test_02_client_id_validation_error_formatting_and_disconnect(self):
        from services.spotify.spotify_manager import SPOTIFY_REDIRECT_URI, SpotifyManager

        ok, msg = SpotifyManager.validate_client_id("")
        self.assertFalse(ok)
        self.assertIn("Client ID", msg)

        ok, msg = SpotifyManager.validate_client_id("bad id with spaces")
        self.assertFalse(ok)

        ok, msg = SpotifyManager.validate_client_id("12345")
        self.assertFalse(ok)

        ok, msg = SpotifyManager.validate_client_id("a1b2c3d4e5f60718293a4b5c6d7e8f90")
        self.assertTrue(ok)
        self.assertEqual(msg, "")

        self.assertIn(SPOTIFY_REDIRECT_URI, SpotifyManager.format_auth_error("INVALID_CLIENT: Invalid redirect_uri"))
        self.assertIn("Client ID", SpotifyManager.format_auth_error("INVALID_CLIENT: Invalid client"))

        class _FakeExc(Exception):
            http_status = 403

        self.assertIn("Premium", SpotifyManager._format_api_error(_FakeExc("PREMIUM_REQUIRED")))

        with tempfile.TemporaryDirectory(prefix="akira_sp_disc_") as tmp:
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir(parents=True)
            cache_file = cache_dir / ".spotify_cache"
            cache_file.write_text('{"access_token": "tok"}', encoding="utf-8")

            with patch("services.spotify.spotify_manager.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))):
                mgr = SpotifyManager()
                mgr.sp = object()
                mgr.device_id = "dev-1"
                mgr._cached_profile_name = "Svyat"
                mgr.disconnect()
                self.assertFalse(cache_file.exists())
                self.assertIsNone(mgr.sp)
                self.assertIsNone(mgr.device_id)
                self.assertEqual(mgr._cached_profile_name, "")

    def test_03_spotify_connect_devices_playlists_wave_fallback_and_controls(self):
        from services.spotify.spotify_manager import SpotifyManager

        mgr = SpotifyManager()
        sp = MagicMock()
        sp.devices.return_value = {
            "devices": [
                {"id": "dev-phone", "name": "Pixel 9", "type": "Smartphone", "is_active": True},
                {"id": "dev-pc", "name": "Linux Mint Desktop", "type": "Computer", "is_active": False},
            ]
        }
        sp.current_user_playlists.return_value = {
            "items": [
                {"name": "Ночной Код", "uri": "spotify:playlist:nightcode"},
                {"name": "Тренировка", "uri": "spotify:playlist:gym"},
            ]
        }
        sp.search.return_value = {
            "tracks": {
                "items": [
                    {
                        "name": "Nightcall",
                        "uri": "spotify:track:nightcall",
                        "artists": [{"name": "Kavinsky"}],
                    }
                ]
            },
            "albums": {
                "items": [
                    {
                        "name": "OutRun",
                        "uri": "spotify:album:outrun",
                        "artists": [{"name": "Kavinsky"}],
                    }
                ]
            },
        }
        sp.current_user_saved_tracks.return_value = {
            "items": [
                {"track": {"id": "t1", "uri": "spotify:track:t1"}},
                {"track": {"id": "t2", "uri": "spotify:track:t2"}},
            ]
        }
        sp.recommendations.side_effect = RuntimeError("404 deprecated")
        sp.current_user_top_tracks.return_value = {
            "items": [{"uri": "spotify:track:top1"}]
        }
        sp.current_playback.return_value = {
            "is_playing": True,
            "progress_ms": 65000,
            "device": {"name": "Pixel 9"},
            "item": {
                "name": "Nightcall",
                "duration_ms": 258000,
                "artists": [{"name": "Kavinsky"}],
                "album": {"name": "Drive"},
            },
        }

        mgr.sp = sp
        with patch.object(mgr, "_load_client_id", return_value="a1b2c3d4e5f60718293a4b5c6d7e8f90"), \
                patch.object(mgr, "_is_spotify_installed", return_value=None):
            res_play = mgr.play_query("Kavinsky Nightcall")
            self.assertIn("Nightcall", res_play)
            self.assertIn("Kavinsky", res_play)
            sp.start_playback.assert_called_with(device_id="dev-phone", uris=["spotify:track:nightcall"])

            res_pl = mgr.play_playlist("ночной код")
            self.assertIn("Ночной Код", res_pl)
            sp.start_playback.assert_called_with(device_id="dev-phone", context_uri="spotify:playlist:nightcode")

            res_alb = mgr.play_album("OutRun")
            self.assertIn("OutRun", res_alb)
            sp.start_playback.assert_called_with(device_id="dev-phone", context_uri="spotify:album:outrun")

            res_wave = mgr.play_my_wave()
            self.assertIn("волну", res_wave)

            res_q = mgr.add_to_queue("Nightcall")
            self.assertIn("очередь", res_q)
            sp.add_to_queue.assert_called_with("spotify:track:nightcall", device_id="dev-phone")

            self.assertIn("включено", mgr.set_shuffle(True))
            sp.shuffle.assert_called_with(True, device_id="dev-phone")

            self.assertIn("повтор", mgr.set_repeat("track"))
            sp.repeat.assert_called_with("track", device_id="dev-phone")

            res_seek = mgr.seek_position(delta_ms=30000)
            self.assertIn("1:35", res_seek)
            sp.seek_track.assert_called_with(95000, device_id="dev-phone")

            self.assertIn("45%", mgr.set_volume(45))
            sp.volume.assert_called_with(45, device_id="dev-phone")

            dev_txt = mgr.get_devices_text()
            self.assertIn("Pixel 9", dev_txt)
            self.assertIn("Linux Mint Desktop", dev_txt)

            tr_txt = mgr.transfer_playback_to("компьютер")
            self.assertIn("Linux Mint Desktop", tr_txt)
            sp.transfer_playback.assert_called_with(device_id="dev-pc", force_play=True)

            now_txt = mgr.get_currently_playing_text()
            self.assertIn("Nightcall", now_txt)
            self.assertIn("Kavinsky", now_txt)
            self.assertIn("1:05 / 4:18", now_txt)

    def test_04_local_mpris_fallback_when_api_not_authenticated(self):
        from services.spotify.spotify_manager import SpotifyManager

        mgr = SpotifyManager()
        with patch.object(mgr, "_init_client", return_value=False), \
                patch.object(mgr, "_local_media_control", return_value=True) as mock_ctrl, \
                patch.object(
                    mgr,
                    "_local_now_playing",
                    return_value={
                        "title": "Resonance",
                        "artist": "HOME",
                        "album": "Odyssey",
                        "is_playing": True,
                        "progress_ms": 0,
                        "duration_ms": 0,
                        "device": "Локальный Spotify",
                        "source": "mpris",
                    },
                ):
            mgr.toggle_pause()
            mock_ctrl.assert_called_with("play_pause")
            mgr.next_track()
            mock_ctrl.assert_called_with("next")
            now_txt = mgr.get_currently_playing_text()
            self.assertIn("Resonance", now_txt)
            self.assertIn("HOME", now_txt)

    def test_05_command_parser_spotify_intents_and_llm_mood_playback(self):
        from core.nlp.parser.command_parser import CommandParser
        from core.system.actions import SystemActions, spotify_manager

        parser = CommandParser.__new__(CommandParser)
        self.assertEqual(parser._check_rules("что сейчас играет"), "spotify_now_playing")
        self.assertEqual(parser._check_rules("поставь следующим kavinsky nightcall"), "spotify_add_to_queue")
        self.assertEqual(parser._check_rules("перемотай на 30 секунд вперёд"), "spotify_seek")
        self.assertEqual(parser._check_rules("перемешай треки"), "spotify_shuffle")
        self.assertEqual(parser._check_rules("поставь трек на повтор"), "spotify_repeat")
        self.assertEqual(parser._check_rules("громкость спотифая 40"), "spotify_volume")
        self.assertEqual(parser._check_rules("какие устройства в спотифае доступны"), "spotify_devices")
        self.assertEqual(parser._check_rules("переключи музыку на телефон"), "spotify_devices")
        self.assertEqual(parser._check_rules("расскажи про этот трек"), "spotify_music_trivia")

        class _FakeLLM:
            def ask(self, prompt, **_kw):
                return '["HOME - Resonance", "Kavinsky - Nightcall"]'

        with patch.object(spotify_manager, "play_track_list", return_value="Собрала подборку в Spotify") as mock_list, \
                patch.object(spotify_manager, "get_prompt_context", return_value=""):
            out = SystemActions.play_spotify("включи что-нибудь под ночной код в спотифае", llm=_FakeLLM())
            self.assertEqual(out, "Собрала подборку в Spotify")
            mock_list.assert_called_once()
            tracks_arg = mock_list.call_args[0][0]
            self.assertEqual(tracks_arg, ["HOME - Resonance", "Kavinsky - Nightcall"])

    def test_06_auth_dialog_and_settings_disconnect_ui(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QMainWindow
        from gui.dialogs.spotify_auth_dialog import SpotifyAuthDialog
        from gui.windows.settings_window import SettingsFrame
        from services.spotify.spotify_manager import SPOTIFY_REDIRECT_URI

        app = QApplication.instance() or QApplication(sys.argv)
        with patch("gui.dialogs.spotify_auth_dialog.load_config", return_value={"theme": "dark", "api_keys": {}}):
            dlg = SpotifyAuthDialog(theme="dark")
            try:
                self.assertEqual(dlg.uri_display.text(), SPOTIFY_REDIRECT_URI)
                dlg._copy_redirect_uri()
                self.assertEqual(dlg.copy_uri_btn.text(), "СКОПИРОВАНО ✓")
                dlg.client_id_input.setText("invalid")
                dlg._on_auth_clicked()
                self.assertIn("32", dlg.status_lbl.text())
            finally:
                dlg.close()
                dlg.deleteLater()

        host = QMainWindow()
        panel = SettingsFrame(host)
        try:
            with patch.object(panel.spotify_manager, "is_authenticated", return_value=True), \
                    patch.object(panel.spotify_manager, "get_profile_display_name", return_value="RaccoonKa"):
                panel._update_spotify_status_ui()
                self.assertIn("RaccoonKa", panel.lbl_spotify_status.text())
                self.assertFalse(panel.btn_spotify_disconnect.isHidden())

            with patch.object(panel.spotify_manager, "disconnect") as mock_disc, \
                    patch.object(panel.spotify_manager, "is_authenticated", return_value=False), \
                    patch.object(panel, "auto_save"):
                panel._disconnect_spotify()
                mock_disc.assert_called_once()
                self.assertTrue(panel.btn_spotify_disconnect.isHidden())
                self.assertEqual(panel.lbl_spotify_status.text(), "НЕ ПРИВЯЗАН")
        finally:
            panel.deleteLater()
            host.deleteLater()
            app.processEvents()

    def test_07_auth_worker_cancel_does_not_freeze_and_is_authenticated_offline(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import json
        import time
        from PyQt6.QtWidgets import QApplication
        from gui.dialogs.spotify_auth_dialog import SpotifyAuthDialog
        from services.spotify.spotify_manager import SpotifyManager

        app = QApplication.instance() or QApplication(sys.argv)
        with tempfile.TemporaryDirectory(prefix="akira_sp_freeze_") as tmp:
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir(parents=True)
            cache_file = cache_dir / ".spotify_cache"
            cache_file.write_text(
                json.dumps({"access_token": "old", "refresh_token": "ref", "expires_at": 1}),
                encoding="utf-8",
            )
            cfg = {"theme": "dark", "api_keys": {"spotify_client_id": "a" * 32}}

            with patch("services.spotify.spotify_manager.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("services.spotify.spotify_manager.load_config", return_value=cfg), \
                    patch("spotipy.oauth2.SpotifyPKCE.refresh_access_token", side_effect=AssertionError("Network call in is_authenticated")):
                mgr = SpotifyManager()
                self.assertTrue(mgr.is_authenticated())

            with patch("gui.dialogs.spotify_auth_dialog.load_config", return_value=cfg), \
                    patch("gui.dialogs.spotify_auth_dialog.save_config"), \
                    patch("gui.dialogs.spotify_auth_dialog.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("services.spotify.spotify_manager.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("gui.dialogs.spotify_auth_dialog.webbrowser.open"):
                dlg = SpotifyAuthDialog(theme="dark")
                try:
                    dlg.client_id_input.setText("b" * 32)
                    dlg._on_auth_clicked()
                    self.assertFalse(cache_file.exists())
                    time.sleep(0.15)
                    t0 = time.monotonic()
                    dlg.reject()
                    elapsed = time.monotonic() - t0
                    self.assertLess(elapsed, 2.0)
                    self.assertIsNone(dlg.worker)
                finally:
                    dlg.deleteLater()
                    app.processEvents()

    def test_08_init_client_real_pkce_and_tts_pronunciation(self):
        import json
        import time
        from audio.tts import TTSThread
        from services.spotify.spotify_manager import SPOTIFY_SCOPES, SpotifyManager

        with tempfile.TemporaryDirectory(prefix="akira_sp_init_") as tmp:
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir(parents=True)
            cache_file = cache_dir / ".spotify_cache"
            cache_file.write_text(
                json.dumps({
                    "access_token": "tok_live_123",
                    "refresh_token": "ref_live_123",
                    "expires_at": int(time.time()) + 3600,
                    "scope": SPOTIFY_SCOPES,
                    "token_type": "Bearer",
                }),
                encoding="utf-8",
            )
            cfg = {"api_keys": {"spotify_client_id": "a" * 32}}
            with patch("services.spotify.spotify_manager.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("services.spotify.spotify_manager.load_config", return_value=cfg):
                mgr = SpotifyManager()
                self.assertTrue(mgr._init_client())
                self.assertIsNotNone(mgr.sp)

        tts_probe = TTSThread.__new__(TTSThread)
        cleaned = tts_probe._clean_text_for_tts("Подключи Spotify в настройках Акиры.")
        self.assertIn("спотифа\u0301й", cleaned)
        self.assertIn("настрро\u0301йках", cleaned)
        self.assertIn("плей", tts_probe._clean_text_for_tts("Нажми play один раз."))

    def test_09_local_uri_fallback_when_connect_devices_empty(self):
        from services.spotify.spotify_manager import SpotifyManager

        mgr = SpotifyManager()
        sp = MagicMock()
        sp.devices.return_value = {"devices": []}
        sp.search.return_value = {
            "tracks": {
                "items": [
                    {
                        "name": "Цунами",
                        "uri": "spotify:track:tsunami123",
                        "artists": [{"name": "Нюша"}],
                    }
                ]
            }
        }
        mgr.sp = sp
        opened_uris = []

        with patch.object(mgr, "_load_client_id", return_value="a" * 32), \
                patch.object(mgr, "_init_client", return_value=True), \
                patch.object(mgr, "_is_local_spotify_reachable", return_value=True), \
                patch.object(mgr, "_local_media_control", return_value=True), \
                patch.object(mgr, "_local_open_uri", side_effect=lambda uri: opened_uris.append(uri) or True), \
                patch("services.spotify.spotify_manager.time.sleep"):
            res = mgr.play_query("Нюша Цунами")

        self.assertIn("Цунами", res)
        self.assertEqual(opened_uris, ["spotify:track:tsunami123"])
        sp.start_playback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
