import random
import re

from PyQt6.QtCore import QEasingCurve, QPoint, QRect, QVariantAnimation
from PyQt6.QtGui import QCursor, QGuiApplication

from core.logger import get_logger
from core.utils.config import load_config, save_config

logger = get_logger("window_navigator")

WINDOW_EDGE_MARGIN = 16
WINDOW_NUDGE_STEP = 180
WHOOSH_DURATION_MS = 320

MOVE_PHRASES = {
    "default": [
        "Вжух! И я уже тут ✨",
        "Оп-ля, переезжаю!",
        "Перелёт по оперативке завершён успешно 🚀",
        "Сделано! Отсюда обзор даже лучше 😉",
    ],
    "corner": [
        "Вжух в угол! Буду наблюдать за тобой отсюда 🦝",
        "Поняла-поняла, паркуюсь в уголке, не мешаю ✨",
    ],
    "center": [
        "Вжух — и снова в центре вселенной! ✨",
        "Возвращаюсь на главную сцену 😉",
    ],
    "nudge": [
        "Чуть-чуть подвинулась, так лучше?",
        "Вжух на полкорпуса! 😉",
    ],
    "dodge": [
        "Ой, закрыла самое интересное? Уже улетаю!",
        "Пардон, освобождаю рабочее пространство ✨",
    ],
    "next_screen": [
        "Вжух на соседний монитор! Как тут с обзором? 🚀",
    ],
    "single_monitor": [
        "Я бы с радостью, но у нас пока только один монитор — лететь некуда 😉",
    ],
}

_CONFLICT_WORDS = (
    "трек",
    "песн",
    "музык",
    "перемота",
    "прокрут",
    "скролл",
    "листай",
    "громк",
    "звук",
    "видео",
    "фильм",
    "сериал",
)


def parse_window_move_command(text: str) -> str | None:
    low = re.sub(r"\s+", " ", str(text or "").lower().replace("ё", "е")).strip()
    if not low:
        return None
    if any(w in low for w in _CONFLICT_WORDS):
        return None

    next_screen_triggers = (
        "на второй экран",
        "на другой экран",
        "на следующий экран",
        "на второй монитор",
        "на другой монитор",
        "на следующий монитор",
        "соседний монитор",
        "соседний экран",
    )
    if any(t in low for t in next_screen_triggers):
        return "next_screen"

    has_left = any(w in low for w in ("лев", "влево", "налево", "слева"))
    has_right = any(w in low for w in ("прав", "вправо", "направо", "справа"))
    has_top = any(w in low for w in ("верх", "вверх", "наверх", "сверху"))
    has_bottom = any(w in low for w in ("нижн", "вниз", "низу", "снизу"))
    if "угол" in low or "уголок" in low or ((has_left or has_right) and (has_top or has_bottom)):
        if has_top and has_left:
            return "top_left"
        if has_top and has_right:
            return "top_right"
        if has_bottom and has_left:
            return "bottom_left"
        if has_bottom and has_right:
            return "bottom_right"
        if has_left:
            return "top_left"
        if has_right:
            return "top_right"
        if has_top:
            return "top_right"
        if has_bottom:
            return "bottom_right"
        return "dodge"

    if any(w in low for w in ("левее",)):
        return "nudge_left"
    if any(w in low for w in ("правее",)):
        return "nudge_right"
    if any(w in low for w in ("выше",)) and any(
        k in low for k in ("чуть", "немного", "подвин", "сдвин", "подним", "перемест", "уйд", "встань", "лети", "отлет")
    ):
        return "nudge_up"
    if any(w in low for w in ("ниже",)) and any(
        k in low for k in ("чуть", "немного", "подвин", "сдвин", "опуст", "перемест", "уйд", "встань", "лети", "отлет")
    ):
        return "nudge_down"

    dodge_triggers = (
        "отойди",
        "не мешай",
        "уйди в сторону",
        "отлети в сторону",
        "сдвинься в сторону",
        "подвинься в сторону",
        "уйди в бок",
        "сдвинься в бок",
        "закрыла обзор",
        "перекрыла экран",
        "освободи экран",
        "закрываешь экран",
        "закрываешь обзор",
        "уберись в сторону",
        "мешаешь смотреть",
    )
    if any(t in low for t in dodge_triggers):
        return "dodge"

    center_triggers = (
        "в середину",
        "на середину",
        "посередине",
        "по центру",
        "в центр экрана",
        "вернись в центр",
        "в центр",
    )
    if any(t in low for t in center_triggers):
        return "center"

    edge_map = (
        (("влево", "налево", "к левому краю", "левый край", "в левую часть", "на левую сторону", "слева"), "left"),
        (("вправо", "направо", "к правому краю", "правый край", "в правую часть", "на правую сторону", "справа"), "right"),
        (("вверх", "наверх", "к верхнему краю", "верхний край", "в верхнюю часть", "наверх экрана"), "top"),
        (("вниз", "к нижнему краю", "нижний край", "в нижнюю часть", "вниз экрана"), "bottom"),
    )
    for triggers, target in edge_map:
        if any(t in low for t in triggers):
            return target

    return None


