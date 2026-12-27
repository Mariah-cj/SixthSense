"""End-to-end verify Freefall MCP over stdio and Streamable HTTP.

Uses the local project ``.venv`` and writes ``.bridge/mcp_transports.json``
with tool names/counts and auth checks.  No token is ever persisted.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from mcp_http_probe import verify_http  # noqa: E402
from mcp_probe_common import (  # noqa: E402
    EXPECTED_TOOL_COUNT,
    ROOT,
    atomic_write_json,
    base_env,
    verify_stdio,
)


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Freefall MCP stdio and Streamable HTTP transports")
    parser.add_argument("--output", default=".bridge/mcp_transports.json")
    args = parser.parse_args(argv)
    output = Path(args.output)
    if not output.is_absolute():
        output = ROOT / output
    started = time.monotonic()
    (ROOT / ".bridge").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mcp-verify-state-", dir=str(ROOT / ".bridge")) as td:
        env = base_env(Path(td) / "state.json")
        stdio = verify_stdio(env)
        http = verify_http(env)
    stdio_ok = bool(stdio.get("ok"))
    http_401 = http.get("status_without_token") == 401
    http_ok = bool(http.get("ok_with_token"))
    tool_count = int(stdio.get("tool_count") or http.get("tool_count") or 0)
    tool_lists_match = stdio.get("tool_names") == http.get("tool_names") and tool_count == EXPECTED_TOOL_COUNT
    ok = stdio_ok and http_401 and http_ok and tool_lists_match
    payload: dict[str, Any] = {
        "task": "M1-05a",
        "ok": ok,
        "stdio_mcp_ok": stdio_ok,
        "http_mcp_401_without_token": http_401,
        "http_mcp_ok_with_token": http.get("ok_with_token", False),
        "tool_count": tool_count,
        "tool_names": stdio.get("tool_names", []),
        "stdio": stdio,
        "http": http,
        "tool_lists_match": tool_lists_match,
        "duration_s": round(time.monotonic() - started, 3),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    atomic_write_json(output, payload)
    print(
        f"verify_mcp_transports: ok={ok} stdio={stdio_ok} "
        f"http_401_without_token={http_401} http_with_token={http_ok} "
        f"tool_count={tool_count} -> {output}"
    )
    if not ok:
        for name, section in (("stdio", stdio), ("http", http)):
            errs = section.get("errors") or []
            if errs:
                print(f"{name} errors: {errs}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())