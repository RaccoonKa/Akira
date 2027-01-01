from dataclasses import asdict, dataclass, field
from enum import Enum
import json
import os
from pathlib import Path
import time
from typing import Any
import uuid

from core.logger import get_logger
from core.utils.config import ROOT_DIR

logger = get_logger("desktop_control.models")

DEFAULT_CONTROL_CONFIG_PATH = Path(ROOT_DIR) / "data" / "desktop_control_config.json"
DEFAULT_SCENES_CONFIG_PATH = Path(ROOT_DIR) / "data" / "desktop_scenes.json"

DEFAULT_DESKTOP_CONTROL_CONFIG: dict[str, Any] = {
    "allowed_organize_dirs": ["~/Downloads", "~/Desktop"],
    "allowed_file_tool_dirs": ["~/Downloads", "~/Desktop", "~/Documents", "~/Pictures", "~/Projects"],
    "duplicate_scan_dirs": ["~/Downloads", "~/Desktop"],
    "archive_max_bytes": 2 * 1024 * 1024 * 1024,
    "archive_max_files": 10000,
    "archive_max_compression_ratio": 100.0,
    "pdf_max_images": 200,
    "audio_device_aliases": {
        "headphones": ["headphone", "headset", "earphone", "airpods", "buds", "usb audio", "наушник", "гарнитур"],
        "speakers": ["speaker", "analog", "hdmi", "line out", "built-in", "колонк", "динамик"],
    },
    "clipboard_history_limit": 15,
    "clipboard_max_chars": 50000,
    "default_caffeine_minutes": 120,
    "log_tail_lines": 80,
    "confirmation_ttl_sec": 300,
}

DEFAULT_DESKTOP_SCENES: dict[str, Any] = {
    "scenes": {
        "coding": {
            "label": "Режим кодинга",
            "left": ["Visual Studio Code", "Code", "Cursor", "PyCharm"],
            "right": ["Google Chrome", "Firefox", "Chromium", "Brave", "Microsoft Edge", "Opera"],
            "minimize_others": True,
            "keep_titles": ["Akira", "Акира"],
            "mute_mic": False,
        },
        "clean_desk": {
            "label": "Чистый стол",
            "minimize_others": True,
            "keep_titles": ["Akira", "Акира"],
            "mute_mic": False,
        },
        "focus": {
            "label": "Режим фокуса",
            "minimize_others": True,
            "keep_titles": ["Akira", "Акира", "Visual Studio Code", "Code"],
            "mute_mic": False,
        },
    }
}


class RiskLevel(str, Enum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


@dataclass
class DesktopActionResult:
    ok: bool
    action: str
    risk_level: RiskLevel
    summary: str
    details: dict[str, Any] = field(default_factory=dict)
    os_platform: str = ""
    status: str = "done"
    undo_available: bool = False
    speak_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["risk_level"] = self.risk_level.value
        return data


@dataclass
class ConfirmationPlan:
    plan_id: str
    action: str
    risk_level: RiskLevel
    title: str
    preview_lines: list[str] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)
    expires_at: float = 0.0
    consumed: bool = False

    def is_expired(self, now: float | None = None) -> bool:
        current = time.time() if now is None else float(now)
        return self.expires_at > 0.0 and current >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["risk_level"] = self.risk_level.value
        return data


@dataclass
class UndoRecord:
    record_id: str
    action: str
    created_at: float
    target_dir: str
    moves: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "UndoRecord":
        moves_raw = raw.get("moves")
        moves: list[dict[str, str]] = []
        if isinstance(moves_raw, list):
            for item in moves_raw:
                if isinstance(item, dict) and item.get("src") and item.get("dst"):
                    moves.append({"src": str(item["src"]), "dst": str(item["dst"])})
        return cls(
            record_id=str(raw.get("record_id") or uuid.uuid4().hex[:12]),
            action=str(raw.get("action") or "organize_directory"),
            created_at=float(raw.get("created_at") or 0.0),
            target_dir=str(raw.get("target_dir") or ""),
            moves=moves,
        )


def new_plan_id() -> str:
    return uuid.uuid4().hex[:12]


def _deep_merge_dict(defaults: dict[str, Any], loaded: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for key, val in defaults.items():
        if isinstance(val, dict):
            sub = loaded.get(key)
            merged[key] = _deep_merge_dict(val, sub) if isinstance(sub, dict) else json.loads(json.dumps(val))
        elif isinstance(val, list):
            sub = loaded.get(key)
            merged[key] = list(sub) if isinstance(sub, list) else list(val)
        else:
            merged[key] = loaded.get(key, val)
    for key, val in loaded.items():
        if key not in merged:
            merged[key] = val
    return merged


def _load_or_create_json(path: Path, defaults: dict[str, Any]) -> dict[str, Any]:
    target = Path(path)
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return _deep_merge_dict(defaults, raw)
        except Exception as exc:
            logger.warning("Failed to parse config %s: %s", target, exc)
            return json.loads(json.dumps(defaults))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(defaults, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except Exception as exc:
        logger.debug("Could not auto-create config %s: %s", target, exc)
    return json.loads(json.dumps(defaults))


def load_desktop_control_config(config_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path is not None else DEFAULT_CONTROL_CONFIG_PATH
    return _load_or_create_json(path, DEFAULT_DESKTOP_CONTROL_CONFIG)


def load_desktop_scenes_config(scenes_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(scenes_path) if scenes_path is not None else DEFAULT_SCENES_CONFIG_PATH
    return _load_or_create_json(path, DEFAULT_DESKTOP_SCENES)
