from importlib import import_module

_CHAT_WIDGET_EXPORTS = (
    "AkiraMicWidget",
    "AkiraMiniMicWidget",
    "BackgroundFrame",
    "ChatFrame",
    "ChatHistoryFeed",
    "EmotionHoverButton",
    "ThinkingLabel",
    "render_svg_icon",
)

__all__ = list(_CHAT_WIDGET_EXPORTS)


def __getattr__(name: str):
    if name in _CHAT_WIDGET_EXPORTS:
        mod = import_module("gui.widgets.chat_widgets")
        val = getattr(mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
