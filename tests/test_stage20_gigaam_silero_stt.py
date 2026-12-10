import datetime
import io
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent


def _find_comments(path: Path) -> list[tuple[int, str]]:
    found = []
    source = path.read_text(encoding="utf-8")
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            found.append((tok.start[0], tok.string))
    return found


class TestStage20GigaAMSileroSTT(unittest.TestCase):
    def test_01_zero_comments_and_no_vosk_leftovers(self):
        for rel in (
            "services/silero_vad.py",
            "services/gigaam_stt.py",
            "audio/stt.py",
            "core/system/listener.py",
        ):
            comments = _find_comments(ROOT_DIR / rel)
            self.assertEqual(comments, [], f"Unexpected comments in {rel}: {comments}")

        for rel in (
            "audio/stt.py",
            "core/system/listener.py",
            "gui/dialogs/voice_enrollment_dialog.py",
            "requirements.txt",
            "build_project/build_common.py",
        ):
            text = (ROOT_DIR / rel).read_text(encoding="utf-8").lower()
            self.assertNotIn("vosk", text, f"Unexpected vosk reference in {rel}")

        self.assertFalse((ROOT_DIR / "optimized_models" / "model_vosk").exists())

        for rel in ("services/silero_vad.py", "services/gigaam_stt.py"):
            text = (ROOT_DIR / rel).read_text(encoding="utf-8")
            self.assertNotIn("import torch", text)
            self.assertNotIn("import torchaudio", text)
            self.assertNotIn("import librosa", text)

    def test_02_real_silero_vad_session_and_thresholds(self):
        from services.silero_vad import (
            SileroVAD,
            VAD_CHUNK_SAMPLES,
            VAD_DAY_THRESHOLD,
            VAD_PRE_ROLL_CHUNKS,
            VAD_SILENCE_CHUNKS_NORMAL,
            VAD_WHISPER_THRESHOLD,
            get_vad_speech_threshold,
        )

        day_time = datetime.datetime(2026, 12, 10, 14, 0, 0)
        night_late = datetime.datetime(2026, 12, 10, 22, 30, 0)
        night_early = datetime.datetime(2026, 12, 10, 4, 15, 0)
        self.assertEqual(get_vad_speech_threshold(is_whisper_mode=False, now=day_time), VAD_DAY_THRESHOLD)
        self.assertEqual(get_vad_speech_threshold(is_whisper_mode=True, now=day_time), VAD_WHISPER_THRESHOLD)
        self.assertEqual(get_vad_speech_threshold(is_whisper_mode=False, now=night_late), VAD_WHISPER_THRESHOLD)
        self.assertEqual(get_vad_speech_threshold(is_whisper_mode=False, now=night_early), VAD_WHISPER_THRESHOLD)

        model_path = ROOT_DIR / "optimized_models" / "vad" / "silero_vad.onnx"
        if not model_path.is_file():
            self.skipTest("Silero VAD ONNX model is not present in CI image")

        vad = SileroVAD(model_path=str(model_path))
        silence = np.zeros(VAD_CHUNK_SAMPLES, dtype=np.float32)
        prob = vad.predict_chunk(silence)
        self.assertGreaterEqual(prob, 0.0)
        self.assertLessEqual(prob, 1.0)
        self.assertLess(prob, VAD_DAY_THRESHOLD)
        self.assertEqual(vad._h.shape, (2, 1, 64))
        self.assertEqual(vad._c.shape, (2, 1, 64))

        vad.reset()
        probs = [0.05] * 4 + [0.85] * 6 + [0.05] * (VAD_SILENCE_CHUNKS_NORMAL + 1)
        idx = {"i": 0}

        def fake_predict(_chunk):
            val = probs[min(idx["i"], len(probs) - 1)]
            idx["i"] += 1
            return val

        completed = None
        with patch.object(vad, "predict_chunk", side_effect=fake_predict):
            for _ in range(len(probs)):
                _, phrase = vad.process_chunk(silence, active_mode=False, is_whisper_mode=False, now=day_time)
                if phrase is not None:
                    completed = phrase
                    break

        self.assertIsNotNone(completed)
        expected_min_chunks = min(4, VAD_PRE_ROLL_CHUNKS) + 6 + VAD_SILENCE_CHUNKS_NORMAL
        self.assertGreaterEqual(completed.size, expected_min_chunks * VAD_CHUNK_SAMPLES)
        self.assertFalse(vad.is_in_speech)
        self.assertEqual(float(np.max(np.abs(vad._h))), 0.0)

    def test_03_real_gigaam_onnx_features_agc_rnnt_and_bpe(self):
        from services.gigaam_stt import (
            BLANK_ID,
            GigaAMRecognizer,
            N_MELS,
            SAMPLE_RATE,
            detokenize_bpe,
            normalize_audio_pcm,
        )

        t = np.linspace(0.0, 1.0, SAMPLE_RATE, endpoint=False, dtype=np.float32)
        quiet_whisper = 0.012 * np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32)
        boosted = normalize_audio_pcm(quiet_whisper)
        boosted_rms = float(np.sqrt(np.mean(boosted * boosted)))
        self.assertGreater(boosted_rms, 0.06)
        self.assertLessEqual(float(np.max(np.abs(boosted))), 0.95)

        near_silence = 0.0005 * np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32)
        silent_norm = normalize_audio_pcm(near_silence)
        silent_rms = float(np.sqrt(np.mean(silent_norm * silent_norm)))
        self.assertLess(silent_rms, 0.002)

        sample_vocab = {
            0: "<unk>",
            1: "\u2581Акира",
            2: ",",
            3: "\u2581привет",
            4: "!",
            BLANK_ID: "<blk>",
        }
        self.assertEqual(detokenize_bpe([0, 1, 2, 3, 4, BLANK_ID], sample_vocab), "Акира, привет!")

        model_dir = ROOT_DIR / "optimized_models" / "gigaam_v4"
        if not (model_dir / "v4_rnnt_encoder.int8.onnx").is_file():
            self.skipTest("GigaAM-v4 ONNX models are not present in CI image")

        recognizer = GigaAMRecognizer(model_dir=str(model_dir), intra_op_threads=2)
        audio_signal, length = recognizer.extract_features(boosted)
        self.assertEqual(audio_signal.ndim, 3)
        self.assertEqual(audio_signal.shape[0], 1)
        self.assertEqual(audio_signal.shape[1], N_MELS)
        self.assertEqual(audio_signal.dtype, np.float32)
        self.assertEqual(length.dtype, np.int64)
        self.assertEqual(int(length[0]), audio_signal.shape[2])

        pcm16 = (boosted * 16000.0).astype(np.int16).tobytes()
        text_out = recognizer.transcribe(pcm16)
        self.assertIsInstance(text_out, str)

    def test_04_stt_wake_word_and_command_parser_punctuation(self):
        from audio.stt import STTThread
        from core.nlp.parser.command_parser import CommandParser

        stt = STTThread()
        has_wake, idx = stt._contains_wake_word("Акира, сдвинься влево.")
        self.assertTrue(has_wake)
        self.assertEqual(idx, 0)
        self.assertEqual(stt._extract_command_after_wake("Акира, сдвинься влево.", idx), "сдвинься влево.")

        has_wake2, idx2 = stt._contains_wake_word("Эй, Аки: включи музыку!")
        self.assertTrue(has_wake2)
        self.assertEqual(idx2, 1)
        self.assertEqual(stt._extract_command_after_wake("Эй, Аки: включи музыку!", idx2), "включи музыку!")

        parser = CommandParser.__new__(CommandParser)
        self.assertEqual(parser._normalize_rule_text("Акира, сдвинься влево."), "сдвинься влево")
        self.assertEqual(parser._normalize_rule_text("Работа."), "работа")
        self.assertEqual(parser._check_rules("Акира, сдвинься влево."), "move_window")
        self.assertEqual(parser._check_rules("Работа."), "mode_work")
        self.assertEqual(parser._check_rules("Расскажи факт о песне!"), "spotify_music_trivia")

        t_speech = np.linspace(0.0, 0.8, 12800, endpoint=False, dtype=np.float32)
        normal_voice = 0.25 * np.sin(2.0 * np.pi * 160.0 * t_speech) + 0.10 * np.sin(2.0 * np.pi * 320.0 * t_speech)
        rng = np.random.default_rng(42)
        silence_noise = rng.normal(0.0, 0.002, size=16000).astype(np.float32)
        padded_voice = np.concatenate((silence_noise[:8000], normal_voice, silence_noise[8000:]))
        pcm_voice = np.clip(padded_voice * 32768.0, -32768.0, 32767.0).astype(np.int16).tobytes()
        self.assertFalse(parser._detect_whisper(pcm_voice))


if __name__ == "__main__":
    unittest.main()
