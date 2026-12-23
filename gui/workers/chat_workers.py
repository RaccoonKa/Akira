import sys
import threading
import time
import warnings
import numpy as np
from PyQt6.QtCore import QThread, pyqtSignal
from core.logger import generate_trace_id, get_logger, trace_context

logger = get_logger("chat_workers")

if sys.platform == "win32":
    try:
        from comtypes import CoInitialize, CoUninitialize
    except ImportError:
        CoInitialize = CoUninitialize = None
else:
    CoInitialize = CoUninitialize = None

_SHUTDOWN_DETACHED_WORKERS = []


class _CooperativeWorker(QThread):
    """Base QThread providing thread-safe cooperative cancellation."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()
        self.requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._stop_event.is_set() or self.isInterruptionRequested()


def _resolve_and_emit_torrserver_stream(
    worker: _CooperativeWorker,
    torr_manager,
    movie_payload: dict,
    fail_signal,
    start_error_message: str,
) -> None:
    title = movie_payload.get("title", "Видео")
    magnet = movie_payload.get("magnet", "")
    is_series = bool(movie_payload.get("is_series", False))

    if not torr_manager.start_server():
        if not worker._is_cancelled():
            fail_signal.emit(start_error_message)
        return

    stream_url = torr_manager.get_stream_url(magnet, is_series=is_series)
    if worker._is_cancelled():
        return
    if not stream_url:
        fail_signal.emit(f"В раздаче «{title}» не нашлось видеофайлов.")
        return

    worker.playback_ready.emit(stream_url, title)


def stop_worker_cooperatively(worker, stop_method: str = "stop", wait_ms: int = 800) -> None:
    """Stop a worker thread cleanly without resorting to QThread.terminate()."""
    if worker is None:
        return
    stopper = getattr(worker, stop_method, None)
    if callable(stopper):
        try:
            stopper()
        except Exception as e:
            logger.debug("Worker %s() raised during shutdown: %s", stop_method, e)
    if hasattr(worker, "requestInterruption"):
        try:
            worker.requestInterruption()
        except Exception as e:
            logger.debug("Worker requestInterruption failed: %s", e)
    if hasattr(worker, "isRunning") and worker.isRunning():
        worker.wait(wait_ms)
    if hasattr(worker, "isRunning") and worker.isRunning():
        if worker not in _SHUTDOWN_DETACHED_WORKERS:
            _SHUTDOWN_DETACHED_WORKERS.append(worker)
            try:
                worker.finished.connect(
                    lambda w=worker: _SHUTDOWN_DETACHED_WORKERS.remove(w)
                    if w in _SHUTDOWN_DETACHED_WORKERS
                    else None
                )
            except Exception as e:
                logger.debug("Detached worker finished hook skipped: %s", e)
            try:
                if hasattr(worker, "setParent"):
                    worker.setParent(None)
            except Exception as e:
                logger.debug("Detached worker setParent(None) skipped: %s", e)


class AudioVisualizerWorker(_CooperativeWorker):
    """Captures loopback system audio levels for the sphere visualizer."""

    audio_data_signal = pyqtSignal(float, float, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = True
        self.peak_level = 0.02

    def _should_stop(self) -> bool:
        return (not self.running) or self._is_cancelled()

    def run(self):
        if CoInitialize:
            try:
                CoInitialize()
            except Exception as e:
                logger.debug("AudioVisualizer CoInitialize skipped: %s", e)

        try:
            import soundcard as sc
            if hasattr(sc, "SoundcardRuntimeWarning"):
                warnings.filterwarnings("ignore", category=sc.SoundcardRuntimeWarning)
        except Exception as e:
            logger.warning("[Audio Visualizer Warning]: soundcard недоступен: %s", e)
            return

        last_err_ts = 0.0
        while not self._should_stop():
            try:
                default_speaker = sc.default_speaker()
                if not default_speaker:
                    self._stop_event.wait(0.5)
                    continue

                mic = None
                try:
                    mic = sc.get_microphone(default_speaker.id, include_loopback=True)
                except Exception as e:
                    logger.debug("Soundcard get_microphone loopback fallback: %s", e)
                    mic = None

                if not mic:
                    loopbacks = [m for m in sc.all_microphones(include_loopback=True) if m.isloopback]
                    if loopbacks:
                        matching = [
                            m for m in loopbacks
                            if default_speaker.name in m.name or default_speaker.id == m.id
                        ]
                        mic = matching[0] if matching else loopbacks[0]

                if not mic:
                    self._stop_event.wait(0.5)
                    continue

                rate_candidates = [48000, 44100] if sys.platform != "win32" else [None, 44100]
                last_open_err = None
                opened = False
                for sr in rate_candidates:
                    try:
                        with mic.recorder(samplerate=sr, blocksize=2048) as recorder:
                            opened = True
                            silent_streak = 0
                            while not self._should_stop():
                                data = recorder.record(numframes=2048)
                                if self._should_stop():
                                    break

                                samples = data[:, 0] if data.ndim > 1 else data
                                rms = float(np.sqrt(np.mean(samples ** 2)))

                                if rms < 0.002:
                                    if silent_streak < 3:
                                        self.audio_data_signal.emit(0.0, 45.0, False)
                                        silent_streak += 1
                                    continue

                                silent_streak = 0
                                fft_vals = np.abs(np.fft.rfft(samples))
                                bass = float(np.sum(fft_vals[1:15]))

                                raw = rms * 2.2 + bass * 0.0045
                                self.peak_level = max(raw, self.peak_level * 0.985, 0.02)

                                normalized = min(1.0, (raw / self.peak_level) ** 1.35)
                                self.audio_data_signal.emit(normalized, 45.0, True)
                        break
                    except Exception as open_err:
                        logger.debug("AudioVisualizer loopback open failed (sr=%s): %s", sr, open_err)
                        last_open_err = open_err
                        if self._should_stop():
                            break
                if not opened and last_open_err is not None and not self._should_stop():
                    raise last_open_err

            except Exception as e:
                now_ts = time.time()
                if now_ts - last_err_ts >= 30.0:
                    logger.warning("[Audio Visualizer Error]: %s", e)
                    last_err_ts = now_ts
                self._stop_event.wait(0.8)

        if CoUninitialize:
            try:
                CoUninitialize()
            except Exception as e:
                logger.debug("AudioVisualizer CoUninitialize skipped: %s", e)

    def stop(self):
        self.running = False
        super().stop()
        if self.isRunning():
            self.wait(1500)


class CommandWorker(_CooperativeWorker):
    """Executes user voice or text commands on a background thread."""

    result_ready = pyqtSignal(object)

    def __init__(
        self,
        parser,
        text,
        audio_data=None,
        is_voice=False,
        attached_file=None,
        parent=None,
        trace_id=None,
    ):
        super().__init__(parent)
        self.parser = parser
        self.text = text
        self.audio_data = audio_data
        self.is_voice = is_voice
        self.attached_file = attached_file
        self.trace_id = str(trace_id or "").strip() or generate_trace_id()

    def run(self):
        if self._is_cancelled():
            return
        with trace_context(self.trace_id):
            response = self.parser.process_command(
                self.text,
                audio_data=self.audio_data,
                is_voice=self.is_voice,
                attached_file=self.attached_file,
            )
        if not self._is_cancelled():
            self.result_ready.emit(response)


class AmbientChatterWorker(_CooperativeWorker):
    """Generates spontaneous ambient phrases in the background."""

    phrase_ready = pyqtSignal(str, str)

    def __init__(self, llm, recent_phrases=None, parent=None):
        super().__init__(parent)
        self.llm = llm
        self.recent_phrases = list(recent_phrases or [])

    def run(self):
        try:
            if self._is_cancelled():
                return
            from services.ambient_chatter import AmbientChatterGenerator
            from core.system.activity_tracker import activity_tracker

            summary = ""
            try:
                summary = activity_tracker.get_recent_summary_text()
            except Exception as e:
                logger.debug("AmbientChatter activity summary unavailable: %s", e)
                summary = ""

            res = AmbientChatterGenerator.generate_phrase(
                self.llm,
                activity_summary=summary,
                recent_phrases=self.recent_phrases,
            )
            if res and res[0] and not self._is_cancelled():
                self.phrase_ready.emit(res[0], res[1])
        except Exception as e:
            logger.warning("[AmbientChatter Warning]: %s", e)


class TorrServerDownloadWorker(_CooperativeWorker):
    """Downloads TorrServer on Linux and resolves a media stream URL."""

    playback_ready = pyqtSignal(str, str)
    download_failed = pyqtSignal(str)

    def __init__(self, movie_payload: dict, parent=None):
        super().__init__(parent)
        self.movie_payload = movie_payload or {}

    def run(self):
        if self._is_cancelled():
            return
        from services.torrent.torrserver_manager import torr_manager

        ok, info = torr_manager.download_linux_binary()
        if self._is_cancelled():
            return
        if not ok:
            self.download_failed.emit(f"Не удалось скачать TorrServer: {info}")
            return

        _resolve_and_emit_torrserver_stream(
            self,
            torr_manager,
            self.movie_payload,
            self.download_failed,
            "TorrServer скачался, но не удалось запустить локальный сервер.",
        )


class VlcInstallWorker(_CooperativeWorker):
    """Installs VLC on Linux and hands off playback or TorrServer setup."""

    playback_ready = pyqtSignal(str, str)
    need_torrserver = pyqtSignal(object)
    install_failed = pyqtSignal(str)

    def __init__(self, movie_payload: dict, parent=None):
        super().__init__(parent)
        self.movie_payload = movie_payload or {}

    def run(self):
        if self._is_cancelled():
            return
        from core.system.actions import ym_manager
        from services.torrent.torrserver_manager import torr_manager
        from services.torrent.vlc_player import vlc_player

        if not vlc_player.is_available():
            if not vlc_player.install_silent():
                if not self._is_cancelled():
                    self.install_failed.emit(
                        "Не удалось установить VLC плеер автоматически. Открываю сайт."
                    )
                return
        if self._is_cancelled():
            return

        try:
            ym_manager.reinit_vlc()
        except Exception as e:
            logger.warning("VlcInstallWorker ym_manager.reinit_vlc failed: %s", e)

        if not torr_manager.is_binary_installed():
            if not self._is_cancelled():
                self.need_torrserver.emit(dict(self.movie_payload))
            return

        _resolve_and_emit_torrserver_stream(
            self,
            torr_manager,
            self.movie_payload,
            self.install_failed,
            "VLC установлен, но не удалось запустить локальный сервер TorrServer.",
        )
