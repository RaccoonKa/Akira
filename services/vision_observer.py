import base64
from collections import deque
import ctypes
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

import cv2
import numpy as np

from core.logger import get_logger, sanitize_log_text
from core.utils.config import get_api_key, load_config
from core.utils.platform_utils import open_video_capture
from services.usage_tracker import get_usage_tracker

logger = get_logger("vision_observer")

VISION_DISABLED_REPLY = (
    "Моё «Живое зрение» сейчас отключено в настройках ради твоей приватности. "
    "Включи тумблер «Живое зрение» в разделе камеры в настройках, и я сразу посмотрю!"
)
VISION_NO_ROUTERAI_REPLY = (
    "Для «Живого зрения» нужен подключённый RouterAI — подключи ключ в настройках, и я смогу видеть через камеру."
)
VISION_NO_CAMERA_REPLY = (
    "Не удалось получить картинку с веб-камеры — проверь, что она подключена и не занята другим приложением."
)
VISION_DARK_FRAME_REPLY = (
    "В кадре сейчас совсем темно или закрыта шторка веб-камеры — ничего не могу разглядеть."
)

HIGH_DETAIL_MARKERS = (
    "прочитай",
    "прочти",
    "что тут написано",
    "что там написано",
    "что написано",
    "написано на",
    "что на экране",
    "на экране",
    "на листе",
    "на бумаг",
    "на этикетк",
    "этикетк",
    "посмотри поближе",
    "разбери",
    "какой текст",
    "текст",
    "что за предмет у меня в руках",
    "что у меня в руках",
    "у меня в руках",
    "в руках",
    "держи",
    "держу",
    "на упаковк",
    "штрихкод",
    "qr",
    "код на",
    "схем",
    "мелк",
)

MOTION_VISION_MARKERS = (
    "что сейчас было",
    "что промелькнуло",
    "что там мелькнуло",
    "что мелькнуло",
    "что я только что показал",
    "что я только что показала",
    "что я только что убрал",
    "что я только что убрала",
    "только что показал",
    "только что показала",
    "только что убрал",
    "только что убрала",
    "что это было",
    "что пролетело",
    "что упало",
    "кто прошёл",
    "кто прошел",
)

BASE64_IMAGE_REGEX = re.compile(
    r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+",
    re.IGNORECASE,
)


def strip_base64_images_from_text(text: str) -> str:
    if not text:
        return ""
    cleaned = BASE64_IMAGE_REGEX.sub("[image omitted]", str(text))
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def select_vision_detail_mode(query: str) -> str:
    low = str(query or "").strip().lower()
    if any(marker in low for marker in HIGH_DETAIL_MARKERS):
        return "high"
    return "low"


def is_motion_vision_query(query: str) -> bool:
    low = str(query or "").strip().lower()
    return any(marker in low for marker in MOTION_VISION_MARKERS)


def _to_grayscale(frame: np.ndarray) -> np.ndarray:
    if frame.ndim == 2:
        return frame
    return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def is_dark_or_covered(frame: np.ndarray | None) -> bool:
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return True
    gray = _to_grayscale(frame)
    mean_val = float(np.mean(gray))
    std_val = float(np.std(gray))
    if std_val < 6.5:
        return True
    if mean_val < 12.0 and std_val < 14.0:
        return True
    return False


def _prepare_watcher_frame(frame: np.ndarray) -> np.ndarray:
    gray = _to_grayscale(frame)
    small = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(small, (5, 5), 0)


def has_significant_scene_change(
    prev_small: np.ndarray | None,
    cur_small: np.ndarray,
    diff_threshold: int = 22,
    changed_ratio_threshold: float = 0.06,
    hist_corr_threshold: float = 0.92,
    brightness_delta_threshold: float = 18.0,
) -> bool:
    if prev_small is None or prev_small.shape != cur_small.shape:
        return True
    diff = cv2.absdiff(prev_small, cur_small)
    changed_ratio = float(np.count_nonzero(diff >= diff_threshold)) / float(diff.size)
    if changed_ratio >= changed_ratio_threshold:
        return True
    mean_delta = abs(float(np.mean(cur_small)) - float(np.mean(prev_small)))
    if mean_delta >= brightness_delta_threshold:
        return True
    hist_prev = cv2.calcHist([prev_small], [0], None, [32], [0, 256])
    hist_cur = cv2.calcHist([cur_small], [0], None, [32], [0, 256])
    cv2.normalize(hist_prev, hist_prev)
    cv2.normalize(hist_cur, hist_cur)
    corr = float(cv2.compareHist(hist_prev, hist_cur, cv2.HISTCMP_CORREL))
    return corr < hist_corr_threshold


