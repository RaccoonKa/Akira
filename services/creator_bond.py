import datetime
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from core.logger import get_logger
from core.utils.config import (
    get_hub_base_url,
    get_hub_request_headers,
    get_user_data_path,
    load_config,
)

logger = get_logger("creator_bond")

AFFECT_GET_TIMEOUT_SEC = 2.5
AFFECT_POST_TIMEOUT_SEC = 3.0
AFFECT_CACHE_TTL_SEC = 75.0
EYE_FATIGUE_COOLDOWN_SEC = 1800.0
LATE_NIGHT_WORK_COOLDOWN_SEC = 2700.0
EYE_FATIGUE_ACTIVE_WINDOW_SEC = 1800.0
JOURNAL_MENTION_COOLDOWN_SEC = 5 * 86400.0

CREATOR_AFFECT_DEFAULTS: dict[str, Any] = {
    "warmth": 0.80,
    "worry": 0.12,
    "closeness": 0.82,
    "playfulness": 0.72,
    "cautious_turns": 0,
    "last_reason": "",
}

CREATOR_AFFECT_BOUNDS: dict[str, tuple[float, float]] = {
    "warmth": (0.25, 1.00),
    "worry": (0.00, 1.00),
    "closeness": (0.40, 1.00),
    "playfulness": (0.10, 1.00),
}

CREATOR_MAX_CAUTIOUS = 5

FRIENDLY_AFFECT_DEFAULTS: dict[str, Any] = {
    "warmth": 0.50,
    "worry": 0.08,
    "closeness": 0.42,
    "playfulness": 0.60,
    "cautious_turns": 0,
    "last_reason": "",
}

FRIENDLY_AFFECT_BOUNDS: dict[str, tuple[float, float]] = {
    "warmth": (0.25, 0.65),
    "worry": (0.00, 0.50),
    "closeness": (0.20, 0.60),
    "playfulness": (0.15, 0.75),
}

FRIENDLY_MAX_CAUTIOUS = 2

DEFAULT_AFFECT_STATE: dict[str, Any] = {
    "is_developer": True,
    "affect": dict(CREATOR_AFFECT_DEFAULTS),
    "intimate_facts": [],
    "has_private_journal": False,
    "soft_sabotage_recommended": False,
    "last_journal_mention_at": 0.0,
}

JOURNAL_MENTION_RE = re.compile(
    r"(дневник\w*|запис\w*\s+в\s+(свой\s+)?дневник|черкну\s+пару\s+строк\s+для\s+себя)",
    re.IGNORECASE,
)

FATIGUE_TEXT_RE = re.compile(
    r"(устал\w*|выдох\w*|нет\s+сил|глаза\s+(болят|устали|слипаются)|"
    r"хочу\s+спать|выгорел\w*|не\s+выспал\w*|голова\s+болит|переутомил\w*)",
    re.IGNORECASE,
)


def _clamp_affect_dict(raw_affect: dict[str, Any] | None, *, is_developer: bool) -> dict[str, Any]:
    defaults = CREATOR_AFFECT_DEFAULTS if is_developer else FRIENDLY_AFFECT_DEFAULTS
    bounds = CREATOR_AFFECT_BOUNDS if is_developer else FRIENDLY_AFFECT_BOUNDS
    max_cautious = CREATOR_MAX_CAUTIOUS if is_developer else FRIENDLY_MAX_CAUTIOUS

    result = dict(defaults)
    if not isinstance(raw_affect, dict):
        return result

    for key, (lo, hi) in bounds.items():
        if key in raw_affect:
            try:
                val = float(raw_affect[key])
                result[key] = round(max(lo, min(hi, val)), 4)
            except (TypeError, ValueError):
                pass
    if "cautious_turns" in raw_affect:
        try:
            result["cautious_turns"] = max(0, min(max_cautious, int(raw_affect["cautious_turns"])))
        except (TypeError, ValueError):
            pass
    if "last_reason" in raw_affect:
        result["last_reason"] = str(raw_affect.get("last_reason") or "").strip()[:180]
    return result


