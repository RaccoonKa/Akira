import os
import threading
from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume
from comtypes import CoInitialize, CoUninitialize
from core.logger import get_logger

logger = get_logger("volume_ducker_win")


class VolumeDucker:
    WATCH_INTERVAL_SEC = 0.25

    def __init__(self):
        self.saved_volumes = {}
        self._saved_app_volumes = {}
        self._lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._duck_count = 0
        self._active_factor = 0.05
        self._generation = 0
        self._watch_stop_event = threading.Event()
        self._watch_thread = None

    def _duck_async(self, factor=0.05, generation: int | None = None):
        with self._io_lock:
            if generation is not None and generation != self._generation:
                return
            try:
                CoInitialize()
                sessions = AudioUtilities.GetAllSessions()
                current_pid = os.getpid()

                for session in sessions:
                    process = session.Process
                    if process:
                        name = process.name().lower()
                        if process.pid == current_pid or "akira" in name or "python" in name or "pycharm" in name:
                            continue

                        volume = session._ctl.QueryInterface(ISimpleAudioVolume)
                        current_vol = float(volume.GetMasterVolume())
                        is_new = process.pid not in self.saved_volumes

                        if is_new:
                            saved_app = self._saved_app_volumes.get(name)
                            if saved_app is not None and current_vol <= max(0.15, saved_app * factor + 0.06):
                                self.saved_volumes[process.pid] = saved_app
                            else:
                                self.saved_volumes[process.pid] = current_vol
                                if current_vol > 0.15:
                                    self._saved_app_volumes[name] = current_vol

                        orig_vol = self.saved_volumes[process.pid]
                        target_vol = max(0.01, min(1.0, orig_vol * factor))
                        if is_new or current_vol > target_vol + 0.06:
                            volume.SetMasterVolume(target_vol, None)
            except Exception as e:
                logger.warning("[Volume Ducker Error]: %s", e)
            finally:
                try:
                    CoUninitialize()
                except Exception as e:
                    logger.debug("CoUninitialize duck skipped: %s", e)

    def _watch_ducked_streams(self, generation: int):
        while not self._watch_stop_event.wait(self.WATCH_INTERVAL_SEC):
            with self._lock:
                if self._duck_count <= 0 or generation != self._generation:
                    return
                cur_factor = self._active_factor
            self._duck_async(cur_factor, generation=generation)

    def duck(self, factor=0.05):
        with self._lock:
            self._duck_count += 1
            self._active_factor = float(factor)
            if self._duck_count == 1:
                self._generation += 1
                gen = self._generation
                self._watch_stop_event.clear()
                threading.Thread(target=self._duck_async, args=(self._active_factor, gen), daemon=True).start()
                self._watch_thread = threading.Thread(
                    target=self._watch_ducked_streams,
                    args=(gen,),
                    daemon=True,
                )
                self._watch_thread.start()
            else:
                gen = self._generation
                threading.Thread(target=self._duck_async, args=(self._active_factor, gen), daemon=True).start()
            try:
                from core.system.actions import ym_manager
                ym_manager.duck(factor)
            except Exception as e:
                logger.debug("YandexMusic duck skipped: %s", e)

    def _restore_async(self, generation: int | None = None):
        with self._io_lock:
            if generation is not None and generation != self._generation:
                return
            if not self.saved_volumes and not self._saved_app_volumes:
                return

            try:
                CoInitialize()
                sessions = AudioUtilities.GetAllSessions()

                for session in sessions:
                    process = session.Process
                    if not process:
                        continue
                    name = process.name().lower()
                    saved_vol = self.saved_volumes.get(process.pid)
                    if saved_vol is None and name in self._saved_app_volumes:
                        try:
                            volume = session._ctl.QueryInterface(ISimpleAudioVolume)
                            if float(volume.GetMasterVolume()) < self._saved_app_volumes[name] * 0.5:
                                saved_vol = self._saved_app_volumes[name]
                        except Exception:
                            saved_vol = None
                    if saved_vol is not None:
                        try:
                            volume = session._ctl.QueryInterface(ISimpleAudioVolume)
                            volume.SetMasterVolume(saved_vol, None)
                        except Exception as e:
                            logger.debug("Session volume restore failed (pid=%s): %s", process.pid, e)

                self.saved_volumes.clear()
                self._saved_app_volumes.clear()
            except Exception as e:
                logger.warning("[Volume Ducker Error]: %s", e)
            finally:
                try:
                    CoUninitialize()
                except Exception as e:
                    logger.debug("CoUninitialize restore skipped: %s", e)

    def restore(self):
        with self._lock:
            if self._duck_count > 0:
                self._duck_count -= 1
            if self._duck_count == 0:
                self._generation += 1
                gen = self._generation
                self._watch_stop_event.set()
                threading.Thread(target=self._restore_async, args=(gen,), daemon=True).start()
                try:
                    from core.system.actions import ym_manager
                    ym_manager.unduck()
                except Exception as e:
                    logger.debug("YandexMusic unduck skipped in restore: %s", e)

    def force_restore(self):
        with self._lock:
            self._duck_count = 0
            self._generation += 1
            gen = self._generation
            self._watch_stop_event.set()
            threading.Thread(target=self._restore_async, args=(gen,), daemon=True).start()
            try:
                from core.system.actions import ym_manager
                ym_manager.unduck()
            except Exception as e:
                logger.debug("YandexMusic unduck skipped in force_restore: %s", e)
