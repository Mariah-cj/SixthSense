"""SixthSense v2.2 single-process Windows desktop eye-hand engine with visible 4-state shell."""

from __future__ import annotations

__all__ = [
    "ACTION_LOG",
    "AccessPolicy",
    "ActionLog",
    "CaptureMeta",
    "ControlOverlay",
    "OVERLAY",
    "SystemTray",
    "normalize_app_name",
]

from .action_log import ACTION_LOG, ActionLog
from .overlay import OVERLAY, ControlOverlay
from .policy import AccessPolicy, normalize_app_name
from .tray import SystemTray
from .win32_input import CaptureMeta
