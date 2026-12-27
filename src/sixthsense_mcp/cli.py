"""Command-line entrypoint for ``sixthsense-mcp`` (v2.3 shared core daemon + thin stdio proxy)."""

from __future__ import annotations

import argparse
import os

from .schemas import SIXTHSENSE_VERSION
from .server import EXPECTED_TOOL_COUNT, TOOL_NAMES, run_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sixthsense-mcp",
        description=f"SixthSense v{SIXTHSENSE_VERSION} shared single-daemon Windows Desktop + AV Studio + Self-Learning MCP server",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "http"),
        default=os.environ.get("SIXTHSENSE_MCP_TRANSPORT", "stdio"),
        help="MCP transport mode (default: stdio thin proxy -> shared core daemon)",
    )
    parser.add_argument("--daemon", action="store_true", help="Run the resident single-instance Core Daemon on 127.0.0.1")
    parser.add_argument("--standalone", action="store_true", help="Run direct in-process stdio server without connecting to shared daemon")
    parser.add_argument("--host-name", default="", help="Optional explicit host label reported to the shared daemon (e.g. 'VS Code')")
    parser.add_argument("--http", metavar="HOST:PORT", default="", help="Shorthand for --transport streamable-http on 127.0.0.1:PORT")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host for HTTP/daemon transport (must be 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8766, help="Bind port for HTTP/daemon transport")
    parser.add_argument("--list-tools", action="store_true", help="Print the registered tool names and exit")
    args = parser.parse_args(argv)

    if args.list_tools:
        print(f"SixthSense v{SIXTHSENSE_VERSION} tools ({EXPECTED_TOOL_COUNT}):")
        for name in TOOL_NAMES:
            print(f"  - {name}")
        return 0

    transport = args.transport
    host = args.host
    port = args.port
    if args.http:
        host, port_s = args.http.rsplit(":", 1)
        port = int(port_s)
        transport = "streamable-http"

    run_server(
        transport=transport,
        host=host,
        port=port,
        standalone=bool(args.standalone),
        daemon=bool(args.daemon),
        host_name=args.host_name,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
