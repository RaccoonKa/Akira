import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from services.agent_adapters.base import BaseAgentAdapter, DispatchResult
from services.agent_adapters.platform_helpers import (
    automate_vscode_paste,
    copy_text_to_clipboard,
    detect_os_platform,
    find_vscode_command,
    inspect_vscode_workspace_trust,
    launch_vscode,
)


class AntigravityAdapter(BaseAgentAdapter):
    name = "antigravity"

    def __init__(
        self,
        os_platform: str | None = None,
        env: Mapping[str, str] | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        isfile_fn: Callable[[str], bool] = os.path.isfile,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        run_fn: Callable[..., Any] = subprocess.run,
        sleep_fn: Callable[[float], None] = time.sleep,
        qt_clipboard_fn: Callable[[str], bool] | None = None,
    ):
        self._os_platform = os_platform
        self._env = env
        self._which_fn = which_fn
        self._isfile_fn = isfile_fn
        self._popen_fn = popen_fn
        self._run_fn = run_fn
        self._sleep_fn = sleep_fn
        self._qt_clipboard_fn = qt_clipboard_fn

    def _resolve_vscode(self, config: dict[str, Any]) -> str:
        return find_vscode_command(
            configured_cmd=str(config.get("vscode_cmd", "") or ""),
            os_platform=self._os_platform,
            which_fn=self._which_fn,
            env=self._env,
            isfile_fn=self._isfile_fn,
        )

    def is_available(self, config: dict[str, Any]) -> tuple[bool, str]:
        vscode_cmd = self._resolve_vscode(config)
        if not vscode_cmd:
            return False, "VS Code (code / code.cmd) не найден в PATH и стандартных каталогах."
        return True, f"VS Code найден: {vscode_cmd}"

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
        plat = detect_os_platform(self._os_platform)
        trust = (
            dict(trust_status)
            if isinstance(trust_status, dict)
            else inspect_vscode_workspace_trust(project_dir.parent, os_platform=plat, env=self._env)
        )
        summaries = list(summary_lines or [])

        vscode_cmd = self._resolve_vscode(config)
        if not vscode_cmd:
            return DispatchResult(
                agent=self.name,
                status="unavailable",
                os_platform=plat,
                project_dir=str(project_dir),
                task_file=str(task_file),
                prompt=prompt,
                model_used=model_used,
                fallback_reason=fallback_reason,
                detail="VS Code не найден. Установи VS Code или укажи путь в data/agents_dispatch_config.json (vscode_cmd).",
                trust_status=trust,
                summary_lines=summaries,
            )

        launched, launch_msg = launch_vscode(
            vscode_cmd=vscode_cmd,
            project_dir=project_dir,
            task_file=task_file,
            os_platform=plat,
            popen_fn=self._popen_fn,
        )
        if not launched:
            return DispatchResult(
                agent=self.name,
                status="error",
                os_platform=plat,
                project_dir=str(project_dir),
                task_file=str(task_file),
                prompt=prompt,
                model_used=model_used,
                fallback_reason=fallback_reason,
                detail=launch_msg,
                trust_status=trust,
                summary_lines=summaries,
            )

        copied, clip_info = copy_text_to_clipboard(
            prompt,
            os_platform=plat,
            env=self._env,
            which_fn=self._which_fn,
            run_fn=self._run_fn,
            qt_clipboard_fn=self._qt_clipboard_fn,
        )

        startup_wait = max(0.0, float(config.get("startup_wait_sec", 3.5) or 0.0))
        focus_hotkey = str(config.get("antigravity_focus_hotkey", "") or "").strip()
        auto_accept_trust = bool(config.get("auto_accept_trust_dialog", False))
        trust_wait = max(0.0, float(config.get("trust_wait_sec", 1.5) or 0.0))

        if startup_wait > 0 and (focus_hotkey or auto_submit):
            self._sleep_fn(startup_wait)

        if focus_hotkey or auto_submit:
            auto_status, auto_detail = automate_vscode_paste(
                project_name=project_dir.name,
                focus_hotkey=focus_hotkey,
                auto_submit=bool(auto_submit),
                auto_accept_trust=auto_accept_trust,
                trust_wait_sec=trust_wait,
                os_platform=plat,
                env=self._env,
                which_fn=self._which_fn,
                run_fn=self._run_fn,
                sleep_fn=self._sleep_fn,
            )
        else:
            auto_status = "clipboard_ready" if copied else "opened"
            auto_detail = (
                f"VS Code открыт, короткая команда скопирована в буфер ({clip_info})."
                if copied
                else f"VS Code открыт, но не удалось скопировать команду в буфер ({clip_info})."
            )

        if not copied and auto_status == "clipboard_ready":
            auto_status = "opened"
            auto_detail = f"VS Code открыт; буфер обмена недоступен ({clip_info})."

        if trust.get("needs_manual_parent_trust") and auto_status in ("clipboard_ready", "opened"):
            auto_detail = f"{auto_detail} {trust.get('detail', '')}".strip()

        return DispatchResult(
            agent=self.name,
            status=auto_status,
            os_platform=plat,
            project_dir=str(project_dir),
            task_file=str(task_file),
            prompt=prompt,
            model_used=model_used,
            fallback_reason=fallback_reason,
            detail=auto_detail,
            trust_status=trust,
            summary_lines=summaries,
        )