def pick_move_phrase(move_target: str, single_monitor: bool = False) -> str:
    if single_monitor:
        return random.choice(MOVE_PHRASES["single_monitor"])
    if move_target in ("top_left", "top_right", "bottom_left", "bottom_right"):
        return random.choice(MOVE_PHRASES["corner"])
    if move_target == "center":
        return random.choice(MOVE_PHRASES["center"])
    if move_target.startswith("nudge_"):
        return random.choice(MOVE_PHRASES["nudge"])
    if move_target == "dodge":
        return random.choice(MOVE_PHRASES["dodge"])
    if move_target == "next_screen":
        return random.choice(MOVE_PHRASES["next_screen"])
    return random.choice(MOVE_PHRASES["default"])


def clamp_point_to_rect(x: int, y: int, win_w: int, win_h: int, avail: QRect, margin: int = WINDOW_EDGE_MARGIN) -> QPoint:
    min_x = avail.left() + margin
    max_x = max(min_x, avail.right() - win_w - margin)
    min_y = avail.top() + margin
    max_y = max(min_y, avail.bottom() - win_h - margin)
    clamped_x = max(min_x, min(int(round(x)), max_x))
    clamped_y = max(min_y, min(int(round(y)), max_y))
    return QPoint(clamped_x, clamped_y)


