import queue
import re
import sys
import threading
import time
import numpy as np
import sounddevice as sd
from PyQt6.QtCore import QThread, pyqtSignal
from core.logger import generate_trace_id, get_logger, trace_context
from core.system.actions import ym_manager
from core.utils.config import get_resource_path, load_config
from services.gigaam_stt import get_gigaam_recognizer
from services.silero_vad import (
    SileroVAD,
    VAD_CHUNK_SAMPLES,
    VAD_WAKE_EARLY_SILENCE_CHUNKS,
    VAD_WAKE_MAX_SPEECH_CHUNKS,
    VAD_WAKE_MIN_SPEECH_CHUNKS,
)

logger = get_logger("stt")

if sys.platform == "win32":
    try:
        from comtypes import CoInitialize, CoUninitialize
        _HAS_COM = True
    except ImportError:
        _HAS_COM = False
else:
    _HAS_COM = False

try:
    import warnings as _warnings
    import soundcard as sc
    if hasattr(sc, "SoundcardRuntimeWarning"):
        _warnings.filterwarnings("ignore", category=sc.SoundcardRuntimeWarning)
except Exception as e:
    logger.debug("soundcard unavailable for STT microphone detection: %s", e)
    sc = None

ALLOWED_PREFIXES = {
    "эй", "ну", "а", "слушай", "привет", "здравствуй", "хей", "так", "ок", "ладно"
}

QUERY_WORDS = {
    "кто", "что", "как", "почему", "зачем", "когда", "где", "куда", "откуда",
    "сколько", "какой", "какая", "какое", "какие", "каком", "какую", "каких",
    "расскажи", "объясни", "подскажи", "посоветуй", "помоги", "скажи", "переведи",
    "знаешь", "умеешь", "можешь", "бывает", "правда", "верно", "смысл", "думаешь"
}

COMMAND_ROOTS = [
    "включ", "выключ", "открой", "закрой", "запуст", "постав", "сделай",
    "переключ", "выруб", "вруб", "прибав", "убав", "заблокируй", "залочь",
    "покажи", "смени", "найди", "заведи", "потуши", "зажги", "сыграй",
    "перемотай", "напомни", "пауз", "стоп", "продолжи", "удали", "отмени", "сбрось",
    "сдвин", "подвин", "передвин", "отойд", "уйд", "перелет", "прочитай", "посмотр"
]

SYSTEM_TARGETS = {
    "погода", "погоду", "погоде", "градус", "градусов", "температура", "прогноз",
    "музыка", "музыку", "музыке", "трек", "трека", "треку", "песня", "песню", "песни",
    "громкость", "тише", "громче", "звук", "звука", "запрет", "обход", "компьютер",
    "пк", "комп", "дискорд", "впн", "vpn", "свет", "люстра", "люстру", "лампа", "лампу",
    "розетка", "розетку", "яркость", "ютуб", "спотифай", "таймер", "будильник",
    "напоминание", "фильм", "сериал", "кино", "видео", "игра", "игры", "города", "данетки",
    "влево", "вправо", "вверх", "вниз", "центр", "середину", "угол", "монитор", "экран"
}

CHAT_WORDS = {
    "привет", "здравствуй", "доброе", "добрый", "спокойной", "пока", "до",
    "спасибо", "благодарю", "молодец", "умница", "красотка", "красавица",
    "дура", "тупая", "дурак", "тупой", "люблю", "нравишься", "скучаю",
    "дела", "делишки", "настроение", "жизнь", "создатель", "автор", "свят", "светозар"
}


