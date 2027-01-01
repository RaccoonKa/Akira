from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from core.logger import get_logger
from services.agent_adapters.antigravity_adapter import AntigravityAdapter
from services.agent_adapters.base import POINTER_PROMPT, DispatchResult
from services.agent_adapters.codex_adapter import CodexAdapter
from services.project_dispatcher import (
    detect_project_dispatch_intent,
    dispatch_project_task,
    preview_project_dispatch,
)

logger = get_logger("project_dispatch_card")


class ProjectDispatchWorker(QThread):
    finished_dispatch = pyqtSignal(object)
    failed_dispatch = pyqtSignal(str)

    def __init__(
        self,
        idea: str,
        notes: str = "",
        agent: str | None = None,
        auto_submit: bool | None = None,
        slug_override: str | None = None,
        clipboard_preseeded: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._idea = idea
        self._notes = notes
        self._agent = agent
        self._auto_submit = auto_submit
        self._slug_override = slug_override
        self._clipboard_preseeded = bool(clipboard_preseeded)

    def run(self):
        try:
            clip_fn = (lambda _txt: True) if self._clipboard_preseeded else None
            adapters = (
                {
                    "antigravity": AntigravityAdapter(qt_clipboard_fn=clip_fn),
                    "codex": CodexAdapter(qt_clipboard_fn=clip_fn),
                }
                if clip_fn is not None
                else None
            )
            res = dispatch_project_task(
                idea=self._idea,
                notes=self._notes,
                agent=self._agent,
                auto_submit=self._auto_submit,
                slug_override=self._slug_override,
                dry_run=False,
                adapter_registry=adapters,
            )
            self.finished_dispatch.emit(res)
        except Exception as exc:
            logger.warning("Project dispatch worker error: %s", exc)
            self.failed_dispatch.emit(str(exc))


class ProjectDispatchCard(QFrame):
    dispatch_completed = pyqtSignal(object)

    def __init__(
        self,
        idea: str,
        notes: str = "",
        agent: str = "antigravity",
        preview_data: dict | None = None,
        theme: str = "dark",
        font_family: str = "Segoe UI",
        auto_launch: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._idea = idea
        self._notes = notes
        self._agent = agent
        self._preview = dict(preview_data or {})
        self._theme = theme
        self._font_family = font_family
        self._worker: ProjectDispatchWorker | None = None
        self._done = False

        self.setObjectName("ProjectDispatchCard")
        self._build_ui()
        self._apply_style()

        if auto_launch:
            self._on_launch_clicked()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        hdr = QLabel("ДИСПЕТЧЕР ПРОЕКТОВ • ПРЕДПРОСМОТР")
        hdr.setFont(QFont(self._font_family, 8, QFont.Weight.Bold))
        self._hdr_lbl = hdr
        root.addWidget(hdr)

        slug = str(self._preview.get("slug") or "new-project")
        proj_dir = str(self._preview.get("project_dir") or "")
        conductor = str(self._preview.get("preferred_conductor") or "uchuu -> kaiho -> kasumi")

        self.lbl_meta = QLabel(
            f"Папка: {slug}\n"
            f"Путь: {proj_dir}\n"
            f"Агент: {self._agent}  |  Дирижёр: {conductor}"
        )
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setFont(QFont(self._font_family, 9))
        root.addWidget(self.lbl_meta)

        summary = self._preview.get("summary_lines") or []
        summary_text = "\n".join(f"• {line}" for line in summary[:4])
        self.lbl_summary = QLabel(summary_text)
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setFont(QFont(self._font_family, 9))
        root.addWidget(self.lbl_summary)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setFont(QFont(self._font_family, 9, QFont.Weight.DemiBold))
        self.lbl_status.hide()
        root.addWidget(self.lbl_status)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.setContentsMargins(0, 4, 0, 0)

        self.btn_launch = QPushButton("Запустить")
        self.btn_launch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_launch.setFixedHeight(28)
        self.btn_launch.clicked.connect(self._on_launch_clicked)

        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setFixedHeight(28)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)

        btn_row.addWidget(self.btn_launch)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

    def _apply_style(self):
        is_light = str(self._theme or "").lower() == "light"
        if is_light:
            bg = "rgba(255, 255, 255, 0.94)"
            border = "rgba(15, 23, 42, 0.16)"
            fg = "#0f172a"
            sub = "#334155"
            btn_primary_bg = "#0f172a"
            btn_primary_fg = "#ffffff"
            btn_sec_bg = "rgba(15, 23, 42, 0.08)"
            btn_sec_fg = "#0f172a"
        else:
            bg = "rgba(22, 24, 30, 0.92)"
            border = "rgba(222, 215, 196, 0.25)"
            fg = "#f1efe6"
            sub = "#b9b3a3"
            btn_primary_bg = "#ded7c4"
            btn_primary_fg = "#111318"
            btn_sec_bg = "rgba(222, 215, 196, 0.12)"
            btn_sec_fg = "#ded7c4"

        self.setStyleSheet(
            f"QFrame#ProjectDispatchCard {{ background: {bg}; border: 1px solid {border}; border-radius: 10px; }}"
            f"QLabel {{ color: {fg}; background: transparent; }}"
        )
        self._hdr_lbl.setStyleSheet(f"color: {sub}; letter-spacing: 0.5px; background: transparent;")
        self.btn_launch.setStyleSheet(
            f"QPushButton {{ background: {btn_primary_bg}; color: {btn_primary_fg}; "
            f"border: none; border-radius: 7px; padding: 0 14px; font-weight: 600; }}"
            f"QPushButton:disabled {{ opacity: 0.5; }}"
        )
        self.btn_cancel.setStyleSheet(
            f"QPushButton {{ background: {btn_sec_bg}; color: {btn_sec_fg}; "
            f"border: 1px solid {border}; border-radius: 7px; padding: 0 12px; }}"
        )

    def _on_launch_clicked(self):
        if self._done or (self._worker is not None and self._worker.isRunning()):
            return
        self.btn_launch.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.lbl_status.setText("Генерирую TASK.md и открываю VS Code...")
        self.lbl_status.show()

        clipboard_ok = False
        app = QApplication.instance()
        if app is not None and app.clipboard() is not None:
            try:
                app.clipboard().setText(POINTER_PROMPT)
                clipboard_ok = True
            except Exception as exc:
                logger.debug("Pre-seeding Qt clipboard skipped: %s", exc)

        self._worker = ProjectDispatchWorker(
            idea=self._idea,
            notes=self._notes,
            agent=self._agent,
            clipboard_preseeded=clipboard_ok,
            parent=self,
        )
        self._worker.finished_dispatch.connect(self._on_dispatch_finished)
        self._worker.failed_dispatch.connect(self._on_dispatch_failed)
        self._worker.start()

    def _on_cancel_clicked(self):
        if self._done:
            return
        self._done = True
        self.btn_launch.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.lbl_status.setText("Отменено. Папка не создавалась.")
        self.lbl_status.show()

    def _on_dispatch_finished(self, result: DispatchResult):
        self._done = True
        self.btn_launch.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        slug = self._preview.get("slug") or ""
        model_info = result.model_used or "—"
        fb = f" (фолбэк: {result.fallback_reason})" if result.fallback_reason else ""
        self.lbl_meta.setText(
            f"Папка: {slug or result.project_dir}\n"
            f"Путь: {result.project_dir}\n"
            f"Агент: {result.agent}  |  Дирижёр: {model_info}{fb}"
        )
        if result.summary_lines:
            self.lbl_summary.setText("\n".join(f"• {line}" for line in result.summary_lines[:4]))
        self.lbl_status.setText(f"Статус: {result.status} — {result.detail}")
        self.lbl_status.show()
        self.dispatch_completed.emit(result)

    def _on_dispatch_failed(self, err: str):
        self._done = True
        self.btn_launch.setEnabled(True)
        self.btn_cancel.setEnabled(True)
        self.lbl_status.setText(f"Ошибка запуска: {err}")
        self.lbl_status.show()


def _build_preview_or_error(intent: dict) -> tuple[dict | None, str]:
    try:
        preview = preview_project_dispatch(
            idea=intent["idea"],
            notes=intent.get("notes", ""),
            agent=intent.get("agent", "antigravity"),
        )
        return preview, ""
    except Exception as exc:
        return None, str(exc)


def try_handle_chat_project_dispatch(main_window, text: str) -> bool:
    intent = detect_project_dispatch_intent(text)
    if not intent:
        from gui.widgets.desktop_action_card import try_handle_chat_desktop_control
        return try_handle_chat_desktop_control(main_window, text)

    preview, err = _build_preview_or_error(intent)
    chat_history = getattr(main_window, "chat_history", None)
    if err or preview is None:
        if hasattr(main_window, "stream_text_to_chat"):
            main_window.stream_text_to_chat(f"⚠️ Не удалось подготовить проект: {err}")
        return True

    theme = getattr(main_window, "current_theme", "dark")
    font_family = getattr(chat_history, "font_family", "Segoe UI")
    card = ProjectDispatchCard(
        idea=intent["idea"],
        notes=intent.get("notes", ""),
        agent=intent["agent"],
        preview_data=preview,
        theme=theme,
        font_family=font_family,
        auto_launch=bool(intent.get("immediate", False)),
        parent=getattr(chat_history, "_messages_container", chat_history),
    )

    if chat_history is not None and hasattr(chat_history, "feed_layout"):
        chat_history.feed_layout.addWidget(card)
        if hasattr(chat_history, "_schedule_scroll_bottom"):
            chat_history._schedule_scroll_bottom()
    elif hasattr(main_window, "stream_text_to_chat"):
        main_window.stream_text_to_chat(
            f"Подготовлен предпросмотр проекта: {preview['project_dir']} ({preview['agent']})."
        )
    return True


def try_handle_studio_project_dispatch(studio_frame, text: str) -> bool:
    intent = detect_project_dispatch_intent(text)
    if not intent:
        from gui.widgets.desktop_action_card import try_handle_studio_desktop_control
        return try_handle_studio_desktop_control(studio_frame, text)

    preview, err = _build_preview_or_error(intent)
    if err or preview is None:
        if hasattr(studio_frame, "_append_system_notice"):
            studio_frame._append_system_notice(f"⚠️ Не удалось подготовить проект: {err}")
        return True

    card = ProjectDispatchCard(
        idea=intent["idea"],
        notes=intent.get("notes", ""),
        agent=intent["agent"],
        preview_data=preview,
        theme=getattr(studio_frame, "current_theme", "dark"),
        font_family=getattr(studio_frame, "font_family", "Segoe UI"),
        auto_launch=bool(intent.get("immediate", False)),
        parent=getattr(studio_frame, "feed_widget", studio_frame),
    )
    if hasattr(studio_frame, "feed_layout"):
        studio_frame.feed_layout.addWidget(card)
    if hasattr(studio_frame, "_scroll_bottom"):
        studio_frame._scroll_bottom(force=True)
    return True