def compute_target_position(
    move_target: str,
    cur_pos: QPoint,
    win_w: int,
    win_h: int,
    avail: QRect,
    cursor_pos: QPoint | None = None,
    screens_avail: list[QRect] | None = None,
    current_screen_idx: int = 0,
    margin: int = WINDOW_EDGE_MARGIN,
    nudge_step: int = WINDOW_NUDGE_STEP,
) -> tuple[QPoint | None, bool]:
    min_x = avail.left() + margin
    max_x = max(min_x, avail.right() - win_w - margin)
    min_y = avail.top() + margin
    max_y = max(min_y, avail.bottom() - win_h - margin)

    if move_target == "next_screen":
        if not screens_avail or len(screens_avail) <= 1:
            return None, True
        next_idx = (current_screen_idx + 1) % len(screens_avail)
        next_avail = screens_avail[next_idx]
        cur_span_x = max(1, max_x - min_x)
        cur_span_y = max(1, max_y - min_y)
        rel_x = max(0.0, min(1.0, (cur_pos.x() - min_x) / float(cur_span_x)))
        rel_y = max(0.0, min(1.0, (cur_pos.y() - min_y) / float(cur_span_y)))
        n_min_x = next_avail.left() + margin
        n_max_x = max(n_min_x, next_avail.right() - win_w - margin)
        n_min_y = next_avail.top() + margin
        n_max_y = max(n_min_y, next_avail.bottom() - win_h - margin)
        tx = n_min_x + rel_x * (n_max_x - n_min_x)
        ty = n_min_y + rel_y * (n_max_y - n_min_y)
        return clamp_point_to_rect(tx, ty, win_w, win_h, next_avail, margin=margin), False

    if move_target == "left":
        return clamp_point_to_rect(min_x, cur_pos.y(), win_w, win_h, avail, margin=margin), False
    if move_target == "right":
        return clamp_point_to_rect(max_x, cur_pos.y(), win_w, win_h, avail, margin=margin), False
    if move_target == "top":
        return clamp_point_to_rect(cur_pos.x(), min_y, win_w, win_h, avail, margin=margin), False
    if move_target == "bottom":
        return clamp_point_to_rect(cur_pos.x(), max_y, win_w, win_h, avail, margin=margin), False
    if move_target == "center":
        cx = avail.left() + int((avail.width() - win_w) / 2)
        cy = avail.top() + int((avail.height() - win_h) / 2)
        return clamp_point_to_rect(cx, cy, win_w, win_h, avail, margin=margin), False

    if move_target == "top_left":
        return clamp_point_to_rect(min_x, min_y, win_w, win_h, avail, margin=margin), False
    if move_target == "top_right":
        return clamp_point_to_rect(max_x, min_y, win_w, win_h, avail, margin=margin), False
    if move_target == "bottom_left":
        return clamp_point_to_rect(min_x, max_y, win_w, win_h, avail, margin=margin), False
    if move_target == "bottom_right":
        return clamp_point_to_rect(max_x, max_y, win_w, win_h, avail, margin=margin), False

    if move_target == "nudge_left":
        return clamp_point_to_rect(cur_pos.x() - nudge_step, cur_pos.y(), win_w, win_h, avail, margin=margin), False
    if move_target == "nudge_right":
        return clamp_point_to_rect(cur_pos.x() + nudge_step, cur_pos.y(), win_w, win_h, avail, margin=margin), False
    if move_target == "nudge_up":
        return clamp_point_to_rect(cur_pos.x(), cur_pos.y() - nudge_step, win_w, win_h, avail, margin=margin), False
    if move_target == "nudge_down":
        return clamp_point_to_rect(cur_pos.x(), cur_pos.y() + nudge_step, win_w, win_h, avail, margin=margin), False

    if move_target == "dodge":
        ref = cursor_pos if cursor_pos is not None else QCursor.pos()
        center = avail.center()
        target_x = max_x if ref.x() <= center.x() else min_x
        target_y = max_y if ref.y() <= center.y() else min_y
        candidate = clamp_point_to_rect(target_x, target_y, win_w, win_h, avail, margin=margin)
        if abs(cur_pos.x() - candidate.x()) <= 40 and abs(cur_pos.y() - candidate.y()) <= 40:
            alt_x = min_x if target_x == max_x else max_x
            candidate = clamp_point_to_rect(alt_x, target_y, win_w, win_h, avail, margin=margin)
        return candidate, False

    return None, False


def _save_window_position(pos: QPoint, is_mini: bool = False) -> None:
    try:
        cfg = load_config()
        key = "mini_window_pos" if is_mini else "window_pos"
        cfg[key] = [int(pos.x()), int(pos.y())]
        save_config(cfg)
    except Exception as exc:
        logger.debug("Saving window position skipped: %s", exc)


def _set_window_flight_effects_paused(window, paused: bool) -> None:
    try:
        bg = getattr(window, "bg_frame", None)
        if bg is not None and hasattr(bg, "set_transition_paused"):
            bg.set_transition_paused(paused)
        mini_mic = getattr(window, "mini_mic", None)
        if mini_mic is not None and hasattr(mini_mic, "set_transition_paused"):
            mini_mic.set_transition_paused(paused)
    except Exception as exc:
        logger.debug("Whoosh effects pause toggle skipped: %s", exc)


