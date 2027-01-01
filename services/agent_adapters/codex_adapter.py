import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping

from services.agent_adapters.base import BaseAgentAdapter, DispatchResult
from services.agent_adapters.platform_helpers import (
    copy_text_to_clipboard,
    detect_os_platform,
    find_vscode_command,
    inspect_vscode_workspace_trust,
    launch_vscode,
    list_vscode_extensions,
)

CODEX_EXTENSION_HINTS = ("openai.codex", "codex")


class CodexAdapter(BaseAgentAdapter):
    name = "codex"

    def __init__(
        self,
        os_platform: str | None = None,
        env: Mapping[str, str] | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        isfile_fn: Callable[[str], bool] = os.path.isfile,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        run_fn: Callable[..., Any] = subprocess.run,
        qt_clipboard_fn: Callable[[str], bool] | None = None,
    ):
        self._os_platform = os_platform
        self._env = env
        self._which_fn = which_fn
        self._isfile_fn = isfile_fn
        self._popen_fn = popen_fn
        self._run_fn = run_fn
        self._qt_clipboard_fn = qt_clipboard_fn

    def _detect_codex_cli(self) -> str:
        plat = detect_os_platform(self._os_platform)
        names = ("codex.cmd", "codex.exe", "codex") if plat == "win32" else ("codex",)
        for name in names:
            found = self._which_fn(name)
            if found:
                return found
        return ""

    def _detect_codex_vscode_extension(self, config: dict[str, Any]) -> tuple[str, bool]:
        vscode_cmd = find_vscode_command(
            configured_cmd=str(config.get("vscode_cmd", "") or ""),
            os_platform=self._os_platform,
            which_fn=self._which_fn,
            env=self._env,
            isfile_fn=self._isfile_fn,
        )
        if not vscode_cmd:
            return "", False
        exts = list_vscode_extensions(
            vscode_cmd,
            os_platform=self._os_platform,
            run_fn=self._run_fn,
        )
        has_ext = any(any(hint in ext for hint in CODEX_EXTENSION_HINTS) for ext in exts)
        return vscode_cmd, has_ext

    def build_cli_command(self, codex_bin: str, project_dir: Path, prompt: str) -> list[str]:
        return [str(codex_bin), "--cd", str(project_dir), str(prompt)]

    def is_available(self, config: dict[str, Any]) -> tuple[bool, str]:
        cli_bin = self._detect_codex_cli()
        if cli_bin:
            return True, f"Codex CLI найден: {cli_bin}"
        vscode_cmd, has_ext = self._detect_codex_vscode_extension(config)
        if vscode_cmd and has_ext:
            return True, "Найдено расширение Codex в VS Code."
        return False, "Codex CLI и расширение Codex в VS Code не установлены."

    def dispatch_vscode_panel(
        self,
        vscode_cmd: str,
        project_dir: Path,
        task_file: Path,
        prompt: str,
        plat: str,
    ) -> tuple[str, str]:
        launched, launch_msg = launch_vscode(
            vscode_cmd=vscode_cmd,
            project_dir=project_dir,
            task_file=task_file,
            os_platform=plat,
            popen_fn=self._popen_fn,
        )
        if not launched:
            return "error", launch_msg
        copied, clip_info = copy_text_to_clipboard(
            prompt,
            os_platform=plat,
            env=self._env,
            which_fn=self._which_fn,
            run_fn=self._run_fn,
            qt_clipboard_fn=self._qt_clipboard_fn,
        )
        if copied:
            return "clipboard_ready", f"VS Code открыт для Codex, команда скопирована в буфер ({clip_info})."
        return "opened", f"VS Code открыт для Codex, но буфер недоступен ({clip_info})."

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

        cli_bin = self._detect_codex_cli()
        vscode_cmd, has_ext = self._detect_codex_vscode_extension(config)

        if not cli_bin and not has_ext:
            return DispatchResult(
                agent=self.name,
                status="unavailable",
                os_platform=plat,
                project_dir=str(project_dir),
                task_file=str(task_file),
                prompt=prompt,
                model_used=model_used,
                fallback_reason=fallback_reason,
                detail="Агент Codex недоступен: не найдены ни бинарник `codex`, ни расширение Codex в VS Code.",
                trust_status=trust,
                summary_lines=summaries,
            )

        if vscode_cmd:
            status, detail = self.dispatch_vscode_panel(vscode_cmd, project_dir, task_file, prompt, plat)
            if cli_bin:
                cli_preview = " ".join(self.build_cli_command(cli_bin, project_dir, "TASK.md"))
                detail = f"{detail} Точка расширения CLI готова: {cli_preview}."
            return DispatchResult(
                agent=self.name,
                status=status,
                os_platform=plat,
                project_dir=str(project_dir),
                task_file=str(task_file),
                prompt=prompt,
                model_used=model_used,
                fallback_reason=fallback_reason,
                detail=detail,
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
        status = "clipboard_ready" if copied else "opened"
        detail = (
            f"Найден Codex CLI ({cli_bin}); папка и TASK.md готовы, команда скопирована в буфер ({clip_info})."
            if copied
            else f"Найден Codex CLI ({cli_bin}); папка и TASK.md готовы к ручному запуску."
        )
        return DispatchResult(
            agent=self.name,
            status=status,
            os_platform=plat,
            project_dir=str(project_dir),
            task_file=str(task_file),
            prompt=prompt,
            model_used=model_used,
            fallback_reason=fallback_reason,
            detail=detail,
            trust_status=trust,
            summary_lines=summaries,
        )
