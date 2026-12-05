import os
import queue
import json
import sounddevice as sd
import vosk
from core.logger import get_logger
from core.utils.config import load_config
from core.nlp.speech.asr_corrector import ASRCorrector

logger = get_logger("listener")


class SpeechListener:
    def __init__(self, device_id=None):
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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

        model_path = os.path.join(base_dir, "optimized_models", "model_vosk")
        if not os.path.exists(model_path):
            raise FileNotFoundError(f"Модель Vosk не найдена по адресу: {model_path}")

        vosk.SetLogLevel(-1)
        self.model = vosk.Model(model_path)
        self.samplerate = 16000
        self.audio_queue = queue.Queue()
        self.device_id = device_id
        self.corrector = ASRCorrector()

    def _audio_callback(self, indata, frames, time_info, status):
        self.audio_queue.put(bytes(indata))

    def _contains_wake_word(self, text):
        words = text.lower().split()
        for i, word in enumerate(words):
            if word in self.wake_words:
                return True, i
        return False, -1

    def listen_loop(self, on_command_detected):
        logger.info("--- Доступные аудиоустройства ---")
        devices = sd.query_devices()
        default_input = sd.default.device[0]
        for idx, dev in enumerate(devices):
            if dev['max_input_channels'] > 0:
                is_def = " (ПО УМОЛЧАНИЮ)" if idx == default_input else ""
                logger.info("[%s] %s%s", idx, dev['name'], is_def)
        logger.info("---------------------------------")

        recognizer = vosk.KaldiRecognizer(self.model, self.samplerate)

        with sd.RawInputStream(
                samplerate=self.samplerate,
                blocksize=4000,
                device=self.device_id,
                dtype="int16",
                channels=1,
                callback=self._audio_callback
        ):
            logger.info("[INFO]: Vosk запущен! Произнеси 'Акира'...")

            active_mode = False

            while True:
                data = self.audio_queue.get()

                if recognizer.AcceptWaveform(data):
                    result = json.loads(recognizer.Result())
                    text = result.get("text", "").strip()

                    if not text:
                        continue

                    logger.debug("[СЛЫШУ]: %s", text)

                    has_wake, wake_idx = self._contains_wake_word(text)

                    if has_wake:
                        words = text.split()
                        raw_command = " ".join(words[wake_idx + 1:]).strip()
                        if raw_command:
                            command = self.corrector.correct(raw_command)
                            logger.info("[КОМАНДА]: %s", command)
                            on_command_detected(command)
                            active_mode = False
                        else:
                            logger.info("[АКТИВАЦИЯ]: Услышала имя! Слушаю команду...")
                            active_mode = True
                    elif active_mode:
                        command = self.corrector.correct(text)
                        logger.info("[КОМАНДА В АКТИВНОМ РЕЖИМЕ]: %s", command)
                        on_command_detected(command)
                        active_mode = False


if __name__ == "__main__":
    from core.nlp.command_parser import CommandParser

    parser = CommandParser()

    def handle_command(text):
        response = parser.process_command(text)
        logger.info("[ОТВЕТ АКИРЫ]: %s", response)

    listener = SpeechListener()
    listener.listen_loop(handle_command)