def animate_window_to_position(
    window,
    target_pos: QPoint,
    is_mini: bool = False,
    persist: bool = True,
    on_finished=None,
) -> QVariantAnimation:
    prev = getattr(window, "_whoosh_anim", None)
    if prev is not None:
        try:
            prev.stop()
        except Exception as exc:
            logger.debug("Previous whoosh animation stop skipped: %s", exc)

    start_pos = QPoint(window.pos())
    end_pos = QPoint(target_pos)
    last_applied = [start_pos.x(), start_pos.y()]

    anim = QVariantAnimation(window)
    anim.setDuration(WHOOSH_DURATION_MS)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.setStartValue(start_pos)
    anim.setEndValue(end_pos)

    def _on_step(val):
        if isinstance(val, QPoint):
            nx, ny = val.x(), val.y()
            if nx != last_applied[0] or ny != last_applied[1]:
                last_applied[0] = nx
                last_applied[1] = ny
                window.move(nx, ny)

    def _on_done():
        _set_window_flight_effects_paused(window, False)
        if window.pos() != end_pos:
            window.move(end_pos)
        if persist:
            _save_window_position(window.pos(), is_mini=is_mini)
        if callable(on_finished):
            on_finished()

    anim.valueChanged.connect(_on_step)
    anim.finished.connect(_on_done)
    window._whoosh_anim = anim
    _set_window_flight_effects_paused(window, True)
    anim.start()
    return anim


def execute_window_move(
    window,
    move_target: str,
    is_mini: bool = False,
    persist: bool = True,
    on_finished=None,
) -> tuple[bool, str]:
    screens = QGuiApplication.screens() or []
    cur_screen = QGuiApplication.screenAt(window.geometry().center()) or QGuiApplication.primaryScreen()
    if cur_screen is None and screens:
        cur_screen = screens[0]
    avail = cur_screen.availableGeometry() if cur_screen is not None else QRect(0, 0, 1920, 1080)

    screens_avail = [s.availableGeometry() for s in screens] if screens else [avail]
    cur_idx = 0
    if cur_screen is not None and screens:
        for idx, scr in enumerate(screens):
            if scr is cur_screen or scr.availableGeometry() == avail:
                cur_idx = idx
                break

    target_pos, is_single_monitor = compute_target_position(
        move_target=move_target,
        cur_pos=window.pos(),
        win_w=max(1, window.width()),
        win_h=max(1, window.height()),
        avail=avail,
        cursor_pos=QCursor.pos(),
        screens_avail=screens_avail,
        current_screen_idx=cur_idx,
    )

    phrase = pick_move_phrase(move_target, single_monitor=is_single_monitor)
    if is_single_monitor or target_pos is None:
        return False, phrase

    animate_window_to_position(
        window,
        target_pos,
        is_mini=is_mini,
        persist=persist,
        on_finished=on_finished,
    )
    return True, phrase


def handle_whoosh_move_for_main_window(main_window, move_target: str) -> None:
    use_mini = bool(
        getattr(main_window, "is_mini_mode", False)
        and getattr(main_window, "mini_window", None) is not None
        and main_window.mini_window.isVisible()
    )
    target_win = main_window.mini_window if use_mini else main_window
    delivered = {"done": False}
    phrase_holder = {"text": ""}

    def _deliver_reply():
        if delivered["done"]:
            return
        delivered["done"] = True
        phrase = phrase_holder["text"]
        if not phrase:
            return
        chat_history = getattr(main_window, "chat_history", None)
        if chat_history is not None and hasattr(chat_history, "add_akira_message"):
            chat_history.add_akira_message(phrase, emotion="happy")
        elif chat_history is not None:
            chat_history.append(f"Акира: {phrase}")
        if not getattr(main_window, "is_game_mode", False) and not getattr(main_window, "is_muted", False):
            from audio.tts import is_night_whisper_hours
            use_whisper = is_night_whisper_hours() or bool(getattr(main_window, "config", {}).get("is_whisper_mode", False))
            main_window.speak_reply(phrase, is_whisper=use_whisper)

    moved, phrase = execute_window_move(
        target_win,
        move_target,
        is_mini=use_mini,
        on_finished=_deliver_reply,
    )
    phrase_holder["text"] = phrase
    if not moved:
        _deliver_reply()
