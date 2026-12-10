import os
import re
import threading
import numpy as np
import onnxruntime as ort

from core.logger import get_logger
from core.utils.config import get_resource_path

logger = get_logger("gigaam_stt")

SAMPLE_RATE = 16000
N_FFT = 320
WIN_LENGTH = 320
HOP_LENGTH = 160
N_MELS = 64
F_MIN = 0.0
F_MAX = 8000.0
BLANK_ID = 1024
MAX_TOKENS_PER_STEP = 10
DECODER_HIDDEN = 320
WHISPER_RMS_THRESHOLD = 0.03
SILENCE_RMS_FLOOR = 0.0015
TARGET_WHISPER_RMS = 0.08
MAX_AGC_GAIN = 12.0


def _hz_to_mel_htk(freq_hz: np.ndarray) -> np.ndarray:
    return 2595.0 * np.log10(1.0 + (freq_hz / 700.0))


def _mel_to_hz_htk(mel: np.ndarray) -> np.ndarray:
    return 700.0 * (np.power(10.0, mel / 2595.0) - 1.0)


def build_mel_filterbank(
    sample_rate: int = SAMPLE_RATE,
    n_fft: int = N_FFT,
    n_mels: int = N_MELS,
    f_min: float = F_MIN,
    f_max: float = F_MAX,
) -> np.ndarray:
    n_freqs = int(n_fft / 2) + 1
    fft_freqs = np.linspace(0.0, float(sample_rate) / 2.0, n_freqs, dtype=np.float64)
    mel_min = _hz_to_mel_htk(np.array([f_min], dtype=np.float64))[0]
    mel_max = _hz_to_mel_htk(np.array([f_max], dtype=np.float64))[0]
    mel_points = np.linspace(mel_min, mel_max, n_mels + 2, dtype=np.float64)
    hz_points = _mel_to_hz_htk(mel_points)

    fb = np.zeros((n_mels, n_freqs), dtype=np.float32)
    for m in range(n_mels):
        left = hz_points[m]
        center = hz_points[m + 1]
        right = hz_points[m + 2]
        if center <= left or right <= center:
            continue
        up = (fft_freqs - left) / (center - left)
        down = (right - fft_freqs) / (right - center)
        fb[m] = np.maximum(0.0, np.minimum(up, down)).astype(np.float32)
    return fb


def normalize_audio_pcm(audio: np.ndarray | bytes) -> np.ndarray:
    if isinstance(audio, (bytes, bytearray)):
        if not audio:
            return np.zeros(0, dtype=np.float32)
        arr = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
    else:
        raw = np.asarray(audio)
        if raw.size == 0:
            return np.zeros(0, dtype=np.float32)
        if np.issubdtype(raw.dtype, np.integer):
            arr = raw.astype(np.float32) / 32768.0
        else:
            arr = raw.astype(np.float32, copy=True)

    arr = arr.reshape(-1)
    if arr.size == 0:
        return arr

    arr = arr - float(np.mean(arr))
    rms = float(np.sqrt(np.mean(arr * arr)))
    if SILENCE_RMS_FLOOR < rms < WHISPER_RMS_THRESHOLD:
        gain = min(MAX_AGC_GAIN, TARGET_WHISPER_RMS / max(rms, 1e-6))
        arr = np.clip(arr * gain, -0.95, 0.95)
    else:
        arr = np.clip(arr, -1.0, 1.0)
    return arr.astype(np.float32, copy=False)


def _create_hann_window(win_length: int = WIN_LENGTH) -> np.ndarray:
    n = np.arange(win_length, dtype=np.float64)
    return (0.5 - 0.5 * np.cos((2.0 * np.pi * n) / float(win_length))).astype(np.float32)


