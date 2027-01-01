from pathlib import Path
import threading
import time
from typing import Any

from core.logger import get_logger
from services.agent_adapters.platform_helpers import detect_os_platform
from services.desktop_control.clipboard_tools import InMemoryClipboardHistory, desktop_clipboard
from services.desktop_control.file_manager import (
    apply_organize_plan,
    plan_organize_directory,
    read_text_file_tail,
    search_files,
    undo_last_organize,
)
from services.desktop_control.file_tools import (
    convert_images,
    find_duplicate_files,
    merge_images_to_pdf,
    pack_archive,
    unpack_archive,
)
from services.desktop_control.intent_parser import DesktopIntent, parse_desktop_intent
from services.desktop_control.models import (
    ConfirmationPlan,
    DesktopActionResult,
    RiskLevel,
    load_desktop_control_config,
)
from services.desktop_control.system_inspector import (
    execute_kill_process,
    find_port_owner,
    get_disk_usage,
    get_docker_status,
    get_top_processes,
    prepare_kill_process,
)
from services.desktop_control.system_toggles import (
    adjust_brightness,
    get_brightness,
    list_audio_outputs,
    media_control,
    set_brightness,
    set_mic_mute,
    start_caffeine,
    stop_caffeine,
    switch_audio_output,
)
from services.desktop_control.window_hotkeys import send_active_window_hotkey
from services.desktop_control.window_scenes import (
    apply_scene,
    create_new_workspace,
    focus_window,
    list_windows,
    minimize_others,
    move_window_to_monitor,
    tile_two_windows,
)

logger = get_logger("desktop_control.dispatcher")


