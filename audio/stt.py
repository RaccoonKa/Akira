import os
import sys
import re
import json
import queue
import threading
import time
import numpy as np
import sounddevice as sd
import vosk
from PyQt6.QtCore import QThread, pyqtSignal
from core.logger import generate_trace_id, get_logger, trace_context
from core.nlp.speech.asr_corrector import ASRCorrector
from core.utils.config import load_config, get_resource_path
from core.system.actions import ym_manager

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

FAST_PASS_WORDS = {
    "погода", "погоду", "погоде", "градус", "градусов", "температура", "прогноз",
    "музыка", "музыку", "трек", "песня", "песню", "пауза", "стоп", "плей",
    "включи", "выключи", "открой", "закрой", "запусти", "подруби", "вруби",
    "громкость", "тише", "громче", "звук", "запрет", "обход", "компьютер",
    "пк", "дискорд", "впн", "свет", "люстра", "яркость", "ютуб", "спотифай",
    "расскажи", "умеешь", "делаешь", "дела", "привет", "кто", "что", "как", "зачем", "почему"
}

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
    "перемотай", "напомни", "пауз", "стоп", "продолжи", "удали", "отмени", "сбрось"
]

SYSTEM_TARGETS = {
    "погода", "погоду", "погоде", "градус", "градусов", "температура", "прогноз",
    "музыка", "музыку", "музыке", "трек", "трека", "треку", "песня", "песню", "песни",
    "громкость", "тише", "громче", "звук", "звука", "запрет", "обход", "компьютер",
    "пк", "комп", "дискорд", "впн", "vpn", "свет", "люстра", "люстру", "лампа", "лампу",
    "розетка", "розетку", "яркость", "ютуб", "спотифай", "таймер", "будильник",
    "напоминание", "фильм", "сериал", "кино", "видео", "игра", "игры", "города", "данетки"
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
        if getattr(sys, 'frozen', False):
            base_dir = os.path.dirname(sys.executable)
        else:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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
        self.corrector = None
        self.model_path = model_path if model_path else get_resource_path("optimized_models", "model_vosk")

        cfg = load_config()
        assistant_name = cfg.get("assistant_name", "акира").lower()

        self.wake_words = {
            assistant_name,
            "акир", "акира", "акиру", "акиры", "акире",
            "окиро", "окиру", "окиры", "акиро",
            "акыра", "акыру", "акыры", "акиира", "акирра",
            "кира", "киру", "киры", "киро",
            "аки", "акирка", "акирочка"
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
            up = int(dst_rate) // common
            down = int(src_rate) // common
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
            usable = (len(raw) // stream_ch) * stream_ch
            audio_data = raw[:usable].reshape(-1, stream_ch).mean(axis=1)
        else:
            audio_data = raw

        stream_sr = getattr(self, "_stream_samplerate", self.samplerate)
        if stream_sr != self.samplerate:
            audio_data = self._resample_audio(audio_data, stream_sr, self.samplerate)
        if len(audio_data) == 0:
            return

        audio_data = audio_data - np.mean(audio_data)

        peak = np.max(np.abs(audio_data))

        if peak > 10.0:
            target_peak = 20000.0
            gain = min(12.0, max(1.0, target_peak / max(peak, 1.0)))
            boosted = np.clip(audio_data * gain, -32768, 32767).astype(np.int16)
        else:
            boosted = audio_data.astype(np.int16)

        self.audio_queue.put(boosted.tobytes())

    def _is_wake_word(self, word: str) -> bool:
        clean = re.sub(r'[^\w]', '', word.lower())
        if not clean:
            return False
        if clean in self.wake_words:
            return True
        if clean.startswith(("акир", "окир", "акыр")):
            return True
        if clean in ["пакира", "макира", "окира", "покура", "кира", "киру", "киры", "киро", "аки"]:
            return True
        return False

    def _contains_wake_word(self, text: str):
        words = text.lower().split()
        if not words:
            return False, -1

        if self._is_wake_word(words[0]):
            return True, 0

        if len(words) > 1:
            clean_first = re.sub(r'[^\w]', '', words[0])
            if clean_first in ALLOWED_PREFIXES and self._is_wake_word(words[1]):
                return True, 1

        return False, -1

    def _is_likely_command(self, text: str) -> bool:
        words = text.lower().split()
        if not words:
            return False

        if len(words) <= 7:
            return True

        clean_words = [re.sub(r'[^\w]', '', w) for w in words]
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

    def _smart_correct(self, raw_text: str) -> str:
        clean = raw_text.strip().lower()
        if not clean:
            return ""

        words = clean.split()
        if len(words) <= 8:
            logger.debug("[STT Фаст-пас]: Короткая фраза (%s сл.) -> без задержки", len(words))
            return clean

        word_set = set(re.findall(r'\w+', clean))
        if word_set & FAST_PASS_WORDS:
            logger.debug("[STT Фаст-пас]: Найдено триггер-слово -> без задержки")
            return clean

        if self.corrector is None:
            self.corrector = ASRCorrector()

        t0 = time.perf_counter()
        logger.debug("[STT]: Запуск корректора на CPU для: '%s'", raw_text)
        corrected = self.corrector.correct(raw_text)
        logger.debug("[STT]: Корректор отработал за %.2fс -> '%s'", time.perf_counter() - t0, corrected)
        return corrected

    def _get_default_mic_info(self):
        """Определяет актуальный системный микрофон по умолчанию (soundcard + fallback через sounddevice)."""
        if sc is not None:
            try:
                mic = sc.default_microphone()
                if mic:
                    return getattr(mic, 'id', None), getattr(mic, 'name', 'Default Microphone')
            except Exception as e:
                logger.debug("soundcard default microphone probe failed: %s", e)
        try:
            dev = sd.query_devices(kind='input')
            if dev:
                return f"sd:{dev.get('index', 0)}", dev.get('name', 'Default Microphone')
        except Exception as e:
            logger.debug("sounddevice default input probe failed: %s", e)
        return None, None

    def _is_tts_active(self) -> bool:
        """Проверяет, говорит ли Акира сейчас, чтобы не прерывать PortAudio."""
        main_win = self.parent()
        if main_win and hasattr(main_win, 'tts_thread'):
            return main_win.tts_thread.isRunning()
        return getattr(self, 'is_speaking', False)

    def _open_stream(self):
        """Создает и запускает входной аудиопоток с автоматическим ресемплингом в 16 кГц."""
        rate_candidates = [self.samplerate]
        channel_candidates = [1]

        try:
            dev = sd.query_devices(kind="input")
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
                    stream = sd.RawInputStream(
                        samplerate=sr,
                        blocksize=4000 if sr == self.samplerate else max(1024, int(round(sr * 0.25))),
                        dtype="int16",
                        channels=ch,
                        callback=self._audio_callback,
                    )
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

    def run(self):
        if _HAS_COM:
            try:
                CoInitialize()
            except Exception as e:
                logger.debug("STT CoInitialize skipped: %s", e)

        try:
            vosk.SetLogLevel(-1)
            model = vosk.Model(self.model_path)
            recognizer = vosk.KaldiRecognizer(model, self.samplerate)
        except Exception as e:
            logger.error("STT Vosk model load error: %s", e)
            self.error_occurred.emit(f"Ошибка загрузки модели Vosk: {e}")
            if _HAS_COM:
                try:
                    CoUninitialize()
                except Exception as uninit_err:
                    logger.debug("STT CoUninitialize skipped after Vosk error: %s", uninit_err)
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
        utterance_start = None
        utterance_buffer = bytearray()
        wake_signaled = False
        device_check_counter = 0
        retry_threshold = 15

        self.listening_state_changed.emit(False)

        try:
            while self._running and not self._stop_event.is_set() and not self.isInterruptionRequested():
                # 1. Проверка смены устройства и здоровья потока
                device_check_counter += 1
                check_limit = 15 if (stream is not None and stream.active) else retry_threshold
                if device_check_counter >= check_limit:
                    device_check_counter = 0

                    is_stream_dead = (stream is None) or (not stream.active)
                    new_mic_id, new_mic_name = self._get_default_mic_info()
                    mic_changed = (new_mic_id is not None and new_mic_id != current_mic_id)

                    # Переподключаем только когда TTS не выводит звук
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
                        utterance_buffer.clear()
                        recognizer.Reset()

                        stream = self._open_stream()
                        if stream:
                            retry_threshold = 15
                            current_mic_id = new_mic_id
                            current_mic_name = new_mic_name
                            logger.info("Microphone switched to: %s", current_mic_name)
                        else:
                            retry_threshold = min(75, retry_threshold * 2)

                if stream is None:
                    self.msleep(200)
                    continue

                if self.is_paused:
                    active_mode = False
                    utterance_buffer.clear()
                    wake_signaled = False
                    try:
                        self.audio_queue.get(timeout=0.1)
                    except queue.Empty:
                        pass
                    continue

                if self.is_speaking:
                    try:
                        self.audio_queue.get(timeout=0.1)
                    except queue.Empty:
                        pass
                    continue

                if self.manual_trigger_flag:
                    self.manual_trigger_flag = False
                    active_mode = True
                    active_start_time = time.time()
                    recognizer.Reset()
                    utterance_buffer.clear()
                    wake_signaled = False
                    ym_manager.duck()
                    self.listening_state_changed.emit(True)

                if active_mode and (time.time() - active_start_time > self.followup_timeout):
                    active_mode = False
                    utterance_buffer.clear()
                    wake_signaled = False
                    ym_manager.unduck(100)
                    self.listening_state_changed.emit(False)

                try:
                    data = self.audio_queue.get(timeout=0.1)
                except queue.Empty:
                    continue

                if not utterance_buffer:
                    utterance_start = time.perf_counter()
                utterance_buffer.extend(data)

                if recognizer.AcceptWaveform(data):
                    result = json.loads(recognizer.Result())
                    text = result.get("text", "").strip()
                    phrase_audio = bytes(utterance_buffer)
                    stt_ms = (time.perf_counter() - utterance_start) * 1000.0 if utterance_start else 0.0
                    utterance_start = None
                    utterance_buffer.clear()
                    wake_signaled = False

                    if not text:
                        continue

                    main_win = self.parent()
                    is_alarm_ringing = False
                    if main_win and hasattr(main_win, 'command_parser'):
                        is_alarm_ringing = main_win.command_parser.reminder_manager.is_ringing

                    if is_alarm_ringing:
                        tid = generate_trace_id()
                        self.last_trace_id = tid
                        with trace_context(tid):
                            logger.info("stage=stt duration_ms=%.2f mode=alarm", stt_ms)
                        self.text_recognized.emit(text, phrase_audio)
                        continue

                    has_wake, wake_idx = self._contains_wake_word(text)

                    if has_wake:
                        self.wake_word_detected.emit()
                        self.followup_timeout = 4.5
                        words = text.split()
                        raw_command = " ".join(words[wake_idx + 1:]).strip()
                        if raw_command:
                            if not self._is_likely_command(raw_command):
                                ym_manager.unduck(100)
                                self.listening_state_changed.emit(False)
                                active_mode = False
                                continue

                            ym_manager.duck()
                            command = self._smart_correct(raw_command)
                            tid = generate_trace_id()
                            self.last_trace_id = tid
                            with trace_context(tid):
                                logger.info("stage=stt duration_ms=%.2f mode=wake", stt_ms)
                            self.text_recognized.emit(command, phrase_audio)
                            active_mode = False
                            self.listening_state_changed.emit(False)
                        else:
                            active_mode = True
                            active_start_time = time.time()
                            recognizer.Reset()
                            ym_manager.duck()
                            self.listening_state_changed.emit(True)
                    elif active_mode:
                        if not self._is_likely_command(text):
                            ym_manager.unduck(100)
                            self.listening_state_changed.emit(False)
                            active_mode = False
                            continue

                        command = self._smart_correct(text)
                        tid = generate_trace_id()
                        self.last_trace_id = tid
                        with trace_context(tid):
                            logger.info("stage=stt duration_ms=%.2f mode=followup", stt_ms)
                        self.text_recognized.emit(command, phrase_audio)
                        active_mode = False
                        self.listening_state_changed.emit(False)
                else:
                    partial_res = json.loads(recognizer.PartialResult())
                    partial_text = partial_res.get("partial", "").strip()

                    if active_mode:
                        if partial_text:
                            active_start_time = time.time()
                    else:
                        if partial_text and not wake_signaled:
                            has_wake, _ = self._contains_wake_word(partial_text)
                            if has_wake:
                                wake_signaled = True
                                self.wake_word_detected.emit()
                                ym_manager.duck()
                                self.listening_state_changed.emit(True)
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