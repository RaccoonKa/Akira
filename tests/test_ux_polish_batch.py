import os
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class TestUxPolishBatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_01_whoosh_pauses_effects_and_defers_reply_until_finish(self):
        from PyQt6.QtCore import QEasingCurve, QPoint
        from PyQt6.QtWidgets import QWidget
        from gui.controllers.window_navigator import (
            WHOOSH_DURATION_MS,
            animate_window_to_position,
            handle_whoosh_move_for_main_window,
        )

        class _FakePauseTarget:
            def __init__(self):
                self.calls = []

            def set_transition_paused(self, paused: bool):
                self.calls.append(bool(paused))

        class _FakeMain(QWidget):
            def __init__(self):
                super().__init__()
                self.resize(380, 560)
                self.move(100, 100)
                self.window_mode = "normal"
                self.bg_frame = _FakePauseTarget()
                self.spoken = []
                self.added = []

                class _Hist:
                    def __init__(self, owner):
                        self._owner = owner

                    def add_akira_message(self, text, emotion="neutral"):
                        self._owner.added.append((text, emotion))

                self.chat_history = _Hist(self)

            def speak_reply(self, text, is_whisper=False):
                self.spoken.append((text, is_whisper))

        win = _FakeMain()
        try:
            anim = animate_window_to_position(win, QPoint(500, 120), persist=False)
            self.assertEqual(anim.easingCurve().type(), QEasingCurve.Type.OutCubic)
            self.assertEqual(win.bg_frame.calls, [True])
            anim.setCurrentTime(WHOOSH_DURATION_MS)
            self.app.processEvents()
            self.assertEqual(win.pos(), QPoint(500, 120))
            self.assertEqual(win.bg_frame.calls, [True, False])

            win.bg_frame.calls.clear()
            win.move(20, 20)
            handle_whoosh_move_for_main_window(win, "right")
            self.assertEqual(win.added, [])
            self.assertEqual(win.spoken, [])
            active_anim = getattr(win, "_whoosh_anim", None)
            self.assertIsNotNone(active_anim)
            active_anim.setCurrentTime(WHOOSH_DURATION_MS)
            self.app.processEvents()
            self.assertEqual(len(win.added), 1)
            self.assertEqual(len(win.spoken), 1)
        finally:
            win.close()
            win.deleteLater()
            self.app.processEvents()

    def test_02_settings_author_label_fits_without_overlap_in_both_themes(self):
        from gui.styles import DARK_STYLE, LIGHT_STYLE
        from gui.windows.settings_window import SettingsFrame

        for theme_name, qss in (("dark", DARK_STYLE), ("light", LIGHT_STYLE)):
            frame = SettingsFrame()
            try:
                frame.setStyleSheet(qss)
                frame.setFixedSize(356, 540)
                frame.show()
                self.app.processEvents()

                title_lbl = None
                author_lbl = None
                for lbl in frame.findChildren(type(frame.status_label)):
                    if lbl.objectName() == "SettingsMainTitle":
                        title_lbl = lbl
                    elif lbl.objectName() == "AuthorLabel":
                        author_lbl = lbl

                self.assertIsNotNone(title_lbl, theme_name)
                self.assertIsNotNone(author_lbl, theme_name)
                self.assertEqual(author_lbl.text(), "Created by RaccoonKa")
                self.assertLess(title_lbl.geometry().right(), author_lbl.geometry().left(), theme_name)
                self.assertLessEqual(author_lbl.geometry().right(), frame.width() - 6, theme_name)
                self.assertGreaterEqual(author_lbl.width(), author_lbl.sizeHint().width(), theme_name)
            finally:
                frame.timer.stop()
                frame.close()
                frame.deleteLater()
                self.app.processEvents()

    def test_03_linux_volume_ducker_catches_spotify_track_switch_and_restores_original(self):
        from core.system import volume_ducker_linux as vdl

        class _Vol:
            def __init__(self, v):
                self.value_flat = float(v)

        class _Stream:
            def __init__(self, idx, binary, app_name, vol):
                self.index = idx
                self.proplist = {
                    "application.process.id": "424242",
                    "application.process.binary": binary,
                    "application.name": app_name,
                }
                self.volume = _Vol(vol)

        stream_track1 = _Stream(201, "spotify", "Spotify", 0.85)
        stream_track2 = _Stream(202, "spotify", "Spotify", 0.17)
        active_streams = [stream_track1]

        class _FakePulse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def sink_input_list(self):
                return list(active_streams)

            def volume_set_all_chans(self, stream, vol):
                stream.volume.value_flat = float(vol)

        fake_pulsectl = MagicMock()
        fake_pulsectl.Pulse.return_value = _FakePulse()

        with patch.object(vdl, "_HAS_PULSECTL", True), \
                patch.object(vdl, "pulsectl", fake_pulsectl), \
                patch.object(vdl.VolumeDucker, "WATCH_INTERVAL_SEC", 0.05):
            ducker = vdl.VolumeDucker()
            ducker.duck(0.20)
            time.sleep(0.08)
            self.assertAlmostEqual(stream_track1.volume.value_flat, 0.17, places=2)

            active_streams[:] = [stream_track2]
            stream_track2.volume.value_flat = 0.85
            time.sleep(0.14)
            self.assertAlmostEqual(stream_track2.volume.value_flat, 0.17, places=2)

            stream_track3 = _Stream(203, "spotify", "Spotify", 0.17)
            active_streams[:] = [stream_track3]
            time.sleep(0.14)

            ducker.restore()
            time.sleep(0.08)
            self.assertAlmostEqual(stream_track3.volume.value_flat, 0.85, places=2)

    def test_04_hidden_timers_stopped_and_bg_framerate_capped(self):
        from gui.widgets.chat_widgets import AkiraMicWidget, BackgroundFrame
        from gui.windows.mini_window import AkiraMiniMicWidget

        mic = AkiraMicWidget()
        bg = BackgroundFrame()
        mini_mic = AkiraMiniMicWidget()
        try:
            self.assertFalse(mini_mic.timer.isActive())
            bg.set_framerate(144)
            self.assertGreaterEqual(bg.timer.interval(), 16)
            self.assertEqual(bg._bg_fps, 60)

            mic.hide()
            mic.sound_presence = 0.0
            mic.on_audio_data(0.9, 45.0, True)
            self.assertEqual(mic.sound_presence, 0.0)
        finally:
            mic.timer.stop()
            bg.timer.stop()
            mini_mic.timer.stop()
            mic.close()
            bg.close()
            mini_mic.close()
            self.app.processEvents()

    def test_05_settings_support_card_order_and_contacts(self):
        from gui.styles import DARK_STYLE, LIGHT_STYLE
        from gui.windows.settings_window import SettingsFrame

        opened_urls = []
        for theme_name, qss in (("dark", DARK_STYLE), ("light", LIGHT_STYLE)):
            frame = SettingsFrame()
            try:
                frame.setStyleSheet(qss)
                frame.setFixedSize(356, 540)
                frame.show()
                self.app.processEvents()

                idx_support = frame.cards.index(frame.card_support)
                idx_upd = frame.cards.index(frame.card_upd)
                self.assertEqual(idx_support + 1, idx_upd, theme_name)
                self.assertEqual(frame.lbl_support_vk.text(), "@raccoonkich", theme_name)
                self.assertEqual(frame.lbl_support_tg.text(), "@raccoonka", theme_name)

                frame.card_support.set_expanded(True)
                self.app.processEvents()
                with patch("gui.windows.settings_window.QDesktopServices.openUrl", side_effect=lambda u: opened_urls.append(u.toString()) or True):
                    frame.btn_support_vk.click()
                    frame.btn_support_tg.click()
            finally:
                frame.timer.stop()
                frame.close()
                frame.deleteLater()
                self.app.processEvents()

        self.assertIn("https://vk.com/raccoonkich", opened_urls)
        self.assertIn("https://t.me/raccoonka", opened_urls)

    def test_06_instant_early_wake_word_for_aki_akira_akirochka(self):
        import numpy as np
        from audio.stt import STTThread
        from services.silero_vad import SileroVAD, VAD_CHUNK_SAMPLES

        stt = STTThread()
        wake_hits = []
        listen_states = []
        stt.wake_word_detected.connect(lambda: wake_hits.append(True))
        stt.listening_state_changed.connect(lambda state: listen_states.append(bool(state)))

        for phrase in ("Аки", "Акира", "Акирочка", "акирочку"):
            vad = SileroVAD.__new__(SileroVAD)
            vad._speech_chunks = [np.zeros(VAD_CHUNK_SAMPLES, dtype=np.float32) for _ in range(18)]
            vad._pre_roll_count = 12
            vad._in_speech = True
            vad._silence_chunks = 4
            vad._idle_chunks = 0
            vad.reset = MagicMock()

            trimmed = vad.get_early_wake_audio(max_pre_roll_chunks=4)
            self.assertEqual(trimmed.size, 10 * VAD_CHUNK_SAMPLES)

            fake_rec = MagicMock()
            fake_rec.transcribe.return_value = phrase
            with patch("audio.stt.ym_manager.duck") as mock_duck:
                woke, ts = stt._try_early_wake_word(vad, fake_rec)
                self.assertTrue(woke, phrase)
                self.assertGreater(ts, 0.0, phrase)
                vad.reset.assert_called_once()
                mock_duck.assert_called_once()

        self.assertEqual(len(wake_hits), 4)
        self.assertEqual(listen_states, [True, True, True, True])

        vad_cmd = SileroVAD.__new__(SileroVAD)
        vad_cmd._speech_chunks = [np.zeros(VAD_CHUNK_SAMPLES, dtype=np.float32) for _ in range(18)]
        vad_cmd._pre_roll_count = 10
        vad_cmd.reset = MagicMock()
        fake_rec_cmd = MagicMock()
        fake_rec_cmd.transcribe.return_value = "Акира поставь таймер"
        woke_cmd, _ = stt._try_early_wake_word(vad_cmd, fake_rec_cmd)
        self.assertFalse(woke_cmd)
        vad_cmd.reset.assert_not_called()


if __name__ == "__main__":
    unittest.main()
