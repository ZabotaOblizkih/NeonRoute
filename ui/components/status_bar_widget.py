"""Compatibility exports for the former QStatusBar implementation.

The production bottom bar is now a QWidget (`BottomStatusBar`). This module
keeps old imports/tests working while the compatibility adapter is phased out.
"""

from ui.components.bottom_status_bar import (
    AdaptiveActionButton,
    BottomStatusBar,
    HardwareChip,
    MainStatusBar,
    ServiceStatusBadge,
)

__all__ = [
    "AdaptiveActionButton",
    "BottomStatusBar",
    "HardwareChip",
    "MainStatusBar",
    "ServiceStatusBadge",
]