def compute_dhash(frame: np.ndarray) -> int:
    gray = _to_grayscale(frame)
    resized = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    diff = resized[:, 1:] > resized[:, :-1]
    bits = 0
    for val in diff.flatten():
        bits = (bits << 1) | int(bool(val))
    return bits


def dhash_distance(hash_a: int, hash_b: int) -> int:
    return (int(hash_a) ^ int(hash_b)).bit_count()


def encode_frame_jpeg_data_url(frame: np.ndarray, detail: str = "low") -> str:
    is_high = str(detail or "low").strip().lower() == "high"
    max_w, max_h = (1280, 720) if is_high else (640, 360)
    quality = 85 if is_high else 70

    h, w = frame.shape[:2]
    scale = min(1.0, float(max_w) / max(1, w), float(max_h) / max(1, h))
    if scale < 1.0:
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
    else:
        resized = frame

    ok, encoded = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok or encoded is None:
        raise ValueError("Failed to encode frame as JPEG")
    b64 = base64.b64encode(encoded.tobytes()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def get_system_idle_seconds() -> float:
    if sys.platform == "win32":
        try:
            class _LastInputInfo(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

            info = _LastInputInfo()
            info.cbSize = ctypes.sizeof(_LastInputInfo)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
                tick_count = ctypes.windll.kernel32.GetTickCount()
                return max(0.0, float(tick_count - info.dwTime) / 1000.0)
        except Exception as exc:
            logger.debug("Windows idle time query failed: %s", exc)
        return 0.0

    xprintidle = shutil.which("xprintidle")
    if xprintidle:
        try:
            out = subprocess.check_output([xprintidle], text=True, timeout=0.5).strip()
            return max(0.0, float(int(out)) / 1000.0)
        except Exception as exc:
            logger.debug("xprintidle query failed: %s", exc)
    return 0.0


class VisionObserver:
    def __init__(
        self,
        camera_index: int = 0,
        poll_interval_sec: float = 0.3,
        ring_refresh_sec: float = 1.5,
        ambient_cooldown_sec: float = 25.0,
        tray_cooldown_sec: float = 60.0,
        max_ambient_per_hour: int = 60,
        scene_ttl_sec: float = 240.0,
        idle_pause_sec: float = 300.0,
        dhash_threshold: int = 8,
    ):
        self.camera_index = int(camera_index)
        self.poll_interval_sec = float(poll_interval_sec)
        self.ring_refresh_sec = float(ring_refresh_sec)
        self.ambient_cooldown_sec = float(ambient_cooldown_sec)
        self.tray_cooldown_sec = float(tray_cooldown_sec)
        self.max_ambient_per_hour = int(max_ambient_per_hour)
        self.scene_ttl_sec = float(scene_ttl_sec)
        self.idle_pause_sec = float(idle_pause_sec)
        self.dhash_threshold = int(dhash_threshold)

        self._main_window = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.RLock()
        self._camera_lock = threading.RLock()
        self._own_cap = None

        self._ring_lock = threading.Lock()
        self._ring_buffer: deque[tuple[float, np.ndarray]] = deque(maxlen=4)
        self._last_ring_ts: float = 0.0
        self._prev_ring_small: np.ndarray | None = None
        self._prev_ambient_small: np.ndarray | None = None

        self._state_lock = threading.Lock()
        self._scene_context: str = ""
        self._scene_context_ts: float = 0.0
        self._last_ambient_call_ts: float = 0.0
        self._recent_dhashes: deque[int] = deque(maxlen=3)
        self._ambient_sent_timestamps: deque[float] = deque()

    def attach_main_window(self, main_window: Any) -> None:
        self._main_window = main_window

    def is_running(self) -> bool:
        with self._lifecycle_lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        cfg = load_config()
        if not bool(cfg.get("live_vision_enabled", False)):
            return False
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._observer_loop,
                name="VisionObserverThread",
                daemon=True,
            )
            self._thread.start()
            logger.info("VisionObserver started (ambient=%s)", bool(cfg.get("live_vision_ambient_enabled", False)))
            return True

    def stop(self, timeout: float = 2.0) -> None:
        with self._lifecycle_lock:
            self._stop_event.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._release_own_capture()
        with self._ring_lock:
            self._ring_buffer.clear()
            self._prev_ring_small = None
            self._prev_ambient_small = None
            self._last_ring_ts = 0.0

    def sync_with_config(self, cfg: dict | None = None) -> None:
        data = cfg if isinstance(cfg, dict) else load_config()
        enabled = bool(data.get("live_vision_enabled", False))
        if enabled:
            self.start()
        else:
            self.stop()
            with self._state_lock:
                self._scene_context = ""
                self._scene_context_ts = 0.0

    def _release_own_capture(self) -> None:
        with self._camera_lock:
            if self._own_cap is not None:
                try:
                    self._own_cap.release()
                except Exception as exc:
                    logger.debug("VisionObserver capture release failed: %s", exc)
                self._own_cap = None

    def _get_shared_vision_thread(self):
        win = self._main_window
        if win is None:
            return None
        vt = getattr(win, "vision_thread", None)
        if vt is not None and hasattr(vt, "isRunning"):
            try:
                if vt.isRunning():
                    return vt
            except Exception:
                return None
        return None

    def _read_from_shared_or_camera(self, keep_open: bool = False) -> np.ndarray | None:
        vt = self._get_shared_vision_thread()
        if vt is not None:
            self._release_own_capture()
            if hasattr(vt, "get_latest_frame"):
                frame = vt.get_latest_frame(max_age_sec=3.0)
                if frame is not None:
                    return frame
            raw = getattr(vt, "current_frame", None)
            return raw.copy() if isinstance(raw, np.ndarray) and raw.size > 0 else None

        with self._camera_lock:
            if keep_open:
                if self._own_cap is None or not self._own_cap.isOpened():
                    cap = open_video_capture(self.camera_index)
                    if not cap.isOpened():
                        return None
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                    self._own_cap = cap
                    for _ in range(2):
                        cap.read()
                ret, frame = self._own_cap.read()
                if not ret or frame is None or frame.size == 0:
                    return None
                return frame.copy()

            cap = open_video_capture(self.camera_index)
            if not cap.isOpened():
                return None
            try:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                frame = None
                for _ in range(3):
                    ret, cand = cap.read()
                    if ret and cand is not None and cand.size > 0:
                        frame = cand
                return frame.copy() if frame is not None else None
            finally:
                try:
                    cap.release()
                except Exception as exc:
                    logger.debug("Temp VisionObserver capture release failed: %s", exc)

    def push_ring_frame(self, frame: np.ndarray, now_mono: float | None = None) -> None:
        if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
            return
        ts = time.monotonic() if now_mono is None else float(now_mono)
        with self._ring_lock:
            self._ring_buffer.append((ts, frame.copy()))
            self._last_ring_ts = ts

    def get_ring_frames(self, count: int = 1, max_age_sec: float = 1.5, now_mono: float | None = None) -> list[np.ndarray]:
        ts = time.monotonic() if now_mono is None else float(now_mono)
        with self._ring_lock:
            if not self._ring_buffer:
                return []
            latest_ts, _ = self._ring_buffer[-1]
            if max_age_sec > 0.0 and (ts - latest_ts) > max_age_sec:
                return []
            if count <= 1:
                return [self._ring_buffer[-1][1].copy()]
            if len(self._ring_buffer) >= 2:
                return [self._ring_buffer[-2][1].copy(), self._ring_buffer[-1][1].copy()]
            return [self._ring_buffer[-1][1].copy()]

    def _is_game_mode_active(self, cfg: dict | None = None) -> bool:
        win = self._main_window
        if win is not None and getattr(win, "is_game_mode", False):
            return True
        data = cfg if isinstance(cfg, dict) else load_config()
        return bool(data.get("is_game_mode", False))

    def _is_user_absent_or_idle(self) -> bool:
        win = self._main_window
        if win is not None:
            if getattr(win, "absence_start_time", None) is not None:
                return True
            pm = getattr(win, "presence_manager", None)
            if pm is not None and getattr(pm, "is_present", True) is False:
                return True
        if self.idle_pause_sec > 0.0 and get_system_idle_seconds() >= self.idle_pause_sec:
            return True
        return False

    def _is_hidden_to_tray(self) -> bool:
        win = self._main_window
        if win is None:
            return False
        try:
            main_vis = bool(win.isVisible())
            mini = getattr(win, "mini_window", None)
            mini_vis = bool(mini.isVisible()) if mini is not None and hasattr(mini, "isVisible") else False
            return not (main_vis or mini_vis)
        except Exception:
            return False

    def should_pause_ambient(self, cfg: dict | None = None) -> tuple[bool, bool]:
        data = cfg if isinstance(cfg, dict) else load_config()
        if not bool(data.get("live_vision_enabled", False)):
            return True, False
        if self._is_game_mode_active(data):
            return True, False
        if self._is_user_absent_or_idle():
            return True, False
        return False, self._is_hidden_to_tray()

    def _is_ambient_rate_limited(self, now_mono: float, in_tray: bool) -> bool:
        cooldown = self.tray_cooldown_sec if in_tray else self.ambient_cooldown_sec
        with self._state_lock:
            if self._last_ambient_call_ts > 0.0 and (now_mono - self._last_ambient_call_ts) < cooldown:
                return True
            cutoff = now_mono - 3600.0
            while self._ambient_sent_timestamps and self._ambient_sent_timestamps[0] < cutoff:
                self._ambient_sent_timestamps.popleft()
            if len(self._ambient_sent_timestamps) >= self.max_ambient_per_hour:
                return True
            return False

    def _is_dhash_duplicate(self, frame_hash: int) -> bool:
        with self._state_lock:
            for prev_hash in self._recent_dhashes:
                if dhash_distance(frame_hash, prev_hash) <= self.dhash_threshold:
                    return True
            return False

    def _record_ambient_sent(self, frame_hash: int, description: str, now_mono: float) -> None:
        clean_desc = strip_base64_images_from_text(description)
        with self._state_lock:
            self._last_ambient_call_ts = now_mono
            self._ambient_sent_timestamps.append(now_mono)
            self._recent_dhashes.append(frame_hash)
            if clean_desc:
                self._scene_context = clean_desc[:220]
                self._scene_context_ts = now_mono

    def get_fresh_scene_context(self, cfg: dict | None = None, now_mono: float | None = None) -> str:
        data = cfg if isinstance(cfg, dict) else load_config()
        if not bool(data.get("live_vision_enabled", False)):
            return ""
        ts = time.monotonic() if now_mono is None else float(now_mono)
        with self._state_lock:
            if not self._scene_context:
                return ""
            if (ts - self._scene_context_ts) > self.scene_ttl_sec:
                self._scene_context = ""
                return ""
            return self._scene_context

    def _get_llm_provider(self):
        win = self._main_window
        parser = getattr(win, "command_parser", None) if win is not None else None
        return getattr(parser, "llm", None) if parser is not None else None

    def process_ambient_frame(
        self,
        frame: np.ndarray,
        cfg: dict | None = None,
        now_mono: float | None = None,
        llm=None,
    ) -> str | None:
        data = cfg if isinstance(cfg, dict) else load_config()
        if not bool(data.get("live_vision_enabled", False)):
            return None

        ts = time.monotonic() if now_mono is None else float(now_mono)
        paused, in_tray = self.should_pause_ambient(data)
        if paused:
            return None

        cur_small = _prepare_watcher_frame(frame)
        ring_changed = has_significant_scene_change(self._prev_ring_small, cur_small)

        if ring_changed or (ts - self._last_ring_ts) >= self.ring_refresh_sec:
            self.push_ring_frame(frame, now_mono=ts)
            self._prev_ring_small = cur_small

        if not bool(data.get("live_vision_ambient_enabled", False)):
            return None

        if is_dark_or_covered(frame):
            return None

        if not has_significant_scene_change(self._prev_ambient_small, cur_small):
            return None

        if self._is_ambient_rate_limited(ts, in_tray=in_tray):
            return None

        frame_hash = compute_dhash(frame)
        if self._is_dhash_duplicate(frame_hash):
            self._prev_ambient_small = cur_small
            return None

        tracker = get_usage_tracker()
        budget_ok, _ = tracker.check_budget(source="vision_ambient", cfg=data)
        if not budget_ok:
            return None

        api_key = get_api_key("routerai", cfg=data) or get_api_key("openrouter", cfg=data)
        if not api_key:
            return None

        target_llm = llm if llm is not None else self._get_llm_provider()
        if target_llm is None or not hasattr(target_llm, "call_vision_raw"):
            return None

        data_url = encode_frame_jpeg_data_url(frame, detail="low")
        ambient_prompt = (
            "Опиши происходящее на фото с веб-камеры ровно в одной короткой фактической строке "
            "на русском языке (до 15–20 слов). Без приветствий, без домыслов, только факты."
        )
        try:
            desc = target_llm.call_vision_raw(
                prompt_text=ambient_prompt,
                image_data_urls=[data_url],
                detail="low",
                max_tokens=90,
                temperature=0.2,
                usage_source="vision_ambient",
            )
            desc_clean = strip_base64_images_from_text(str(desc or "")).strip()
            self._prev_ambient_small = cur_small
            self._record_ambient_sent(frame_hash, desc_clean, ts)
            return desc_clean or None
        except Exception as exc:
            logger.debug("Ambient Live Vision call skipped: %s", sanitize_log_text(exc))
            return None

    def _observer_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                cfg = load_config()
                if not bool(cfg.get("live_vision_enabled", False)):
                    self._release_own_capture()
                    break

                paused, _ = self.should_pause_ambient(cfg)
                if paused:
                    self._release_own_capture()
                    self._stop_event.wait(0.6)
                    continue

                frame = self._read_from_shared_or_camera(keep_open=True)
                if frame is not None:
                    self.process_ambient_frame(frame, cfg=cfg)
            except Exception as exc:
                logger.debug("VisionObserver tick warning: %s", sanitize_log_text(exc))

            self._stop_event.wait(self.poll_interval_sec)

        self._release_own_capture()

    def inspect_scene(
        self,
        user_query: str,
        llm=None,
        cfg: dict | None = None,
        source: str = "compact",
        is_voice: bool = False,
    ) -> tuple[bool, str]:
        data = cfg if isinstance(cfg, dict) else load_config()
        if not bool(data.get("live_vision_enabled", False)):
            return False, VISION_DISABLED_REPLY

        api_key = get_api_key("routerai", cfg=data) or get_api_key("openrouter", cfg=data)
        if not api_key:
            return False, VISION_NO_ROUTERAI_REPLY

        tracker = get_usage_tracker()
        budget_ok, budget_msg = tracker.check_budget(source="vision", cfg=data)
        if not budget_ok:
            tracker.notify_budget_alert(budget_msg)
            return False, budget_msg

        motion_mode = is_motion_vision_query(user_query)
        detail = "low" if motion_mode else select_vision_detail_mode(user_query)

        frames: list[np.ndarray] = []
        if motion_mode:
            frames = self.get_ring_frames(count=2, max_age_sec=3.0)
            if len(frames) < 2:
                fresh = self._read_from_shared_or_camera(keep_open=False)
                if fresh is not None:
                    frames.append(fresh)
        else:
            frames = self.get_ring_frames(count=1, max_age_sec=self.ring_refresh_sec)
            if not frames:
                fresh = self._read_from_shared_or_camera(keep_open=False)
                if fresh is not None:
                    self.push_ring_frame(fresh)
                    frames = [fresh]

        if not frames:
            return False, VISION_NO_CAMERA_REPLY

        if all(is_dark_or_covered(f) for f in frames):
            return False, VISION_DARK_FRAME_REPLY

        data_urls = [encode_frame_jpeg_data_url(f, detail=detail) for f in frames[:2]]
        target_llm = llm if llm is not None else self._get_llm_provider()
        if target_llm is None or not hasattr(target_llm, "ask_vision"):
            return False, VISION_NO_ROUTERAI_REPLY

        max_tokens = 360 if detail == "high" else 220
        answer = target_llm.ask_vision(
            user_text=user_query,
            image_data_urls=data_urls,
            detail=detail,
            max_tokens=max_tokens,
            temperature=0.2,
            source=source,
            is_voice=is_voice,
        )
        return True, str(answer or "").strip()


_shared_vision_observer: VisionObserver | None = None
_observer_lock = threading.Lock()


def get_vision_observer() -> VisionObserver:
    global _shared_vision_observer
    if _shared_vision_observer is None:
        with _observer_lock:
            if _shared_vision_observer is None:
                _shared_vision_observer = VisionObserver()
    return _shared_vision_observer
