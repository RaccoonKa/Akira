from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from core.logger import get_logger
from services.desktop_control.dispatcher import (
    cancel_confirmed_plan,
    execute_confirmed_plan,
    get_default_dispatcher,
    undo_last_desktop_action,
)
from services.desktop_control.intent_parser import DesktopIntent, parse_desktop_intent
from services.desktop_control.models import (
    ConfirmationPlan,
    DesktopActionResult,
    RiskLevel,
)

logger = get_logger("desktop_action_card")


class DesktopActionWorker(QThread):
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, intent: DesktopIntent, parent=None):
        super().__init__(parent)
        self._intent = intent

    def run(self):
        try:
            res = get_default_dispatcher().execute_intent(self._intent)
            self.completed.emit(res)
        except Exception as exc:
            logger.warning("DesktopActionWorker error: %s", exc)
            self.failed.emit(str(exc))


class DesktopPlanWorker(QThread):
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, plan_id: str = "", is_undo: bool = False, parent=None):
        super().__init__(parent)
        self._plan_id = plan_id
        self._is_undo = bool(is_undo)

    def run(self):
        try:
            if self._is_undo:
                res = undo_last_desktop_action()
            else:
                res = execute_confirmed_plan(self._plan_id)
            self.completed.emit(res)
        except Exception as exc:
            logger.warning("DesktopPlanWorker error: %s", exc)
            self.failed.emit(str(exc))


