"""Safe mapping from presentation icon keys to FluentIcon values."""

from __future__ import annotations

from PyQt6.QtGui import QColor
from qfluentwidgets import FluentIcon, isDarkTheme


def get_tool_icon(icon_key: str) -> FluentIcon:
    """Return a FluentIcon by its uppercase enum key.

    Unknown and malformed keys deliberately fall back to a neutral generic
    developer-tools icon instead of raising AttributeError in a UI paint path.
    """

    key = str(icon_key or "").strip().upper()
    icon = getattr(FluentIcon, key, None) if key else None
    if isinstance(icon, FluentIcon):
        return icon
    return FluentIcon.DEVELOPER_TOOLS


def get_neutral_icon_color(alpha: int = 160) -> QColor:
    """A neutral, theme-aware semi-transparent icon color."""

    value = max(0, min(255, int(alpha)))
    if isDarkTheme():
        return QColor(255, 255, 255, value)
    return QColor(0, 0, 0, value)


def get_tool_qicon(icon_key: str, *, alpha: int = 160):
    """Render a tool icon with a neutral semi-transparent color."""

    return get_tool_icon(icon_key).icon(color=get_neutral_icon_color(alpha))


__all__ = [
    "get_neutral_icon_color",
    "get_tool_icon",
    "get_tool_qicon",
]
