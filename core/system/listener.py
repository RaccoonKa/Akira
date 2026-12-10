import queue
import re
import numpy as np
import sounddevice as sd
from core.logger import get_logger
from core.utils.config import load_config
from services.gigaam_stt import get_gigaam_recognizer
from services.silero_vad import SileroVAD, VAD_CHUNK_SAMPLES

logger = get_logger("listener")


class SpeechListener:
    def __init__(self, device_id=None):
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

        self.samplerate = 16000
        self.audio_queue = queue.Queue()
        self.device_id = device_id
        self.vad = SileroVAD()
        self.recognizer = get_gigaam_recognizer()

    def _audio_callback(self, indata, frames, time_info, status):
        self.audio_queue.put(bytes(indata))

    def _contains_wake_word(self, text):
        words = text.lower().split()
        for i, word in enumerate(words):
            clean = re.sub(r"[^\w]", "", word)
            if clean in self.wake_words:
                return True, i
        return False, -1

    def listen_loop(self, on_command_detected):
        logger.info("--- Доступные аудиоустройства ---")
        devices = sd.query_devices()
        default_input = sd.default.device[0]
        for idx, dev in enumerate(devices):
            if dev["max_input_channels"] > 0:
                is_def = " (ПО УМОЛЧАНИЮ)" if idx == default_input else ""
                logger.info("[%s] %s%s", idx, dev["name"], is_def)
        logger.info("---------------------------------")

        with sd.RawInputStream(
                samplerate=self.samplerate,
                blocksize=VAD_CHUNK_SAMPLES,
                device=self.device_id,
                dtype="int16",
                channels=1,
                callback=self._audio_callback,
        ):
            logger.info("[INFO]: Silero VAD + GigaAM-v4 запущен! Произнеси 'Акира'...")

            active_mode = False
            sample_buffer = np.zeros(0, dtype=np.float32)

            while True:
                data = self.audio_queue.get()
                if not data:
                    continue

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
                    _, phrase_f32 = self.vad.process_chunk(chunk, active_mode=active_mode)
                    if phrase_f32 is None:
                        continue

                    text = self.recognizer.transcribe(phrase_f32).strip()
                    if not text:
                        continue

                    logger.debug("[СЛЫШУ]: %s", text)
                    has_wake, wake_idx = self._contains_wake_word(text)

                    if has_wake:
                        words = text.split()
                        raw_command = " ".join(words[wake_idx + 1:]).strip()
                        raw_command = re.sub(r"^[\s,.:;!\-—–]+", "", raw_command).strip()
                        if raw_command:
                            logger.info("[КОМАНДА]: %s", raw_command)
                            on_command_detected(raw_command)
                            active_mode = False
                        else:
                            logger.info("[АКТИВАЦИЯ]: Услышала имя! Слушаю команду...")
                            active_mode = True
                    elif active_mode:
                        logger.info("[КОМАНДА В АКТИВНОМ РЕЖИМЕ]: %s", text)
                        on_command_detected(text)
                        active_mode = False

                if offset > 0:
                    sample_buffer = sample_buffer[offset:]


if __name__ == "__main__":
    from core.nlp.command_parser import CommandParser

    parser = CommandParser()

    def handle_command(text):
        response = parser.process_command(text)
        logger.info("[ОТВЕТ АКИРЫ]: %s", response)

    listener = SpeechListener()
    listener.listen_loop(handle_command)
