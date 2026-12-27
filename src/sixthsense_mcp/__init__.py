"""SixthSense v2 single-process MCP server package."""

from __future__ import annotations

from .server import EXPECTED_TOOL_COUNT, LocalHTTP, TOOL_NAMES, build_server

__version__ = "2.0.0"

__all__ = [
    "EXPECTED_TOOL_COUNT",
    "LocalHTTP",
    "TOOL_NAMES",
    "__version__",
    "build_server",
]