class DesktopControlDispatcher:
    def __init__(
        self,
        config_path: str | Path | None = None,
        scenes_path: str | Path | None = None,
        undo_journal_path: Path | None = None,
        clipboard_history: InMemoryClipboardHistory | None = None,
    ):
        self._config_path = config_path
        self._scenes_path = scenes_path
        self._undo_journal_path = undo_journal_path
        self._clipboard = clipboard_history if clipboard_history is not None else desktop_clipboard
        self._lock = threading.Lock()
        self._plans: dict[str, ConfirmationPlan] = {}

    def _prune_expired_locked(self, now: float | None = None) -> None:
        current = time.time() if now is None else float(now)
        expired_ids = [
            pid for pid, plan in self._plans.items()
            if plan.consumed or plan.is_expired(current)
        ]
        for pid in expired_ids:
            self._plans.pop(pid, None)

    def register_plan(self, plan: ConfirmationPlan) -> ConfirmationPlan:
        with self._lock:
            self._prune_expired_locked()
            self._plans[plan.plan_id] = plan
        return plan

    def get_plan(self, plan_id: str) -> ConfirmationPlan | None:
        with self._lock:
            plan = self._plans.get(str(plan_id or ""))
            if plan is None:
                return None
            if plan.consumed or plan.is_expired():
                return None
            return plan

    def cancel_plan(self, plan_id: str) -> DesktopActionResult:
        plat = detect_os_platform()
        with self._lock:
            plan = self._plans.pop(str(plan_id or ""), None)
        if plan is None:
            return DesktopActionResult(
                ok=False,
                action="cancel_plan",
                risk_level=RiskLevel.YELLOW,
                summary="План уже отменён, выполнен или устарел.",
                os_platform=plat,
                status="cancelled",
            )
        plan.consumed = True
        return DesktopActionResult(
            ok=True,
            action=plan.action,
            risk_level=plan.risk_level,
            summary="Действие отменено. Никаких изменений не внесено.",
            details={"plan_id": plan.plan_id},
            os_platform=plat,
            status="cancelled",
            speak_text="Отменила действие.",
        )

    def execute_confirmed_plan(
        self,
        plan_id: str,
        now: float | None = None,
        psutil_mod: Any = None,
    ) -> DesktopActionResult:
        plat = detect_os_platform()
        current = time.time() if now is None else float(now)
        with self._lock:
            plan = self._plans.get(str(plan_id or ""))
            if plan is None:
                return DesktopActionResult(
                    ok=False,
                    action="confirm_plan",
                    risk_level=RiskLevel.YELLOW,
                    summary="План подтверждения не найден или уже был использован.",
                    os_platform=plat,
                    status="error",
                )
            if plan.consumed:
                self._plans.pop(plan.plan_id, None)
                return DesktopActionResult(
                    ok=False,
                    action=plan.action,
                    risk_level=plan.risk_level,
                    summary="Этот план подтверждения уже был выполнен ранее.",
                    os_platform=plat,
                    status="error",
                )
            if plan.is_expired(current):
                self._plans.pop(plan.plan_id, None)
                return DesktopActionResult(
                    ok=False,
                    action=plan.action,
                    risk_level=plan.risk_level,
                    summary="Срок действия плана подтверждения истёк — запроси действие заново.",
                    os_platform=plat,
                    status="cancelled",
                )
            plan.consumed = True
            self._plans.pop(plan.plan_id, None)

        if plan.action == "organize_directory":
            return apply_organize_plan(
                plan.payload,
                journal_path=self._undo_journal_path,
            )

        if plan.action == "kill_process":
            return execute_kill_process(
                pid=int(plan.payload.get("pid", 0)),
                expected_name=str(plan.payload.get("expected_name", "")),
                force=bool(plan.payload.get("force", False)),
                psutil_mod=psutil_mod,
            )

        return DesktopActionResult(
            ok=False,
            action=plan.action,
            risk_level=plan.risk_level,
            summary=f"Неизвестный тип подтверждённого действия: {plan.action}",
            os_platform=plat,
            status="error",
        )

    def execute_intent(self, intent: DesktopIntent) -> DesktopActionResult | ConfirmationPlan:
        cfg = load_desktop_control_config(self._config_path)
        ttl_sec = float(cfg.get("confirmation_ttl_sec", 300))
        act = intent.action
        p = intent.params

        if act == "top_processes":
            return get_top_processes(sort_by=str(p.get("sort_by", "ram")))
        if act == "disk_usage":
            return get_disk_usage()
        if act == "port_owner":
            return find_port_owner(int(p.get("port", 0)))
        if act == "docker_status":
            return get_docker_status()
        if act == "kill_process":
            res = prepare_kill_process(
                target=p.get("target", ""),
                force=bool(p.get("force", False)),
                ttl_sec=ttl_sec,
            )
            return self.register_plan(res) if isinstance(res, ConfirmationPlan) else res

        if act == "search_files":
            return search_files(
                query=str(p.get("query", "")),
                extension=str(p.get("extension", "")),
                days=p.get("days"),
                min_size_mb=p.get("min_size_mb"),
                largest=bool(p.get("largest", False)),
                limit=int(p.get("limit", 10)),
            )
        if act == "read_file_tail":
            return read_text_file_tail(
                path_str=str(p.get("path", "")),
                lines=p.get("lines"),
                config_path=self._config_path,
            )
        if act == "organize_directory":
            res = plan_organize_directory(
                target=str(p.get("target", "downloads")),
                config=cfg,
                ttl_sec=ttl_sec,
            )
            return self.register_plan(res) if isinstance(res, ConfirmationPlan) else res
        if act == "undo_organize":
            return undo_last_organize(journal_path=self._undo_journal_path)
        if act == "pack_archive":
            return pack_archive(
                source=str(p.get("source", "")),
                archive_format=str(p.get("archive_format", "zip")),
                config_path=self._config_path,
            )
        if act == "unpack_archive":
            return unpack_archive(
                archive_source=str(p.get("source", "")),
                config_path=self._config_path,
            )
        if act == "find_duplicates":
            return find_duplicate_files(
                target=str(p.get("target", "")),
                config_path=self._config_path,
            )
        if act == "convert_images":
            return convert_images(
                source=str(p.get("source", "")),
                target_format=str(p.get("target_format", "png")),
                config_path=self._config_path,
            )
        if act == "merge_images_pdf":
            return merge_images_to_pdf(
                sources=p.get("sources", ""),
                config_path=self._config_path,
            )

        if act == "new_workspace":
            return create_new_workspace()
        if act == "active_hotkey":
            return send_active_window_hotkey(
                hotkey_action=str(p.get("hotkey", "")),
                steps=int(p.get("steps", 1)),
            )

        if act == "list_windows":
            return list_windows()
        if act == "focus_window":
            return focus_window(str(p.get("query", "")))
        if act == "minimize_others":
            return minimize_others()
        if act == "tile_windows":
            return tile_two_windows([str(p.get("left", ""))], [str(p.get("right", ""))])
        if act == "move_window_monitor":
            return move_window_to_monitor(str(p.get("query", "")), int(p.get("monitor_index", 1)))
        if act == "apply_scene":
            return apply_scene(str(p.get("scene", "")), scenes_path=self._scenes_path)

        if act == "brightness_get":
            return get_brightness()
        if act == "brightness_set":
            return set_brightness(int(p.get("percent", 70)))
        if act == "brightness_adjust":
            return adjust_brightness(int(p.get("delta", 15)))
        if act == "audio_list":
            return list_audio_outputs()
        if act == "audio_switch":
            return switch_audio_output(str(p.get("target", "")), config_path=self._config_path)
        if act == "mic_mute":
            return set_mic_mute(p.get("muted", True))
        if act == "caffeine_on":
            return start_caffeine(minutes=p.get("minutes"), config_path=self._config_path)
        if act == "caffeine_off":
            return stop_caffeine()
        if act == "media_control":
            return media_control(str(p.get("command", "play_pause")))

        if act == "clipboard_history":
            return self._clipboard.list_history_result()
        if act == "clipboard_restore":
            return self._clipboard.restore_item_result(int(p.get("index", 2)))
        if act == "clipboard_format_json":
            return self._clipboard.format_json_result()

        return DesktopActionResult(
            ok=False,
            action=act,
            risk_level=RiskLevel.GREEN,
            summary=f"Команда «{act}» пока не поддерживается.",
            os_platform=detect_os_platform(),
            status="error",
        )

    def handle(self, text: str) -> DesktopActionResult | ConfirmationPlan | None:
        intent = parse_desktop_intent(text)
        if intent is None:
            return None
        try:
            return self.execute_intent(intent)
        except Exception as exc:
            logger.warning("Desktop control execution error (%s): %s", intent.action, exc)
            return DesktopActionResult(
                ok=False,
                action=intent.action,
                risk_level=RiskLevel.GREEN,
                summary=f"Не удалось выполнить действие: {exc}",
                os_platform=detect_os_platform(),
                status="error",
            )


_DEFAULT_DISPATCHER = DesktopControlDispatcher()


def get_default_dispatcher() -> DesktopControlDispatcher:
    return _DEFAULT_DISPATCHER


def handle_desktop_control(text: str) -> DesktopActionResult | ConfirmationPlan | None:
    return _DEFAULT_DISPATCHER.handle(text)


def execute_confirmed_plan(plan_id: str) -> DesktopActionResult:
    return _DEFAULT_DISPATCHER.execute_confirmed_plan(plan_id)


def cancel_confirmed_plan(plan_id: str) -> DesktopActionResult:
    return _DEFAULT_DISPATCHER.cancel_plan(plan_id)


def undo_last_desktop_action() -> DesktopActionResult:
    return undo_last_organize()


def shutdown_desktop_control() -> None:
    try:
        stop_caffeine()
    except Exception as exc:
        logger.debug("Caffeine stop during shutdown skipped: %s", exc)
    try:
        desktop_clipboard.detach_qt_clipboard()
    except Exception as exc:
        logger.debug("Clipboard detach during shutdown skipped: %s", exc)