class STTThread(QThread):
    text_recognized = pyqtSignal(str, bytes)
    listening_state_changed = pyqtSignal(bool)
    wake_word_detected = pyqtSignal()
    error_occurred = pyqtSignal(str)

    def __init__(self, model_path=None, parent=None):
        super().__init__(parent)
        self.followup_timeout = 3.5
        self._running = True
        self._stop_event = threading.Event()
        self.is_paused = False
        self.samplerate = 16000
        self._stream_samplerate = self.samplerate
        self._stream_channels = 1
        self._last_stream_error = None
        self.audio_queue = queue.Queue()
        self.manual_trigger_flag = False
        self.is_speaking = False
        self.last_trace_id = ""
        self._custom_model_path = model_path
        self.model_path = model_path if model_path else get_resource_path("optimized_models", "gigaam_v4")
        self.vad_model_path = get_resource_path("optimized_models", "vad", "silero_vad.onnx")

        cfg = load_config()
        assistant_name = cfg.get("assistant_name", "акира").lower()

        self.wake_words = {
            assistant_name,
            "акир", "акира", "акиру", "акиры", "акире",
            "окиро", "окиру", "окиры", "акиро", "окира",
            "акыра", "акыру", "акыры", "акиира", "акирра",
            "акки", "аккира", "акии",
            "кира", "киру", "киры", "киро",
            "аки", "акирка", "акирочка", "акирочку", "акирочки", "акирочке", "акирушка", "акирчик"
        }

    def set_speaking(self, state: bool):
        self.is_speaking = state
        if state:
            with self.audio_queue.mutex:
                self.audio_queue.queue.clear()

    def set_paused(self, state: bool):
        self.is_paused = state
        if state:
            with self.audio_queue.mutex:
                self.audio_queue.queue.clear()
            self.manual_trigger_flag = False
            ym_manager.unduck(100)
            self.listening_state_changed.emit(False)
        else:
            with self.audio_queue.mutex:
                self.audio_queue.queue.clear()

    def start_followup(self, timeout=3.0):
        self.followup_timeout = timeout
        self.manual_trigger_flag = True

    @staticmethod
    def _resample_audio(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
        if src_rate == dst_rate or src_rate <= 0 or dst_rate <= 0 or len(samples) == 0:
            return samples
        try:
            import math
            from scipy.signal import resample_poly
            common = math.gcd(int(src_rate), int(dst_rate))
            up = int(int(dst_rate) / common)
            down = int(int(src_rate) / common)
            return resample_poly(samples, up, down).astype(np.float32)
        except Exception as e:
            logger.debug("scipy resample fallback to numpy interp: %s", e)
            target_len = max(1, int(round(len(samples) * (dst_rate / float(src_rate)))))
            x_old = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
            return np.interp(x_new, x_old, samples).astype(np.float32)

    def _audio_callback(self, indata, frames, time_info, status):
        raw = np.frombuffer(indata, dtype=np.int16).astype(np.float32)
        stream_ch = getattr(self, "_stream_channels", 1)
        if stream_ch > 1 and len(raw) >= stream_ch:
            usable = int(len(raw) / stream_ch) * stream_ch
            audio_data = raw[:usable].reshape(-1, stream_ch).mean(axis=1)
        else:
            audio_data = raw

        stream_sr = getattr(self, "_stream_samplerate", self.samplerate)
        if stream_sr != self.samplerate:
            audio_data = self._resample_audio(audio_data, stream_sr, self.samplerate)
        if len(audio_data) == 0:
            return

        audio_data = audio_data - np.mean(audio_data)
        pcm16 = np.clip(audio_data, -32768.0, 32767.0).astype(np.int16)
        self.audio_queue.put(pcm16.tobytes())

    def _is_wake_word(self, word: str) -> bool:
        clean = re.sub(r"[^\w]", "", word.lower())
        if not clean:
            return False
        if clean in self.wake_words:
            return True
        if clean.startswith(("акир", "окир", "акыр")):
            return True
        if clean in ("пакира", "макира", "окира", "покура", "кира", "киру", "киры", "киро", "аки"):
            return True
        return False

    def _contains_wake_word(self, text: str):
        words = text.lower().split()
        if not words:
            return False, -1

        if self._is_wake_word(words[0]):
            return True, 0

        if len(words) > 1:
            clean_first = re.sub(r"[^\w]", "", words[0])
            if clean_first in ALLOWED_PREFIXES and self._is_wake_word(words[1]):
                return True, 1

        return False, -1

    @staticmethod
    def _extract_command_after_wake(text: str, wake_idx: int) -> str:
        words = text.split()
        raw_command = " ".join(words[wake_idx + 1:]).strip()
        raw_command = re.sub(r"^[\s,.:;!\-—–]+", "", raw_command).strip()
        return raw_command

    def _is_likely_command(self, text: str) -> bool:
        words = text.lower().split()
        if not words:
            return False

        if len(words) <= 7:
            return True

        clean_words = [re.sub(r"[^\w]", "", w) for w in words]
        word_set = set(clean_words)

        if word_set & QUERY_WORDS:
            return True
        if word_set & SYSTEM_TARGETS:
            return True
        if word_set & CHAT_WORDS:
            return True
        if any(any(root in w for root in COMMAND_ROOTS) for w in clean_words):
            return True

        return False

    def trigger_manual_listen(self):
        self.manual_trigger_flag = True

    def _get_configured_device(self):
        cfg = load_config()
        for key in ("microphone_device_index", "audio_device_index", "microphone_index"):
            val = cfg.get(key)
            if val is not None and val != "":
                return val
        return None

    def _get_default_mic_info(self):
        if sc is not None:
            try:
                mic = sc.default_microphone()
                if mic:
                    return getattr(mic, "id", None), getattr(mic, "name", "Default Microphone")
            except Exception as e:
                logger.debug("soundcard default microphone probe failed: %s", e)
        try:
            dev = sd.query_devices(kind="input")
            if dev:
                return f"sd:{dev.get('index', 0)}", dev.get("name", "Default Microphone")
        except Exception as e:
            logger.debug("sounddevice default input probe failed: %s", e)
        return None, None

    def _is_tts_active(self) -> bool:
        main_win = self.parent()
        if main_win and hasattr(main_win, "tts_thread"):
            return main_win.tts_thread.isRunning()
        return getattr(self, "is_speaking", False)

    def _is_game_mode_active(self) -> bool:
        main_win = self.parent()
        if main_win and getattr(main_win, "is_game_mode", False):
            return True
        return False

    def _is_whisper_mode_active(self) -> bool:
        main_win = self.parent()
        if main_win and getattr(main_win, "is_whisper_mode", False):
            return True
        try:
            return bool(load_config().get("is_whisper_mode", False))
        except Exception:
            return False

    def _open_stream(self):
        rate_candidates = [self.samplerate]
        channel_candidates = [1]
        configured_device = self._get_configured_device()

        try:
            dev = sd.query_devices(configured_device, kind="input") if configured_device is not None else sd.query_devices(kind="input")
            if dev:
                def_sr = int(round(float(dev.get("default_samplerate") or 0)))
                if def_sr > 0 and def_sr not in rate_candidates:
                    rate_candidates.append(def_sr)
                if int(dev.get("max_input_channels") or 1) >= 2:
                    channel_candidates.append(2)
        except Exception as e:
            logger.debug("sounddevice input capabilities query failed: %s", e)

        for fallback_sr in (48000, 44100, 32000, 22050):
            if fallback_sr not in rate_candidates:
                rate_candidates.append(fallback_sr)

        last_error = None
        for ch in channel_candidates:
            for sr in rate_candidates:
                try:
                    kwargs = {
                        "samplerate": sr,
                        "blocksize": VAD_CHUNK_SAMPLES if sr == self.samplerate else max(512, int(round(sr * 0.032))),
                        "dtype": "int16",
                        "channels": ch,
                        "callback": self._audio_callback,
                    }
                    if configured_device is not None:
                        kwargs["device"] = configured_device
                    stream = sd.RawInputStream(**kwargs)
                    stream.start()
                    self._stream_samplerate = sr
                    self._stream_channels = ch
                    self._last_stream_error = None
                    if sr != self.samplerate or ch != 1:
                        logger.info(
                            "[STT]: Поток микрофона открыт на %s Гц (каналов: %s), ресемплинг -> %s Гц",
                            sr,
                            ch,
                            self.samplerate,
                        )
                    return stream
                except Exception as e:
                    logger.debug("STT stream open candidate ch=%s sr=%s failed: %s", ch, sr, e)
                    last_error = e

        err_str = str(last_error) if last_error else "неизвестная ошибка"
        if err_str != getattr(self, "_last_stream_error", None):
            self._last_stream_error = err_str
            logger.error("[STT Stream Error]: Не удалось открыть поток микрофона: %s", err_str)
        return None

    def _activate_wake_listening(self, vad: SileroVAD) -> tuple[bool, float]:
        self.followup_timeout = 4.5
        self.wake_word_detected.emit()
        self.listening_state_changed.emit(True)
        vad.reset()
        ym_manager.duck()
        return True, time.time()

    def _try_early_wake_word(self, vad: SileroVAD, recognizer) -> tuple[bool, float]:
        early_audio = vad.get_early_wake_audio(max_pre_roll_chunks=4)
        if early_audio is None or early_audio.size == 0:
            return False, 0.0
        t0 = time.perf_counter()
        try:
            early_text = recognizer.transcribe(early_audio).strip()
        except Exception as e:
            logger.debug("Early wake transcription skipped: %s", e)
            return False, 0.0
        if not early_text:
            return False, 0.0
        has_wake, wake_idx = self._contains_wake_word(early_text)
        if not has_wake:
            return False, 0.0
        raw_command = self._extract_command_after_wake(early_text, wake_idx)
        if raw_command:
            return False, 0.0
        stt_ms = (time.perf_counter() - t0) * 1000.0
        logger.info("stage=stt duration_ms=%.2f mode=early_wake text=%s", stt_ms, early_text)
        return self._activate_wake_listening(vad)

    def _handle_recognized_phrase(
        self,
        text: str,
        phrase_audio: bytes,
        stt_ms: float,
        active_mode: bool,
        vad: SileroVAD,
    ) -> tuple[bool, float]:
        if not text:
            return active_mode, 0.0

        main_win = self.parent()
        is_alarm_ringing = False
        if main_win and hasattr(main_win, "command_parser"):
            is_alarm_ringing = main_win.command_parser.reminder_manager.is_ringing

        if is_alarm_ringing:
            tid = generate_trace_id()
            self.last_trace_id = tid
            with trace_context(tid):
                logger.info("stage=stt duration_ms=%.2f mode=alarm", stt_ms)
            self.text_recognized.emit(text, phrase_audio)
            return active_mode, 0.0

        has_wake, wake_idx = self._contains_wake_word(text)

        if has_wake:
            self.followup_timeout = 4.5
            raw_command = self._extract_command_after_wake(text, wake_idx)
            if raw_command:
                self.wake_word_detected.emit()
                if not self._is_likely_command(raw_command):
                    ym_manager.unduck(100)
                    self.listening_state_changed.emit(False)
                    return False, 0.0

                ym_manager.duck()
                tid = generate_trace_id()
                self.last_trace_id = tid
                with trace_context(tid):
                    logger.info("stage=stt duration_ms=%.2f mode=wake", stt_ms)
                self.text_recognized.emit(raw_command, phrase_audio)
                self.listening_state_changed.emit(False)
                return False, 0.0

            return self._activate_wake_listening(vad)

        if active_mode:
            if not self._is_likely_command(text):
                ym_manager.unduck(100)
                self.listening_state_changed.emit(False)
                return False, 0.0

            tid = generate_trace_id()
            self.last_trace_id = tid
            with trace_context(tid):
                logger.info("stage=stt duration_ms=%.2f mode=followup", stt_ms)
            self.text_recognized.emit(text, phrase_audio)
            self.listening_state_changed.emit(False)
            return False, 0.0

        try:
            from services.cinema_voice_control import get_cinema_voice_controller
            verifier = getattr(getattr(main_win, "command_parser", None), "speaker_verifier", None)
            if get_cinema_voice_controller().try_handle_phrase(
                text,
                phrase_audio,
                speaker_verifier=verifier,
                blocking=False,
            ):
                logger.info("stage=stt duration_ms=%.2f mode=cinema_silent", stt_ms)
                return False, 0.0
        except Exception as exc:
            logger.debug("Cinema voice control dispatch skipped: %s", exc)

        return active_mode, 0.0

    def run(self):
        if _HAS_COM:
            try:
                CoInitialize()
            except Exception as e:
                logger.debug("STT CoInitialize skipped: %s", e)

        try:
            vad = SileroVAD(model_path=self.vad_model_path)
            recognizer = get_gigaam_recognizer(self._custom_model_path)
        except Exception as e:
            logger.error("STT GigaAM/Silero model load error: %s", e)
            self.error_occurred.emit(f"Ошибка загрузки моделей STT: {e}")
            if _HAS_COM:
                try:
                    CoUninitialize()
                except Exception as uninit_err:
                    logger.debug("STT CoUninitialize skipped after load error: %s", uninit_err)
            return

        if not self._running:
            if _HAS_COM:
                try:
                    CoUninitialize()
                except Exception as uninit_err:
                    logger.debug("STT CoUninitialize skipped on stop: %s", uninit_err)
            return

        current_mic_id, current_mic_name = self._get_default_mic_info()
        if current_mic_name:
            logger.info("Active microphone: %s", current_mic_name)

        stream = self._open_stream()
        if stream is None:
            self.error_occurred.emit("Ошибка микрофона: не удалось инициализировать устройство")

        active_mode = False
        active_start_time = 0.0
        sample_buffer = np.zeros(0, dtype=np.float32)
        last_device_check_mono = time.monotonic()
        retry_interval_sec = 3.0
        whisper_check_ts = 0.0
        cached_whisper_mode = False
        wake_probe_done = False

        self.listening_state_changed.emit(False)

        try:
            while self._running and not self._stop_event.is_set() and not self.isInterruptionRequested():
                now_loop_mono = time.monotonic()
                is_stream_active = stream is not None and stream.active
                check_interval = 15.0 if is_stream_active else retry_interval_sec
                if (now_loop_mono - last_device_check_mono) >= check_interval:
                    last_device_check_mono = now_loop_mono
                    is_stream_dead = not is_stream_active
                    if is_stream_dead or sys.platform == "win32":
                        new_mic_id, new_mic_name = self._get_default_mic_info()
                        mic_changed = (new_mic_id is not None and new_mic_id != current_mic_id)
                    else:
                        new_mic_id, new_mic_name = current_mic_id, current_mic_name
                        mic_changed = False

                    if (mic_changed or is_stream_dead) and not self._is_tts_active():
                        if stream:
                            try:
                                stream.stop()
                                stream.close()
                            except Exception as e:
                                logger.debug("STT stream close during reconnect failed: %s", e)
                            stream = None

                        try:
                            sd._terminate()
                            sd._initialize()
                        except Exception as e:
                            logger.debug("sounddevice reinit failed: %s", e)

                        with self.audio_queue.mutex:
                            self.audio_queue.queue.clear()
                        sample_buffer = np.zeros(0, dtype=np.float32)
                        vad.reset()

                        stream = self._open_stream()
                        if stream:
                            retry_interval_sec = 3.0
                            current_mic_id = new_mic_id
                            current_mic_name = new_mic_name
                            logger.info("Microphone switched to: %s", current_mic_name)
                        else:
                            retry_interval_sec = min(15.0, retry_interval_sec * 2.0)

                if stream is None:
                    self.msleep(200)
                    continue

                if self.is_paused or self._is_game_mode_active():
                    active_mode = False
                    sample_buffer = np.zeros(0, dtype=np.float32)
                    vad.reset()
                    try:
                        self.audio_queue.get(timeout=0.1)
                    except queue.Empty:
                        pass
                    continue

                if self.is_speaking:
                    sample_buffer = np.zeros(0, dtype=np.float32)
                    vad.reset()
                    try:
                        self.audio_queue.get(timeout=0.1)
                    except queue.Empty:
                        pass
                    continue

                if self.manual_trigger_flag:
                    self.manual_trigger_flag = False
                    active_mode = True
                    active_start_time = time.time()
                    sample_buffer = np.zeros(0, dtype=np.float32)
                    vad.reset()
                    ym_manager.duck()
                    self.listening_state_changed.emit(True)

                if active_mode and not vad.is_in_speech and (time.time() - active_start_time > self.followup_timeout):
                    active_mode = False
                    vad.reset()
                    ym_manager.unduck(100)
                    self.listening_state_changed.emit(False)

                try:
                    data = self.audio_queue.get(timeout=0.08)
                except queue.Empty:
                    continue

                if not data:
                    continue

                now_mono = time.monotonic()
                if now_mono - whisper_check_ts >= 1.5:
                    cached_whisper_mode = self._is_whisper_mode_active()
                    whisper_check_ts = now_mono

                incoming = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                if sample_buffer.size == 0:
                    sample_buffer = incoming
                else:
                    sample_buffer = np.concatenate((sample_buffer, incoming))

                offset = 0
                total_samples = sample_buffer.size
                while total_samples - offset >= VAD_CHUNK_SAMPLES:
                    chunk = sample_buffer[offset:offset + VAD_CHUNK_SAMPLES]
                    offset += VAD_CHUNK_SAMPLES

                    _, phrase_f32 = vad.process_chunk(
                        chunk,
                        active_mode=active_mode,
                        is_whisper_mode=cached_whisper_mode,
                    )
                    if active_mode and vad.is_in_speech:
                        active_start_time = time.time()

                    if not vad.is_in_speech and phrase_f32 is None:
                        wake_probe_done = False

                    if (
                        phrase_f32 is None
                        and not active_mode
                        and vad.is_in_speech
                        and not wake_probe_done
                        and vad.silence_chunks >= VAD_WAKE_EARLY_SILENCE_CHUNKS
                        and VAD_WAKE_MIN_SPEECH_CHUNKS <= vad.speech_chunk_count <= VAD_WAKE_MAX_SPEECH_CHUNKS
                    ):
                        wake_probe_done = True
                        woke, wake_ts = self._try_early_wake_word(vad, recognizer)
                        if woke:
                            active_mode = True
                            active_start_time = wake_ts
                            wake_probe_done = False
                            continue

                    if phrase_f32 is not None:
                        wake_probe_done = False
                        t0 = time.perf_counter()
                        try:
                            text = recognizer.transcribe(phrase_f32).strip()
                        except Exception as e:
                            logger.error("GigaAM transcription error: %s", e)
                            text = ""
                        stt_ms = (time.perf_counter() - t0) * 1000.0
                        phrase_audio = np.clip(phrase_f32 * 32768.0, -32768.0, 32767.0).astype(np.int16).tobytes()
                        new_active, new_start = self._handle_recognized_phrase(
                            text=text,
                            phrase_audio=phrase_audio,
                            stt_ms=stt_ms,
                            active_mode=active_mode,
                            vad=vad,
                        )
                        active_mode = new_active
                        if new_start > 0.0:
                            active_start_time = new_start

                if offset > 0:
                    sample_buffer = sample_buffer[offset:]
        finally:
            if stream:
                try:
                    stream.stop()
                    stream.close()
                except Exception as e:
                    logger.debug("STT stream close in finally skipped: %s", e)
            if _HAS_COM:
                try:
                    CoUninitialize()
                except Exception as e:
                    logger.debug("STT CoUninitialize in finally skipped: %s", e)

    def stop_thread(self):
        self._running = False
        self._stop_event.set()
        self.requestInterruption()
        ym_manager.unduck()
        try:
            self.audio_queue.put_nowait(b"")
        except Exception as e:
            logger.debug("STT wakeup sentinel skipped: %s", e)
        if self.isRunning():
            self.wait(2000)
