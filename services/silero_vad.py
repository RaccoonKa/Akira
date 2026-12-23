import collections
import datetime
import os
import numpy as np
import onnxruntime as ort

from core.logger import get_logger
from core.utils.config import get_resource_path

logger = get_logger("silero_vad")

VAD_SAMPLE_RATE = 16000
VAD_CHUNK_SAMPLES = 512
VAD_PRE_ROLL_CHUNKS = 15
VAD_DAY_THRESHOLD = 0.45
VAD_WHISPER_THRESHOLD = 0.26
VAD_SILENCE_CHUNKS_NORMAL = 19
VAD_SILENCE_CHUNKS_ACTIVE = 25
VAD_WAKE_EARLY_SILENCE_CHUNKS = 4
VAD_WAKE_MIN_SPEECH_CHUNKS = 4
VAD_WAKE_MAX_SPEECH_CHUNKS = 48
VAD_MAX_UTTERANCE_CHUNKS = 469
VAD_IDLE_RESET_CHUNKS = 64


def _is_night_whisper_hours(now=None) -> bool:
    current = now if now is not None else datetime.datetime.now()
    hour = current.hour
    return hour >= 21 or hour <= 6


def get_vad_speech_threshold(is_whisper_mode: bool = False, now=None) -> float:
    if bool(is_whisper_mode) or _is_night_whisper_hours(now=now):
        return VAD_WHISPER_THRESHOLD
    return VAD_DAY_THRESHOLD


class SileroVAD:
    def __init__(self, model_path: str | None = None, intra_op_threads: int = 1):
        self.model_path = model_path or get_resource_path("optimized_models", "vad", "silero_vad.onnx")
        if not os.path.exists(self.model_path):
            raise FileNotFoundError(f"Модель Silero VAD не найдена: {self.model_path}")

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, int(intra_op_threads))
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3

        self.session = ort.InferenceSession(
            self.model_path,
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._h = np.zeros((2, 1, 64), dtype=np.float32)
        self._c = np.zeros((2, 1, 64), dtype=np.float32)
        self._pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=VAD_PRE_ROLL_CHUNKS)
        self._speech_chunks: list[np.ndarray] = []
        self._in_speech = False
        self._pre_roll_count = 0
        self._silence_chunks = 0
        self._idle_chunks = 0

    def reset_states(self) -> None:
        self._h = np.zeros((2, 1, 64), dtype=np.float32)
        self._c = np.zeros((2, 1, 64), dtype=np.float32)

    def reset(self) -> None:
        self.reset_states()
        self._pre_roll.clear()
        self._speech_chunks.clear()
        self._in_speech = False
        self._pre_roll_count = 0
        self._silence_chunks = 0
        self._idle_chunks = 0

    @property
    def is_in_speech(self) -> bool:
        return self._in_speech

    @property
    def silence_chunks(self) -> int:
        return self._silence_chunks

    @property
    def speech_chunk_count(self) -> int:
        return max(0, len(self._speech_chunks) - self._pre_roll_count)

    def get_early_wake_audio(self, max_pre_roll_chunks: int = 4) -> np.ndarray | None:
        if not self._speech_chunks:
            return None
        trim_start = max(0, self._pre_roll_count - max(0, int(max_pre_roll_chunks)))
        sliced = self._speech_chunks[trim_start:]
        if not sliced:
            return None
        return np.concatenate(sliced).astype(np.float32, copy=False)

    def predict_chunk(self, chunk_f32: np.ndarray) -> float:
        arr = np.asarray(chunk_f32, dtype=np.float32).reshape(-1)
        if arr.size < VAD_CHUNK_SAMPLES:
            arr = np.pad(arr, (0, VAD_CHUNK_SAMPLES - arr.size), mode="constant")
        elif arr.size > VAD_CHUNK_SAMPLES:
            arr = arr[:VAD_CHUNK_SAMPLES]

        x = arr.reshape(1, VAD_CHUNK_SAMPLES)
        prob, new_h, new_c = self.session.run(
            ["prob", "new_h", "new_c"],
            {"x": x, "h": self._h, "c": self._c},
        )
        self._h = new_h
        self._c = new_c
        return float(prob[0, 0])

    def process_chunk(
        self,
        chunk_f32: np.ndarray,
        active_mode: bool = False,
        is_whisper_mode: bool = False,
        now=None,
    ) -> tuple[float, np.ndarray | None]:
        arr = np.asarray(chunk_f32, dtype=np.float32).reshape(-1)
        if arr.size < VAD_CHUNK_SAMPLES:
            arr = np.pad(arr, (0, VAD_CHUNK_SAMPLES - arr.size), mode="constant")
        elif arr.size > VAD_CHUNK_SAMPLES:
            arr = arr[:VAD_CHUNK_SAMPLES]

        prob = self.predict_chunk(arr)
        threshold = get_vad_speech_threshold(is_whisper_mode=is_whisper_mode, now=now)
        end_threshold = max(0.12, threshold - 0.12)
        silence_limit = VAD_SILENCE_CHUNKS_ACTIVE if active_mode else VAD_SILENCE_CHUNKS_NORMAL

        if not self._in_speech:
            self._pre_roll.append(arr.copy())
            if prob >= threshold:
                self._in_speech = True
                self._silence_chunks = 0
                self._idle_chunks = 0
                self._speech_chunks = list(self._pre_roll)
                self._pre_roll_count = len(self._speech_chunks)
                self._pre_roll.clear()
            else:
                self._idle_chunks += 1
                if self._idle_chunks >= VAD_IDLE_RESET_CHUNKS:
                    self._idle_chunks = 0
                    self.reset_states()
            return prob, None

        self._speech_chunks.append(arr.copy())
        if prob >= end_threshold:
            self._silence_chunks = 0
        else:
            self._silence_chunks += 1

        if self._silence_chunks >= silence_limit or len(self._speech_chunks) >= VAD_MAX_UTTERANCE_CHUNKS:
            phrase = np.concatenate(self._speech_chunks).astype(np.float32, copy=False)
            self._speech_chunks.clear()
            self._in_speech = False
            self._pre_roll_count = 0
            self._silence_chunks = 0
            self._idle_chunks = 0
            self.reset_states()
            return prob, phrase

        return prob, None

    def flush(self) -> np.ndarray | None:
        if not self._speech_chunks:
            self.reset()
            return None
        phrase = np.concatenate(self._speech_chunks).astype(np.float32, copy=False)
        self.reset()
        return phrase