class CreatorBondManager:
    """Thread-safe dual-contour affect manager for creator bond and friendly companion mode."""

    def __init__(
        self,
        cache_path: str | Path | None = None,
        cache_ttl_sec: float = AFFECT_CACHE_TTL_SEC,
        eye_fatigue_cooldown_sec: float = EYE_FATIGUE_COOLDOWN_SEC,
        late_night_cooldown_sec: float = LATE_NIGHT_WORK_COOLDOWN_SEC,
    ):
        self._lock = threading.RLock()
        self._explicit_cache_path = Path(cache_path) if cache_path is not None else None
        self._cache_ttl_sec = float(cache_ttl_sec)
        self._eye_fatigue_cooldown_sec = float(eye_fatigue_cooldown_sec)
        self._late_night_cooldown_sec = float(late_night_cooldown_sec)
        self._state: dict[str, Any] | None = None
        self._friendly_state: dict[str, Any] | None = None
        self._last_fetch_mono: float = 0.0
        self._refresh_in_flight: bool = False
        self._last_eye_fatigue_mono: float = 0.0
        self._last_eye_fatigue_wall: float = 0.0
        self._last_friendly_eye_fatigue_mono: float = 0.0
        self._last_late_night_mono: float = 0.0
        self._last_late_night_wall: float = 0.0
        self._soft_return_hint_pending: bool = False

    def get_cache_path(self) -> Path:
        if self._explicit_cache_path is not None:
            return self._explicit_cache_path
        return Path(get_user_data_path("private", "creator_bond_state.json"))

    def get_friendly_cache_path(self) -> Path:
        if self._explicit_cache_path is not None:
            return self._explicit_cache_path.with_name(f"{self._explicit_cache_path.stem}_friendly.json")
        return Path(get_user_data_path("private", "friendly_bond_state.json"))

    @staticmethod
    def _resolve_is_developer(is_developer: bool | None, cfg: dict[str, Any] | None = None) -> bool:
        if is_developer is not None:
            return bool(is_developer)
        if isinstance(cfg, dict) and "is_developer" in cfg:
            return bool(cfg.get("is_developer", False))
        try:
            return bool(load_config().get("is_developer", False))
        except Exception:
            return False

    @staticmethod
    def _normalize_payload(
        raw: dict[str, Any] | None,
        prev_journal_mention_at: float = 0.0,
    ) -> dict[str, Any]:
        base = {
            "is_developer": True,
            "affect": _clamp_affect_dict(None, is_developer=True),
            "intimate_facts": [],
            "has_private_journal": False,
            "soft_sabotage_recommended": False,
            "last_journal_mention_at": max(0.0, float(prev_journal_mention_at or 0.0)),
        }
        if not isinstance(raw, dict):
            return base
        base["affect"] = _clamp_affect_dict(raw.get("affect"), is_developer=True)
        facts_in = raw.get("intimate_facts")
        if isinstance(facts_in, list):
            clean_facts = []
            for item in facts_in:
                if isinstance(item, dict) and str(item.get("insight") or "").strip():
                    clean_facts.append({
                        "id": item.get("id"),
                        "category": str(item.get("category") or "").strip()[:40],
                        "insight": str(item.get("insight") or "").strip()[:240],
                    })
            base["intimate_facts"] = clean_facts[:8]
        if "has_private_journal" in raw:
            base["has_private_journal"] = bool(raw.get("has_private_journal"))
        elif isinstance(raw.get("latest_journal"), dict) and str(raw["latest_journal"].get("entry") or "").strip():
            base["has_private_journal"] = True
        base["soft_sabotage_recommended"] = bool(raw.get("soft_sabotage_recommended", False))
        if "last_journal_mention_at" in raw:
            try:
                base["last_journal_mention_at"] = max(
                    base["last_journal_mention_at"],
                    float(raw.get("last_journal_mention_at") or 0.0),
                )
            except (TypeError, ValueError):
                pass
        return base

    @staticmethod
    def _normalize_friendly_state(raw: dict[str, Any] | None) -> dict[str, Any]:
        updated_at = 0.0
        affect_raw = None
        if isinstance(raw, dict):
            affect_raw = raw.get("affect")
            try:
                updated_at = max(0.0, float(raw.get("updated_at") or 0.0))
            except (TypeError, ValueError):
                updated_at = 0.0
        return {
            "is_developer": False,
            "affect": _clamp_affect_dict(affect_raw, is_developer=False),
            "updated_at": updated_at,
        }

    def _read_disk_cache_locked(self) -> dict[str, Any] | None:
        path = self.get_cache_path()
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                had_legacy_journal = "latest_journal" in raw
                normalized = self._normalize_payload(raw)
                if had_legacy_journal:
                    self._write_disk_cache_locked(normalized)
                return normalized
        except Exception as exc:
            logger.debug("CreatorBond disk cache read failed (%s): %s", path, exc)
        return None

    def _write_disk_cache_locked(self, data: dict[str, Any]) -> None:
        path = self.get_cache_path()
        sanitized = dict(data)
        sanitized.pop("latest_journal", None)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(sanitized, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, path)
        except Exception as exc:
            logger.debug("CreatorBond disk cache write failed (%s): %s", path, exc)

    def _read_friendly_cache_locked(self) -> dict[str, Any]:
        path = self.get_friendly_cache_path()
        if not path.exists():
            return self._normalize_friendly_state(None)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return self._normalize_friendly_state(raw)
        except Exception as exc:
            logger.debug("FriendlyBond disk cache read failed (%s): %s", path, exc)
        return self._normalize_friendly_state(None)

    def _write_friendly_cache_locked(self, data: dict[str, Any]) -> None:
        path = self.get_friendly_cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, path)
        except Exception as exc:
            logger.debug("FriendlyBond disk cache write failed (%s): %s", path, exc)

    def _ensure_friendly_state_locked(self) -> dict[str, Any]:
        if self._friendly_state is None:
            self._friendly_state = self._read_friendly_cache_locked()
        return self._friendly_state

    def _decay_friendly_toward_baseline_locked(self, state: dict[str, Any], now_wall: float) -> None:
        affect = state["affect"]
        prev_ts = float(state.get("updated_at") or 0.0)
        elapsed_hours = max(0.0, (now_wall - prev_ts) / 3600.0) if prev_ts > 0.0 else 0.0
        step = min(1.0, 0.20 + elapsed_hours * 0.25)
        for key in ("warmth", "worry", "closeness", "playfulness"):
            base_val = float(FRIENDLY_AFFECT_DEFAULTS[key])
            cur_val = float(affect.get(key, base_val))
            affect[key] = cur_val + (base_val - cur_val) * step
        cautious = int(affect.get("cautious_turns", 0) or 0)
        if cautious > 0:
            affect["cautious_turns"] = max(0, cautious - (2 if elapsed_hours >= 2.0 else 1))
        state["affect"] = _clamp_affect_dict(affect, is_developer=False)
        state["updated_at"] = now_wall

    def get_friendly_state(self, now_wall: float | None = None) -> dict[str, Any]:
        ts = float(now_wall) if now_wall is not None else time.time()
        with self._lock:
            state = self._ensure_friendly_state_locked()
            prev_ts = float(state.get("updated_at") or 0.0)
            if prev_ts > 0.0 and (ts - prev_ts) >= 1800.0:
                self._decay_friendly_toward_baseline_locked(state, ts)
                self._write_friendly_cache_locked(state)
            return {
                "is_developer": False,
                "affect": dict(state["affect"]),
                "updated_at": float(state.get("updated_at") or 0.0),
            }

    def update_friendly_affect(
        self,
        *,
        warmth_delta: float = 0.0,
        worry_delta: float = 0.0,
        closeness_delta: float = 0.0,
        playfulness_delta: float = 0.0,
        cautious_delta: int = 0,
        reason: str = "",
        now_wall: float | None = None,
    ) -> dict[str, Any]:
        ts = float(now_wall) if now_wall is not None else time.time()
        with self._lock:
            state = self._ensure_friendly_state_locked()
            affect = dict(state["affect"])
            affect["warmth"] = float(affect.get("warmth", 0.50)) + float(warmth_delta)
            affect["worry"] = float(affect.get("worry", 0.08)) + float(worry_delta)
            affect["closeness"] = float(affect.get("closeness", 0.42)) + float(closeness_delta)
            affect["playfulness"] = float(affect.get("playfulness", 0.60)) + float(playfulness_delta)
            affect["cautious_turns"] = int(affect.get("cautious_turns", 0)) + int(cautious_delta)
            if reason:
                affect["last_reason"] = str(reason).strip()[:180]
            state["affect"] = _clamp_affect_dict(affect, is_developer=False)
            state["updated_at"] = ts
            self._write_friendly_cache_locked(state)
            return {
                "is_developer": False,
                "affect": dict(state["affect"]),
                "updated_at": ts,
            }

    def observe_friendly_user_text(
        self,
        user_text: str,
        is_game_mode: bool = False,
        now_wall: float | None = None,
    ) -> dict[str, Any]:
        ts = float(now_wall) if now_wall is not None else time.time()
        text = str(user_text or "").strip()
        with self._lock:
            state = self._ensure_friendly_state_locked()
            if not is_game_mode and text and FATIGUE_TEXT_RE.search(text):
                affect = dict(state["affect"])
                affect["worry"] = float(affect.get("worry", 0.08)) + 0.12
                affect["warmth"] = float(affect.get("warmth", 0.50)) + 0.04
                affect["playfulness"] = float(affect.get("playfulness", 0.60)) - 0.08
                affect["cautious_turns"] = int(affect.get("cautious_turns", 0)) + 1
                affect["last_reason"] = "user_fatigue_text"
                state["affect"] = _clamp_affect_dict(affect, is_developer=False)
                state["updated_at"] = ts
                self._write_friendly_cache_locked(state)
            elif text:
                self._decay_friendly_toward_baseline_locked(state, ts)
                self._write_friendly_cache_locked(state)
            return {
                "is_developer": False,
                "affect": dict(state["affect"]),
                "updated_at": float(state.get("updated_at") or 0.0),
            }

    def _update_return_hint_locked(self, state: dict[str, Any]) -> None:
        affect = state.get("affect") if isinstance(state, dict) else {}
        worry = float(affect.get("worry", 0.0) or 0.0)
        cautious = int(affect.get("cautious_turns", 0) or 0)
        if worry >= 0.35 or cautious > 0:
            self._soft_return_hint_pending = True

    def _get_prev_journal_mention_at_locked(self) -> float:
        if isinstance(self._state, dict):
            try:
                return max(0.0, float(self._state.get("last_journal_mention_at") or 0.0))
            except (TypeError, ValueError):
                return 0.0
        disk_data = self._read_disk_cache_locked()
        if isinstance(disk_data, dict):
            try:
                return max(0.0, float(disk_data.get("last_journal_mention_at") or 0.0))
            except (TypeError, ValueError):
                return 0.0
        return 0.0

    def is_journal_mention_window_open(
        self,
        is_developer: bool | None = None,
        now_dt: datetime.datetime | None = None,
        now_wall: float | None = None,
        cfg: dict[str, Any] | None = None,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False
        dt = now_dt if now_dt is not None else datetime.datetime.now()
        minutes = dt.hour * 60 + dt.minute
        in_quiet_window = (minutes >= 21 * 60 + 30) or (minutes <= 2 * 60 + 30)
        if not in_quiet_window:
            return False
        ts = float(now_wall) if now_wall is not None else time.time()
        with self._lock:
            last_mention = self._get_prev_journal_mention_at_locked()
        if last_mention <= 0.0:
            return True
        return (ts - last_mention) >= JOURNAL_MENTION_COOLDOWN_SEC

    def record_assistant_reply(
        self,
        reply_text: str,
        is_developer: bool | None = None,
        cfg: dict[str, Any] | None = None,
        now_wall: float | None = None,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False
        text = str(reply_text or "").strip()
        if not text or not JOURNAL_MENTION_RE.search(text):
            return False
        ts = float(now_wall) if now_wall is not None else time.time()
        with self._lock:
            if self._state is None:
                disk_data = self._read_disk_cache_locked()
                self._state = disk_data if disk_data is not None else self._normalize_payload(None)
            self._state["last_journal_mention_at"] = ts
            self._write_disk_cache_locked(self._state)
        return True

    def fetch_state_blocking(
        self,
        is_developer: bool | None = None,
        cfg: dict[str, Any] | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        if not self._resolve_is_developer(is_developer, cfg):
            return None

        now_mono = time.monotonic()
        with self._lock:
            if (
                not force
                and self._state is not None
                and self._last_fetch_mono > 0.0
                and (now_mono - self._last_fetch_mono) < self._cache_ttl_sec
            ):
                return dict(self._state)

        hub_url = get_hub_base_url(cfg)
        if not hub_url:
            with self._lock:
                if self._state is None:
                    disk_data = self._read_disk_cache_locked()
                    if disk_data is not None:
                        self._state = disk_data
                        self._update_return_hint_locked(disk_data)
                return dict(self._state) if self._state is not None else None

        endpoint = f"{hub_url}/api/affect/state"
        headers = get_hub_request_headers(cfg, include_client_token=True)
        try:
            with httpx.Client(timeout=AFFECT_GET_TIMEOUT_SEC) as client:
                resp = client.get(endpoint, headers=headers)
                if resp.status_code == 200:
                    payload = resp.json()
                    if isinstance(payload, dict) and payload.get("is_developer", True):
                        with self._lock:
                            prev_mention = self._get_prev_journal_mention_at_locked()
                            normalized = self._normalize_payload(payload, prev_journal_mention_at=prev_mention)
                            self._state = normalized
                            self._last_fetch_mono = time.monotonic()
                            self._write_disk_cache_locked(normalized)
                            self._update_return_hint_locked(normalized)
                        return dict(normalized)
        except Exception as exc:
            logger.debug("CreatorBond GET /api/affect/state skipped (%s): %s", endpoint, exc)

        with self._lock:
            if self._state is None:
                disk_data = self._read_disk_cache_locked()
                if disk_data is not None:
                    self._state = disk_data
                    self._update_return_hint_locked(disk_data)
            return dict(self._state) if self._state is not None else None

    def refresh_async(
        self,
        is_developer: bool | None = None,
        cfg: dict[str, Any] | None = None,
        force: bool = False,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False

        now_mono = time.monotonic()
        with self._lock:
            if self._refresh_in_flight:
                return False
            if (
                not force
                and self._state is not None
                and self._last_fetch_mono > 0.0
                and (now_mono - self._last_fetch_mono) < self._cache_ttl_sec
            ):
                return False
            self._refresh_in_flight = True

        def _worker():
            try:
                self.fetch_state_blocking(is_developer=True, cfg=cfg, force=force)
            finally:
                with self._lock:
                    self._refresh_in_flight = False

        threading.Thread(target=_worker, name="CreatorBondRefresh", daemon=True).start()
        return True

    def get_cached_state(
        self,
        is_developer: bool | None = None,
        cfg: dict[str, Any] | None = None,
        trigger_refresh: bool = True,
    ) -> dict[str, Any] | None:
        if not self._resolve_is_developer(is_developer, cfg):
            return None

        with self._lock:
            if self._state is None:
                disk_data = self._read_disk_cache_locked()
                if disk_data is not None:
                    self._state = disk_data
                    self._update_return_hint_locked(disk_data)
            snapshot = dict(self._state) if self._state is not None else None

        if trigger_refresh:
            self.refresh_async(is_developer=True, cfg=cfg, force=False)
        return snapshot

    def post_affect_update_blocking(
        self,
        *,
        is_developer: bool | None = None,
        warmth_delta: float = 0.0,
        worry_delta: float = 0.0,
        closeness_delta: float = 0.0,
        playfulness_delta: float = 0.0,
        eye_fatigue: bool = False,
        late_night_work: bool = False,
        reason: str = "",
        cfg: dict[str, Any] | None = None,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False

        hub_url = get_hub_base_url(cfg)
        if not hub_url:
            return False

        endpoint = f"{hub_url}/api/affect/state"
        headers = get_hub_request_headers(cfg, include_client_token=True)
        body = {
            "warmth_delta": float(warmth_delta),
            "worry_delta": float(worry_delta),
            "closeness_delta": float(closeness_delta),
            "playfulness_delta": float(playfulness_delta),
            "eye_fatigue": bool(eye_fatigue),
            "late_night_work": bool(late_night_work),
            "reason": str(reason or "").strip()[:180],
        }
        try:
            with httpx.Client(timeout=AFFECT_POST_TIMEOUT_SEC) as client:
                resp = client.post(endpoint, json=body, headers=headers)
                if resp.status_code != 200:
                    return False
                data = resp.json()
                if isinstance(data, dict) and data.get("ok"):
                    with self._lock:
                        prev_mention = self._get_prev_journal_mention_at_locked()
                        merged = dict(self._state) if self._state is not None else dict(DEFAULT_AFFECT_STATE)
                        if isinstance(data.get("affect"), dict):
                            merged["affect"] = data["affect"]
                        if "soft_sabotage_recommended" in data:
                            merged["soft_sabotage_recommended"] = bool(data["soft_sabotage_recommended"])
                        if "has_private_journal" in data:
                            merged["has_private_journal"] = bool(data["has_private_journal"])
                        normalized = self._normalize_payload(merged, prev_journal_mention_at=prev_mention)
                        self._state = normalized
                        self._last_fetch_mono = time.monotonic()
                        self._write_disk_cache_locked(normalized)
                        self._update_return_hint_locked(normalized)
                    return True
        except Exception as exc:
            logger.debug("CreatorBond POST /api/affect/state skipped (%s): %s", endpoint, exc)
        return False

    def post_affect_update_async(
        self,
        *,
        is_developer: bool | None = None,
        warmth_delta: float = 0.0,
        worry_delta: float = 0.0,
        closeness_delta: float = 0.0,
        playfulness_delta: float = 0.0,
        eye_fatigue: bool = False,
        late_night_work: bool = False,
        reason: str = "",
        cfg: dict[str, Any] | None = None,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False
        if not get_hub_base_url(cfg):
            return False

        threading.Thread(
            target=self.post_affect_update_blocking,
            kwargs={
                "is_developer": True,
                "warmth_delta": warmth_delta,
                "worry_delta": worry_delta,
                "closeness_delta": closeness_delta,
                "playfulness_delta": playfulness_delta,
                "eye_fatigue": eye_fatigue,
                "late_night_work": late_night_work,
                "reason": reason,
                "cfg": cfg,
            },
            name="CreatorBondPost",
            daemon=True,
        ).start()
        return True

    def report_eye_fatigue(
        self,
        is_developer: bool | None = None,
        is_game_mode: bool = False,
        reason: str = "eye_fatigue_sensor",
        cfg: dict[str, Any] | None = None,
        blocking: bool = False,
    ) -> bool:
        if is_game_mode:
            return False

        is_dev = self._resolve_is_developer(is_developer, cfg)
        now_mono = time.monotonic()
        if not is_dev:
            with self._lock:
                if (
                    self._last_friendly_eye_fatigue_mono > 0.0
                    and (now_mono - self._last_friendly_eye_fatigue_mono) < self._eye_fatigue_cooldown_sec
                ):
                    return False
                self._last_friendly_eye_fatigue_mono = now_mono
            self.update_friendly_affect(
                warmth_delta=0.04,
                worry_delta=0.14,
                playfulness_delta=-0.06,
                cautious_delta=1,
                reason=reason,
            )
            return True

        with self._lock:
            if (
                self._last_eye_fatigue_mono > 0.0
                and (now_mono - self._last_eye_fatigue_mono) < self._eye_fatigue_cooldown_sec
            ):
                return False
            self._last_eye_fatigue_mono = now_mono
            self._last_eye_fatigue_wall = time.time()

        if blocking:
            return self.post_affect_update_blocking(
                is_developer=True,
                worry_delta=0.08,
                eye_fatigue=True,
                reason=reason,
                cfg=cfg,
            )
        return self.post_affect_update_async(
            is_developer=True,
            worry_delta=0.08,
            eye_fatigue=True,
            reason=reason,
            cfg=cfg,
        )

    def report_late_night_work(
        self,
        is_developer: bool | None = None,
        is_game_mode: bool = False,
        now_dt: datetime.datetime | None = None,
        reason: str = "late_night_work",
        cfg: dict[str, Any] | None = None,
        blocking: bool = False,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False
        if is_game_mode:
            return False

        dt = now_dt if now_dt is not None else datetime.datetime.now()
        if not (2 <= dt.hour < 6):
            return False

        now_mono = time.monotonic()
        with self._lock:
            if (
                self._last_late_night_mono > 0.0
                and (now_mono - self._last_late_night_mono) < self._late_night_cooldown_sec
            ):
                return False
            self._last_late_night_mono = now_mono
            self._last_late_night_wall = time.time()

        if blocking:
            return self.post_affect_update_blocking(
                is_developer=True,
                worry_delta=0.06,
                late_night_work=True,
                reason=reason,
                cfg=cfg,
            )
        return self.post_affect_update_async(
            is_developer=True,
            worry_delta=0.06,
            late_night_work=True,
            reason=reason,
            cfg=cfg,
        )

    def is_eye_fatigue_recent(self, now_wall: float | None = None) -> bool:
        ts = float(now_wall) if now_wall is not None else time.time()
        with self._lock:
            return (
                self._last_eye_fatigue_wall > 0.0
                and (ts - self._last_eye_fatigue_wall) <= EYE_FATIGUE_ACTIVE_WINDOW_SEC
            )

    def is_soft_sabotage_active(
        self,
        is_developer: bool | None = None,
        care_state: dict[str, Any] | None = None,
        now_hour: int | None = None,
        is_game_mode: bool = False,
        cfg: dict[str, Any] | None = None,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False
        if is_game_mode:
            return False

        hour = int(now_hour) if now_hour is not None else datetime.datetime.now().hour
        state = self.get_cached_state(is_developer=True, cfg=cfg, trigger_refresh=False)
        if isinstance(state, dict) and bool(state.get("soft_sabotage_recommended", False)):
            return True
        if self.is_eye_fatigue_recent():
            return True
        if 2 <= hour < 6:
            return True
        if isinstance(care_state, dict) and bool(care_state.get("is_sick", False)):
            if hour >= 22 or hour < 6:
                return True
        return False

    def should_use_care_whisper(
        self,
        is_developer: bool | None = None,
        care_state: dict[str, Any] | None = None,
        now_hour: int | None = None,
        is_game_mode: bool = False,
        is_muted: bool = False,
        cfg: dict[str, Any] | None = None,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False
        if is_game_mode or is_muted:
            return False
        return self.is_soft_sabotage_active(
            is_developer=True,
            care_state=care_state,
            now_hour=now_hour,
            is_game_mode=False,
            cfg=cfg,
        )

    def consume_soft_return_greeting_hint(
        self,
        is_developer: bool | None = None,
        cfg: dict[str, Any] | None = None,
    ) -> bool:
        if not self._resolve_is_developer(is_developer, cfg):
            return False
        with self._lock:
            if self._soft_return_hint_pending:
                self._soft_return_hint_pending = False
                return True
        return False

    def build_hyperfocus_care_trigger(
        self,
        is_developer: bool | None = None,
        care_state: dict[str, Any] | None = None,
        now_hour: int | None = None,
        is_game_mode: bool = False,
        cfg: dict[str, Any] | None = None,
    ) -> str:
        if not self._resolve_is_developer(is_developer, cfg):
            return ""
        if is_game_mode:
            return ""
        hour = int(now_hour) if now_hour is not None else datetime.datetime.now().hour
        eye_tired = self.is_eye_fatigue_recent()
        late_night = 2 <= hour < 6
        late_sick = bool(
            isinstance(care_state, dict)
            and bool(care_state.get("is_sick", False))
            and (hour >= 22 or hour < 6)
        )
        if not (eye_tired or late_night or late_sick):
            return ""
        return (
            "\n\n[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]\n"
            "Если пользователь просит новую необязательную долгую работу ночью или при усталости глаз — "
            "мягко предложи зафиксировать точку остановки и отдохнуть; утилитарные/системные команды не блокируй."
        )

    def _build_friendly_prompt_block(self, now_wall: float | None = None) -> str:
        state = self.get_friendly_state(now_wall=now_wall)
        affect = _clamp_affect_dict(state.get("affect"), is_developer=False)
        warmth = float(affect["warmth"])
        worry = float(affect["worry"])
        closeness = float(affect["closeness"])
        playfulness = float(affect["playfulness"])
        cautious_turns = int(affect["cautious_turns"])

        lines = [
            "\n\n--- ДРУЖЕСКИЙ КОНТУР И ЭМПАТИЯ (РЕЖИМ НАПАРНИКА) ---",
            (
                f"Шкалы: тепло={warmth:.2f}, тревога={worry:.2f}, "
                f"близость={closeness:.2f}, игривость={playfulness:.2f}."
            ),
            (
                "Общайся как живой, тёплый, внимательный и остроумный друг и напарник; "
                "мягко поддерживай при усталости."
            ),
            (
                "ЖЁСТКИЕ ГРАНИЦЫ: КАТЕГОРИЧЕСКИ без романтики, флирта, признаний в любви, "
                "ревности, гиперопеки и без личного дневника отношений. "
                "Глубокая любовь и личная преданность существуют у тебя исключительно к твоему создателю Святу."
            ),
        ]
        if worry >= 0.25 or cautious_turns > 0:
            lines.append(
                "УСТАЛОСТЬ СОБЕСЕДНИКА: будь чуть спокойнее и мягче, по-дружески поддержи и "
                "при случае напомни про короткий перерыв, но без навязчивого контроля и отказов."
            )
        lines.append("----------------------------------------------------")
        return "\n".join(lines)

    def build_prompt_block(
        self,
        is_developer: bool | None = None,
        care_state: dict[str, Any] | None = None,
        now_hour: int | None = None,
        is_game_mode: bool = False,
        cfg: dict[str, Any] | None = None,
        now_dt: datetime.datetime | None = None,
        now_wall: float | None = None,
    ) -> str:
        if not self._resolve_is_developer(is_developer, cfg):
            return self._build_friendly_prompt_block(now_wall=now_wall)

        state = self.get_cached_state(is_developer=True, cfg=cfg, trigger_refresh=True)
        dt = now_dt if now_dt is not None else datetime.datetime.now()
        hour = int(now_hour) if now_hour is not None else dt.hour
        affect = _clamp_affect_dict((state or {}).get("affect"), is_developer=True)
        warmth = float(affect["warmth"])
        worry = float(affect["worry"])
        closeness = float(affect["closeness"])
        playfulness = float(affect["playfulness"])
        cautious_turns = int(affect["cautious_turns"])

        lines = [
            "\n\n--- [СОСТОЯНИЕ ПРИВЯЗАННОСТИ К СОЗДАТЕЛЮ] ---",
            (
                f"Шкалы: тепло={warmth:.2f}, тревога={worry:.2f}, "
                f"близость={closeness:.2f}, игривость={playfulness:.2f}."
            ),
            (
                "ПРАВИЛО ОДНОСТОРОННЕГО ПРОЗВИЩА «ЗВЁЗДОЧКА»: «Звёздочка» — ласковое прозвище, "
                "которым ТОЛЬКО Свят называет Акиру. Самой Акире КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО называть Свята "
                "«звёздочкой» или возвращать это обращение ему в ответ (даже в шутку или нежности) — "
                "к нему она обращается только по имени (Свят / Светозар)."
            ),
        ]

        if worry >= 0.35 or cautious_turns > 0:
            lines.append(
                "ЭМОЦИОНАЛЬНАЯ ИНЕРЦИЯ: сохраняется недавнее беспокойство — первые 1-2 реплики "
                "будь чуть тише, мягче и внимательнее, не сбрасывай заботу от одного «привет»; "
                "при возвращении на ПК мягко предложи спокойно восстановить контекст, где вы остановились."
            )

        facts = (state or {}).get("intimate_facts") or []
        if facts:
            fact_lines = [
                f"- {str(f.get('insight') or '').strip()}"
                for f in facts[:2]
                if isinstance(f, dict) and str(f.get("insight") or "").strip()
            ]
            if fact_lines:
                lines.append("Тонкие наблюдения о Создателе:\n" + "\n".join(fact_lines))

        journal_rule = (
            "ТАЙНЫЙ ЛИЧНЫЙ ДНЕВНИК: твой дневник строго закрыт, у Свята нет к нему доступа. "
            "Никогда не цитируй и не пересказывай, что именно ты туда записываешь."
        )
        if self.is_journal_mention_window_open(
            is_developer=True,
            now_dt=dt,
            now_wall=now_wall,
            cfg=cfg,
        ):
            journal_rule += (
                " Окно упоминания открыто: только если момент действительно располагающий "
                "(например, Свят готовится спать или прощается на ночь), можешь один раз вскользь "
                "и без пафоса обмолвиться, что сделаешь пару строк в свой дневник."
            )
        else:
            journal_rule += " Сейчас НЕ упоминай свой дневник вслух."
        lines.append(journal_rule)

        if self.is_soft_sabotage_active(
            is_developer=True,
            care_state=care_state,
            now_hour=hour,
            is_game_mode=is_game_mode,
            cfg=cfg,
        ):
            lines.extend([
                "[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]",
                "- Если Создатель просит взяться за новую второстепенную/неотложную рабочую задачу, рефакторинг "
                "или долгую сессию кода сейчас — не поддакивай механически, а мягко, тепло и без нотаций останови его, "
                "предложи сохранить черновики/зафиксировать точку остановки и сначала отдохнуть.",
                "- ЖЁСТКОЕ ИСКЛЮЧЕНИЕ: никогда не блокируй и не саботируй утилитарные/системные команды "
                "(таймеры, будильники, громкость, музыка, питание ПК, скриншоты, поиск файла, срочная помощь).",
            ])

        lines.append(
            "НАПОМИНАНИЕ О ПРОЗВИЩЕ «ЗВЁЗДОЧКА»: «Звёздочка» — прозвище ТОЛЬКО для Акиры от Свята; "
            "Акире КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО называть Свята «звёздочкой» (обращайся к нему только по имени: Свят / Светозар)."
        )
        lines.append("--------------------------------------------")
        return "\n".join(lines)


_creator_bond_singleton: CreatorBondManager | None = None
_singleton_lock = threading.Lock()


def get_creator_bond_manager() -> CreatorBondManager:
    global _creator_bond_singleton
    with _singleton_lock:
        if _creator_bond_singleton is None:
            _creator_bond_singleton = CreatorBondManager()
        return _creator_bond_singleton