class DesktopActionCard(QFrame):
    action_completed = pyqtSignal(object)

    def __init__(
        self,
        plan: ConfirmationPlan,
        theme: str = "dark",
        font_family: str = "Segoe UI",
        parent=None,
    ):
        super().__init__(parent)
        self._plan = plan
        self._theme = theme
        self._font_family = font_family
        self._worker: DesktopPlanWorker | None = None
        self._done = False
        self._undone = False

        self.setObjectName("DesktopActionCard")
        self._build_ui()
        self._apply_style()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        is_red = self._plan.risk_level == RiskLevel.RED
        hdr_text = (
            "УПРАВЛЕНИЕ ПК • ПОДТВЕРЖДЕНИЕ (RED)"
            if is_red
            else "УПРАВЛЕНИЕ ПК • ПРЕДПРОСМОТР (YELLOW)"
        )
        self._hdr_lbl = QLabel(hdr_text)
        self._hdr_lbl.setFont(QFont(self._font_family, 8, QFont.Weight.Bold))
        root.addWidget(self._hdr_lbl)

        self.lbl_title = QLabel(self._plan.title)
        self.lbl_title.setWordWrap(True)
        self.lbl_title.setFont(QFont(self._font_family, 10, QFont.Weight.Bold))
        root.addWidget(self.lbl_title)

        preview_text = "\n".join(f"• {line}" for line in (self._plan.preview_lines or [])[:10])
        self.lbl_preview = QLabel(preview_text)
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setFont(QFont(self._font_family, 9))
        root.addWidget(self.lbl_preview)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setFont(QFont(self._font_family, 9, QFont.Weight.DemiBold))
        self.lbl_status.hide()
        root.addWidget(self.lbl_status)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.setContentsMargins(0, 4, 0, 0)

        confirm_label = "Завершить" if is_red else "Применить"
        self.btn_confirm = QPushButton(confirm_label)
        self.btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_confirm.setFixedHeight(28)
        self.btn_confirm.clicked.connect(self._on_confirm_clicked)

        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setFixedHeight(28)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)

        self.btn_undo = QPushButton("Откатить")
        self.btn_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_undo.setFixedHeight(28)
        self.btn_undo.clicked.connect(self._on_undo_clicked)
        self.btn_undo.hide()

        btn_row.addWidget(self.btn_confirm)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_undo)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

    def _apply_style(self):
        is_light = str(self._theme or "").lower() == "light"
        is_red = self._plan.risk_level == RiskLevel.RED
        if is_light:
            bg = "rgba(255, 255, 255, 0.94)"
            border = "rgba(220, 38, 38, 0.38)" if is_red else "rgba(15, 23, 42, 0.16)"
            fg = "#0f172a"
            sub = "#b91c1c" if is_red else "#334155"
            btn_primary_bg = "#dc2626" if is_red else "#0f172a"
            btn_primary_fg = "#ffffff"
            btn_sec_bg = "rgba(15, 23, 42, 0.08)"
            btn_sec_fg = "#0f172a"
        else:
            bg = "rgba(22, 24, 30, 0.92)"
            border = "rgba(239, 68, 68, 0.48)" if is_red else "rgba(222, 215, 196, 0.25)"
            fg = "#f1efe6"
            sub = "#f87171" if is_red else "#b9b3a3"
            btn_primary_bg = "#dc2626" if is_red else "#ded7c4"
            btn_primary_fg = "#ffffff" if is_red else "#111318"
            btn_sec_bg = "rgba(222, 215, 196, 0.12)"
            btn_sec_fg = "#ded7c4"

        self.setStyleSheet(
            f"QFrame#DesktopActionCard {{ background: {bg}; border: 1px solid {border}; border-radius: 10px; }}"
            f"QLabel {{ color: {fg}; background: transparent; }}"
        )
        self._hdr_lbl.setStyleSheet(f"color: {sub}; letter-spacing: 0.5px; background: transparent;")
        self.btn_confirm.setStyleSheet(
            f"QPushButton {{ background: {btn_primary_bg}; color: {btn_primary_fg}; "
            f"border: none; border-radius: 7px; padding: 0 14px; font-weight: 600; }}"
            f"QPushButton:disabled {{ opacity: 0.5; }}"
        )
        sec_style = (
            f"QPushButton {{ background: {btn_sec_bg}; color: {btn_sec_fg}; "
            f"border: 1px solid {border}; border-radius: 7px; padding: 0 12px; }}"
        )
        self.btn_cancel.setStyleSheet(sec_style)
        self.btn_undo.setStyleSheet(sec_style)

    def _on_confirm_clicked(self):
        if self._done or (self._worker is not None and self._worker.isRunning()):
            return
        self.btn_confirm.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.lbl_status.setText("Выполняю...")
        self.lbl_status.show()

        self._worker = DesktopPlanWorker(plan_id=self._plan.plan_id, is_undo=False, parent=self)
        self._worker.completed.connect(self._on_plan_finished)
        self._worker.failed.connect(self._on_plan_failed)
        self._worker.start()

    def _on_cancel_clicked(self):
        if self._done:
            return
        self._done = True
        self.btn_confirm.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        res = cancel_confirmed_plan(self._plan.plan_id)
        self.lbl_status.setText(res.summary)
        self.lbl_status.show()
        self.action_completed.emit(res)

    def _on_undo_clicked(self):
        if self._undone or (self._worker is not None and self._worker.isRunning()):
            return
        self.btn_undo.setEnabled(False)
        self.lbl_status.setText("Откатываю изменения...")
        self.lbl_status.show()

        self._worker = DesktopPlanWorker(is_undo=True, parent=self)
        self._worker.completed.connect(self._on_undo_finished)
        self._worker.failed.connect(self._on_plan_failed)
        self._worker.start()

    def _on_plan_finished(self, result: DesktopActionResult):
        self._done = True
        self.btn_confirm.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.lbl_status.setText(result.summary)
        self.lbl_status.show()
        if result.ok and result.undo_available:
            self.btn_undo.show()
            self.btn_undo.setEnabled(True)
        self.action_completed.emit(result)

    def _on_undo_finished(self, result: DesktopActionResult):
        self._undone = True
        self.btn_undo.setEnabled(False)
        self.lbl_status.setText(result.summary)
        self.lbl_status.show()
        self.action_completed.emit(result)

    def _on_plan_failed(self, err: str):
        self.lbl_status.setText(f"Ошибка: {err}")
        self.lbl_status.show()


