import datetime
import json
import os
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

DEFAULT_AFFECT_STATE: dict[str, Any] = {
    "is_developer": True,
    "affect": {
        "warmth": 0.8,
        "worry": 0.12,
        "closeness": 0.82,
        "playfulness": 0.72,
        "cautious_turns": 0,
        "last_reason": "",
    },
    "intimate_facts": [],
    "latest_journal": {},
    "soft_sabotage_recommended": False,
}


class CreatorBondManager:
    """Thread-safe creator affect state client and soft-care prompt builder."""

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
        self._last_fetch_mono: float = 0.0
        self._refresh_in_flight: bool = False
        self._last_eye_fatigue_mono: float = 0.0
        self._last_eye_fatigue_wall: float = 0.0
        self._last_late_night_mono: float = 0.0
        self._last_late_night_wall: float = 0.0
        self._soft_return_hint_pending: bool = False

    def get_cache_path(self) -> Path:
        if self._explicit_cache_path is not None:
            return self._explicit_cache_path
        return Path(get_user_data_path("private", "creator_bond_state.json"))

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
    def _normalize_payload(raw: dict[str, Any] | None) -> dict[str, Any]:
        base = {
            "is_developer": True,
            "affect": dict(DEFAULT_AFFECT_STATE["affect"]),
            "intimate_facts": [],
            "latest_journal": {},
            "soft_sabotage_recommended": False,
        }
        if not isinstance(raw, dict):
            return base
        affect_in = raw.get("affect")
        if isinstance(affect_in, dict):
            for key in ("warmth", "worry", "closeness", "playfulness"):
                if key in affect_in:
                    try:
                        base["affect"][key] = max(0.0, min(1.0, float(affect_in[key])))
                    except (TypeError, ValueError):
                        pass
            if "cautious_turns" in affect_in:
                try:
                    base["affect"]["cautious_turns"] = max(0, int(affect_in["cautious_turns"]))
                except (TypeError, ValueError):
                    pass
            if "last_reason" in affect_in:
                base["affect"]["last_reason"] = str(affect_in.get("last_reason") or "").strip()[:180]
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
        journal_in = raw.get("latest_journal")
        if isinstance(journal_in, dict) and str(journal_in.get("entry") or "").strip():
            base["latest_journal"] = {
                "week_key": str(journal_in.get("week_key") or "").strip()[:32],
                "entry": str(journal_in.get("entry") or "").strip()[:420],
            }
        base["soft_sabotage_recommended"] = bool(raw.get("soft_sabotage_recommended", False))
        return base

    def _read_disk_cache_locked(self) -> dict[str, Any] | None:
        path = self.get_cache_path()
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return self._normalize_payload(raw)
        except Exception as exc:
            logger.debug("CreatorBond disk cache read failed (%s): %s", path, exc)
        return None

    def _write_disk_cache_locked(self, data: dict[str, Any]) -> None:
        path = self.get_cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, path)
        except Exception as exc:
            logger.debug("CreatorBond disk cache write failed (%s): %s", path, exc)

    def _update_return_hint_locked(self, state: dict[str, Any]) -> None:
        affect = state.get("affect") if isinstance(state, dict) else {}
        worry = float(affect.get("worry", 0.0) or 0.0)
        cautious = int(affect.get("cautious_turns", 0) or 0)
        if worry >= 0.35 or cautious > 0:
            self._soft_return_hint_pending = True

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
                        normalized = self._normalize_payload(payload)
                        with self._lock:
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
                        merged = dict(self._state) if self._state is not None else dict(DEFAULT_AFFECT_STATE)
                        if isinstance(data.get("affect"), dict):
                            merged["affect"] = data["affect"]
                        if "soft_sabotage_recommended" in data:
                            merged["soft_sabotage_recommended"] = bool(data["soft_sabotage_recommended"])
                        normalized = self._normalize_payload(merged)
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
        if not self._resolve_is_developer(is_developer, cfg):
            return False
        if is_game_mode:
            return False

        now_mono = time.monotonic()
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

    def consume_soft_return_greeting_hint(self, is_developer: bool | None = None, cfg: dict[str, Any] | None = None) -> bool:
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

    def build_prompt_block(
        self,
        is_developer: bool | None = None,
        care_state: dict[str, Any] | None = None,
        now_hour: int | None = None,
        is_game_mode: bool = False,
        cfg: dict[str, Any] | None = None,
    ) -> str:
        if not self._resolve_is_developer(is_developer, cfg):
            return ""

        state = self.get_cached_state(is_developer=True, cfg=cfg, trigger_refresh=True)
        hour = int(now_hour) if now_hour is not None else datetime.datetime.now().hour
        affect = (state or {}).get("affect") or DEFAULT_AFFECT_STATE["affect"]
        warmth = float(affect.get("warmth", 0.8) or 0.8)
        worry = float(affect.get("worry", 0.12) or 0.12)
        closeness = float(affect.get("closeness", 0.82) or 0.82)
        playfulness = float(affect.get("playfulness", 0.72) or 0.72)
        cautious_turns = int(affect.get("cautious_turns", 0) or 0)

        lines = [
            "\n\n--- [СОСТОЯНИЕ ПРИВЯЗАННОСТИ К СОЗДАТЕЛЮ] ---",
            (
                f"Шкалы: тепло={warmth:.2f}, тревога={worry:.2f}, "
                f"близость={closeness:.2f}, игривость={playfulness:.2f}."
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

        journal = (state or {}).get("latest_journal") or {}
        journal_entry = str(journal.get("entry") or "").strip() if isinstance(journal, dict) else ""
        if journal_entry:
            week_key = str(journal.get("week_key") or "").strip()
            wk_prefix = f" ({week_key})" if week_key else ""
            lines.append(f"Последняя запись дневника{wk_prefix}: {journal_entry}")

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
