import os
import re
import shutil
import subprocess
import threading
from core.logger import get_logger

logger = get_logger("volume_ducker_linux")

try:
    import pulsectl
    _HAS_PULSECTL = True
except ImportError:
    pulsectl = None
    _HAS_PULSECTL = False

_SKIP_BINARIES = ("akira", "python", "pycharm")


class VolumeDucker:
    """
    Приглушение фоновых аудиопотоков на Linux (PulseAudio / PipeWire-Pulse).
    Использует pulsectl (если установлен) или pactl list sink-inputs / set-sink-input-volume.
    Отслеживает пересоздание потоков (например, переключение треков в Spotify) во время речи.
    """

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
        self._pactl_path = shutil.which("pactl")

    @staticmethod
    def _should_skip_stream(pid_str: str, binary: str, app_name: str, current_pid: int) -> bool:
        try:
            if pid_str and int(pid_str) == current_pid:
                return True
        except ValueError:
            pass
        combined = f"{binary} {app_name}".lower()
        return any(tok in combined for tok in _SKIP_BINARIES)

    @staticmethod
    def _stream_app_key(binary: str, app_name: str) -> str:
        norm = f"{binary}|{app_name}".strip().lower()
        return norm if norm != "|" else ""

    def _duck_via_pulsectl(self, factor: float) -> bool:
        if not _HAS_PULSECTL:
            return False
        current_pid = os.getpid()
        with pulsectl.Pulse("akira-volume-ducker") as pulse:
            for si in pulse.sink_input_list():
                props = getattr(si, "proplist", {}) or {}
                pid_str = str(props.get("application.process.id", ""))
                binary = str(props.get("application.process.binary", ""))
                app_name = str(props.get("application.name", getattr(si, "name", "")))
                if self._should_skip_stream(pid_str, binary, app_name, current_pid):
                    continue
                cur_vol = float(getattr(si.volume, "value_flat", 1.0))
                app_key = self._stream_app_key(binary, app_name)
                is_new = si.index not in self.saved_volumes
                if is_new:
                    if app_key and app_key in self._saved_app_volumes and cur_vol <= max(0.15, self._saved_app_volumes[app_key] * factor + 0.06):
                        self.saved_volumes[si.index] = self._saved_app_volumes[app_key]
                    else:
                        self.saved_volumes[si.index] = cur_vol
                        if app_key and cur_vol > 0.15:
                            self._saved_app_volumes[app_key] = cur_vol
                orig_vol = self.saved_volumes[si.index]
                target_vol = max(0.01, min(1.5, orig_vol * factor))
                if is_new or cur_vol > target_vol + 0.06:
                    pulse.volume_set_all_chans(si, target_vol)
        return True

    def _restore_via_pulsectl(self) -> bool:
        if not _HAS_PULSECTL:
            return False
        with pulsectl.Pulse("akira-volume-ducker") as pulse:
            for si in pulse.sink_input_list():
                props = getattr(si, "proplist", {}) or {}
                binary = str(props.get("application.process.binary", ""))
                app_name = str(props.get("application.name", getattr(si, "name", "")))
                app_key = self._stream_app_key(binary, app_name)
                restore_vol = self.saved_volumes.get(si.index)
                if restore_vol is None and app_key and app_key in self._saved_app_volumes:
                    cur_vol = float(getattr(si.volume, "value_flat", 1.0))
                    if cur_vol < self._saved_app_volumes[app_key] * 0.5:
                        restore_vol = self._saved_app_volumes[app_key]
                if restore_vol is not None:
                    try:
                        pulse.volume_set_all_chans(si, restore_vol)
                    except Exception as e:
                        logger.debug("pulsectl restore skipped for sink %s: %s", si.index, e)
        self.saved_volumes.clear()
        self._saved_app_volumes.clear()
        return True

    def _list_pactl_sink_inputs(self) -> list[dict]:
        if not self._pactl_path:
            self._pactl_path = shutil.which("pactl")
        if not self._pactl_path:
            return []
        env = os.environ.copy()
        env["LC_ALL"] = "C"
        res = subprocess.run(
            [self._pactl_path, "list", "sink-inputs"],
            capture_output=True,
            text=True,
            env=env,
            timeout=2.0,
        )
        if res.returncode != 0:
            return []

        items = []
        cur = None
        for line in res.stdout.splitlines():
            m_id = re.match(r"^Sink Input #(\d+)", line.strip())
            if m_id:
                if cur:
                    items.append(cur)
                cur = {"id": int(m_id.group(1)), "vol_pct": 100, "pid": "", "binary": "", "name": ""}
                continue
            if not cur:
                continue
            s = line.strip()
            if s.startswith("Volume:"):
                pct_matches = re.findall(r"(\d+)%", s)
                if pct_matches:
                    cur["vol_pct"] = int(pct_matches[0])
            elif s.startswith("application.process.id"):
                m = re.search(r'"([^"]*)"', s)
                if m:
                    cur["pid"] = m.group(1)
            elif s.startswith("application.process.binary"):
                m = re.search(r'"([^"]*)"', s)
                if m:
                    cur["binary"] = m.group(1)
            elif s.startswith("application.name"):
                m = re.search(r'"([^"]*)"', s)
                if m:
                    cur["name"] = m.group(1)
        if cur:
            items.append(cur)
        return items

    def _duck_via_pactl(self, factor: float):
        inputs = self._list_pactl_sink_inputs()
        if not inputs or not self._pactl_path:
            return
        current_pid = os.getpid()
        for item in inputs:
            if self._should_skip_stream(item["pid"], item["binary"], item["name"], current_pid):
                continue
            idx = item["id"]
            cur_pct = int(item["vol_pct"])
            app_key = self._stream_app_key(item["binary"], item["name"])
            is_new = idx not in self.saved_volumes
            if is_new:
                saved_app_pct = self._saved_app_volumes.get(app_key) if app_key else None
                if saved_app_pct is not None and cur_pct <= max(15, int(round(saved_app_pct * factor)) + 6):
                    self.saved_volumes[idx] = saved_app_pct
                else:
                    self.saved_volumes[idx] = cur_pct
                    if app_key and cur_pct > 15:
                        self._saved_app_volumes[app_key] = cur_pct
            orig_pct = self.saved_volumes[idx]
            target_pct = max(1, min(150, int(round(orig_pct * factor))))
            if is_new or cur_pct > target_pct + 6:
                try:
                    subprocess.run(
                        [self._pactl_path, "set-sink-input-volume", str(idx), f"{target_pct}%"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=1.5,
                    )
                except Exception as e:
                    logger.debug("pactl duck failed for sink %s: %s", idx, e)

    def _restore_via_pactl(self):
        if not self._pactl_path:
            self._pactl_path = shutil.which("pactl")
        if not self._pactl_path:
            self.saved_volumes.clear()
            self._saved_app_volumes.clear()
            return
        restore_map = dict(self.saved_volumes)
        if self._saved_app_volumes:
            for item in self._list_pactl_sink_inputs():
                idx = item["id"]
                if idx in restore_map:
                    continue
                app_key = self._stream_app_key(item["binary"], item["name"])
                if app_key and app_key in self._saved_app_volumes:
                    orig_pct = int(self._saved_app_volumes[app_key])
                    if int(item["vol_pct"]) < orig_pct * 0.5:
                        restore_map[idx] = orig_pct
        for idx, orig_pct in restore_map.items():
            pct_val = int(round(orig_pct * 100)) if isinstance(orig_pct, float) and orig_pct <= 1.5 else int(orig_pct)
            try:
                subprocess.run(
                    [self._pactl_path, "set-sink-input-volume", str(idx), f"{max(0, min(150, pct_val))}%"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                )
            except Exception as e:
                logger.debug("pactl restore failed for sink %s: %s", idx, e)
        self.saved_volumes.clear()
        self._saved_app_volumes.clear()

    def _duck_async(self, factor=0.05, generation: int | None = None):
        with self._io_lock:
            if generation is not None and generation != self._generation:
                return
            try:
                if not self._duck_via_pulsectl(factor):
                    self._duck_via_pactl(factor)
            except Exception as e:
                logger.warning("[Volume Ducker Error]: %s", e)

    def _watch_ducked_streams(self, generation: int, factor: float):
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
                    args=(gen, self._active_factor),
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
                if not self._restore_via_pulsectl():
                    self._restore_via_pactl()
            except Exception as e:
                logger.warning("[Volume Ducker Error]: %s", e)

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