def attach_desktop_action_card_to_chat(main_window, plan: ConfirmationPlan) -> None:
    chat_history = getattr(main_window, "chat_history", None)
    theme = getattr(main_window, "current_theme", "dark")
    font_family = getattr(chat_history, "font_family", "Segoe UI")
    card = DesktopActionCard(
        plan=plan,
        theme=theme,
        font_family=font_family,
        parent=getattr(chat_history, "_messages_container", chat_history),
    )
    if chat_history is not None and hasattr(chat_history, "feed_layout"):
        chat_history.feed_layout.addWidget(card)
        if hasattr(chat_history, "_schedule_scroll_bottom"):
            chat_history._schedule_scroll_bottom()
    elif hasattr(main_window, "stream_text_to_chat"):
        preview = "\n".join(plan.preview_lines[:6])
        main_window.stream_text_to_chat(f"{plan.title}\n{preview}")


def attach_desktop_action_card_to_studio(studio_frame, plan: ConfirmationPlan) -> None:
    card = DesktopActionCard(
        plan=plan,
        theme=getattr(studio_frame, "current_theme", "dark"),
        font_family=getattr(studio_frame, "font_family", "Segoe UI"),
        parent=getattr(studio_frame, "feed_widget", studio_frame),
    )
    if hasattr(studio_frame, "feed_layout"):
        studio_frame.feed_layout.addWidget(card)
    if hasattr(studio_frame, "_scroll_bottom"):
        studio_frame._scroll_bottom(force=True)


def _deliver_chat_result(main_window, outcome: DesktopActionResult | ConfirmationPlan) -> None:
    if isinstance(outcome, ConfirmationPlan):
        attach_desktop_action_card_to_chat(main_window, outcome)
        return
    if hasattr(main_window, "stream_text_to_chat"):
        main_window.stream_text_to_chat(outcome.summary)
    if outcome.speak_text and hasattr(main_window, "speak_reply"):
        try:
            main_window.speak_reply(outcome.speak_text, is_whisper=False)
        except Exception as exc:
            logger.debug("Desktop control voice reply skipped: %s", exc)


def _deliver_studio_result(studio_frame, outcome: DesktopActionResult | ConfirmationPlan) -> None:
    if isinstance(outcome, ConfirmationPlan):
        attach_desktop_action_card_to_studio(studio_frame, outcome)
        return
    if hasattr(studio_frame, "_append_system_notice"):
        studio_frame._append_system_notice(outcome.summary)
    if hasattr(studio_frame, "_scroll_bottom"):
        studio_frame._scroll_bottom(force=True)


def try_handle_chat_desktop_control(main_window, text: str) -> bool:
    intent = parse_desktop_intent(text)
    if intent is None:
        return False

    if intent.requires_main_thread:
        outcome = get_default_dispatcher().execute_intent(intent)
        _deliver_chat_result(main_window, outcome)
        return True

    worker = DesktopActionWorker(intent, parent=main_window)
    main_window._desktop_control_worker = worker
    worker.completed.connect(lambda res, mw=main_window: _deliver_chat_result(mw, res))
    worker.failed.connect(
        lambda err, mw=main_window: mw.stream_text_to_chat(f"⚠️ Ошибка управления ПК: {err}")
        if hasattr(mw, "stream_text_to_chat")
        else None
    )
    worker.start()
    return True


def try_handle_studio_desktop_control(studio_frame, text: str) -> bool:
    intent = parse_desktop_intent(text)
    if intent is None:
        return False

    if intent.requires_main_thread:
        outcome = get_default_dispatcher().execute_intent(intent)
        _deliver_studio_result(studio_frame, outcome)
        return True

    worker = DesktopActionWorker(intent, parent=studio_frame)
    studio_frame._desktop_control_worker = worker
    worker.completed.connect(lambda res, sf=studio_frame: _deliver_studio_result(sf, res))
    worker.failed.connect(
        lambda err, sf=studio_frame: sf._append_system_notice(f"⚠️ Ошибка управления ПК: {err}")
        if hasattr(sf, "_append_system_notice")
        else None
    )
    worker.start()
    return True