def load_bpe_vocab(vocab_path: str) -> dict[int, str]:
    vocab: dict[int, str] = {}
    with open(vocab_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            token, idx_str = line.rsplit(" ", 1)
            vocab[int(idx_str)] = token
    return vocab


def detokenize_bpe(token_ids: list[int], vocab: dict[int, str]) -> str:
    pieces = [vocab[tid] for tid in token_ids if 0 < tid < BLANK_ID and tid in vocab]
    if not pieces:
        return ""
    text = "".join(pieces).replace("\u2581", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([.,?!:;])", r"\1", text)
    return text.strip()


class GigaAMRecognizer:
    def __init__(self, model_dir: str | None = None, intra_op_threads: int = 2):
        self.model_dir = model_dir or get_resource_path("optimized_models", "gigaam_v4")
        enc_path = os.path.join(self.model_dir, "v4_rnnt_encoder.int8.onnx")
        dec_path = os.path.join(self.model_dir, "v4_rnnt_e2e_decoder.int8.onnx")
        joint_path = os.path.join(self.model_dir, "v4_rnnt_e2e_joint.int8.onnx")
        vocab_path = os.path.join(self.model_dir, "v4_rnnt_e2e_vocab.txt")

        for req_path in (enc_path, dec_path, joint_path, vocab_path):
            if not os.path.exists(req_path):
                raise FileNotFoundError(f"Файл модели GigaAM-v4 не найден: {req_path}")

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, min(4, int(intra_op_threads)))
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3

        providers = ["CPUExecutionProvider"]
        self.encoder = ort.InferenceSession(enc_path, sess_options=opts, providers=providers)
        self.decoder = ort.InferenceSession(dec_path, sess_options=opts, providers=providers)
        self.joiner = ort.InferenceSession(joint_path, sess_options=opts, providers=providers)
        self.vocab = load_bpe_vocab(vocab_path)

        self._window = _create_hann_window(WIN_LENGTH)
        self._mel_fb = build_mel_filterbank(SAMPLE_RATE, N_FFT, N_MELS, F_MIN, F_MAX)
        self._infer_lock = threading.Lock()

    def extract_features(self, audio_f32: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        sig = np.asarray(audio_f32, dtype=np.float32).reshape(-1)
        pad = int(N_FFT / 2)
        if sig.size < N_FFT:
            sig = np.pad(sig, (0, N_FFT - sig.size), mode="constant")
        padded = np.pad(sig, (pad, pad), mode="constant")

        num_frames = 1 + int((padded.size - WIN_LENGTH) / HOP_LENGTH)
        if num_frames <= 0:
            num_frames = 1
        stride = padded.strides[0]
        frames = np.lib.stride_tricks.as_strided(
            padded,
            shape=(num_frames, WIN_LENGTH),
            strides=(stride * HOP_LENGTH, stride),
        )
        windowed = frames * self._window[None, :]
        spec = np.fft.rfft(windowed, n=N_FFT, axis=1)
        power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
        mel_spec = np.matmul(self._mel_fb, power.T)
        log_mel = np.log(np.maximum(mel_spec, 1e-6)).astype(np.float32)

        audio_signal = log_mel[None, :, :]
        length = np.array([log_mel.shape[1]], dtype=np.int64)
        return audio_signal, length

    def transcribe(self, audio: np.ndarray | bytes) -> str:
        norm = normalize_audio_pcm(audio)
        if norm.size < 160:
            return ""

        audio_signal, length = self.extract_features(norm)
        with self._infer_lock:
            encoded, encoded_len = self.encoder.run(
                ["encoded", "encoded_len"],
                {"audio_signal": audio_signal, "length": length},
            )
            t_steps = int(encoded_len[0])
            if t_steps <= 0:
                return ""

            h = np.zeros((1, 1, DECODER_HIDDEN), dtype=np.float32)
            c = np.zeros((1, 1, DECODER_HIDDEN), dtype=np.float32)
            x_blank = np.array([[BLANK_ID]], dtype=np.int64)
            dec, h_next, c_next = self.decoder.run(
                ["dec", "h", "c"],
                {"x": x_blank, "h.1": h, "c.1": c},
            )

            tokens: list[int] = []
            for t in range(t_steps):
                enc_t = encoded[:, :, t:t + 1]
                for _ in range(MAX_TOKENS_PER_STEP):
                    dec_t = np.transpose(dec, (0, 2, 1))
                    joint_out = self.joiner.run(["joint"], {"enc": enc_t, "dec": dec_t})[0]
                    token_id = int(np.argmax(joint_out[0, 0, 0]))
                    if token_id == BLANK_ID:
                        break
                    tokens.append(token_id)
                    h, c = h_next, c_next
                    x_tok = np.array([[token_id]], dtype=np.int64)
                    dec, h_next, c_next = self.decoder.run(
                        ["dec", "h", "c"],
                        {"x": x_tok, "h.1": h, "c.1": c},
                    )

        return detokenize_bpe(tokens, self.vocab)


_recognizer_lock = threading.Lock()
_recognizer_instance: GigaAMRecognizer | None = None


def get_gigaam_recognizer(model_dir: str | None = None) -> GigaAMRecognizer:
    global _recognizer_instance
    if model_dir is not None:
        return GigaAMRecognizer(model_dir=model_dir)
    with _recognizer_lock:
        if _recognizer_instance is None:
            _recognizer_instance = GigaAMRecognizer()
        return _recognizer_instance
