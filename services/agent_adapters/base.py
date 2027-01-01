import copy
import json
import sys
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from core.logger import get_logger
from core.utils.config import ROOT_DIR, get_user_data_path

logger = get_logger("agent_adapters.base")

POINTER_PROMPT = (
    "Прочитай TASK.md в корне проекта и выполни всё: "
    "создай структуру файлов, .gitignore, настрой окружение и реализуй проект."
)

VALID_DISPATCH_STATUSES = frozenset({
    "opened",
    "submitted",
    "clipboard_ready",
    "needs_trust",
    "unavailable",
    "error",
})

DEFAULT_DISPATCH_CONFIG: dict[str, Any] = {
    "projects_root": "~/Projects/akira-auto",
    "default_agent": "antigravity",
    "vscode_cmd": "",
    "antigravity_focus_hotkey": "",
    "trust_strategy": "parent_folder",
    "auto_accept_trust_dialog": False,
    "auto_submit": False,
    "startup_wait_sec": 3.5,
    "trust_wait_sec": 1.5,
    "brief_max_tokens": 1400,
}


@dataclass
class DispatchResult:
    agent: str
    status: str
    os_platform: str
    project_dir: str
    task_file: str
    prompt: str
    model_used: str
    fallback_reason: str
    detail: str
    dry_run: bool = False
    trust_status: dict[str, Any] = field(default_factory=dict)
    summary_lines: list[str] = field(default_factory=list)

    def __post_init__(self):
        if self.status not in VALID_DISPATCH_STATUSES:
            raise ValueError(f"Unsupported DispatchResult status: {self.status!r}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_default_dispatch_config_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(get_user_data_path("data", "agents_dispatch_config.json"))
    return Path(ROOT_DIR) / "data" / "agents_dispatch_config.json"


def save_dispatch_config(config: dict[str, Any], config_path: str | Path | None = None) -> Path:
    target = Path(config_path) if config_path is not None else get_default_dispatch_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    merged = copy.deepcopy(DEFAULT_DISPATCH_CONFIG)
    if isinstance(config, dict):
        merged.update(config)
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False, indent=2)
    return target


def load_dispatch_config(config_path: str | Path | None = None, create_if_missing: bool = True) -> dict[str, Any]:
    target = Path(config_path) if config_path is not None else get_default_dispatch_config_path()
    merged = copy.deepcopy(DEFAULT_DISPATCH_CONFIG)
    if target.is_file():
        try:
            with open(target, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                merged.update(raw)
                return merged
        except Exception as exc:
            logger.warning("Failed to parse dispatch config %s: %s", target, exc)
            return merged

    if create_if_missing:
        try:
            save_dispatch_config(merged, config_path=target)
        except OSError as exc:
            logger.debug("Could not auto-create dispatch config %s: %s", target, exc)
    return merged


class BaseAgentAdapter(ABC):
    name: str = ""

    @abstractmethod
    def is_available(self, config: dict[str, Any]) -> tuple[bool, str]:
        raise NotImplementedError

    @abstractmethod
    def dispatch(
        self,
        project_dir: Path,
        task_file: Path,
        prompt: str,
        config: dict[str, Any],
        auto_submit: bool = False,
        model_used: str = "",
        fallback_reason: str = "",
        trust_status: dict[str, Any] | None = None,
        summary_lines: list[str] | None = None,
    ) -> DispatchResult:
        raise NotImplementedError
