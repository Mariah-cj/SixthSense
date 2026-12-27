"""Streamable HTTP MCP auth/handshake verifier (uses the shared probe helpers)."""

from __future__ import annotations

import secrets
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from mcp_probe_common import (  # noqa: E402
    EXPECTED_TOOL_COUNT,
    PROTOCOL_VERSION,
    ROOT,
    error_text,
    extract_result,
    extract_tool_names,
    find_response,
    free_port,
    init_payload,
    mcp_command,
    parse_http_messages,
    port_is_free,
    tools_payload,
)


def verify_http(env_template: dict[str, str]) -> dict[str, Any]:
    import httpx

    started = time.monotonic()
    port = free_port()
    token = secrets.token_hex(32)  # 64 printable ASCII chars; never written out
    url = f"http://127.0.0.1:{port}/mcp"
    env = dict(env_template)
    env["SIXTHSENSE_MCP_TOKEN"] = token
    stderr_lines: deque[str] = deque(maxlen=120)
    stdout_lines: deque[str] = deque(maxlen=40)
    result: dict[str, Any] = {
        "url": url, "port": port, "token_configured": True,
        "status_without_token": None, "status_with_wrong_token": None,
        "ok_with_token": False, "tool_count": 0, "tool_names": [],
        "process_exited": False, "port_released": False, "errors": [],
    }
    proc: subprocess.Popen[str] | None = None
    client: Any = None

    def drain(stream: Any, sink: deque[str]) -> None:
        if stream is None:
            return
        try:
            for line in stream:
                sink.append(line.rstrip("\r\n"))
        except Exception:
            pass

    try:
        extra: dict[str, Any] = {}
        if sys.platform == "win32":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            extra["startupinfo"] = si
            extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            mcp_command() + ["--http", f"127.0.0.1:{port}"],
            cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1,
            **extra,
        )
        result["pid"] = proc.pid
        threading.Thread(target=drain, args=(proc.stdout, stdout_lines), name="mcp-http-out", daemon=True).start()
        threading.Thread(target=drain, args=(proc.stderr, stderr_lines), name="mcp-http-err", daemon=True).start()

        ready = False
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"HTTP server exited early rc={proc.returncode}: {' | '.join(list(stderr_lines)[-5:])}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                    ready = True
                    break
            except OSError:
                time.sleep(0.15)
        if not ready:
            raise TimeoutError(f"HTTP server did not listen on 127.0.0.1:{port} within 20s")

        client = httpx.Client(
            timeout=httpx.Timeout(15.0), trust_env=False, follow_redirects=False,
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        )
        no_auth = client.post(url, json=init_payload(1))
        result["status_without_token"] = no_auth.status_code
        wrong = client.post(url, headers={"Authorization": "Bearer " + "0" * 64}, json=init_payload(1))
        result["status_with_wrong_token"] = wrong.status_code
        if no_auth.status_code != 401:
            result["errors"].append(f"expected 401 without token, got {no_auth.status_code}")

        session_id: str | None = None
        protocol_version: str | None = None

        def auth_headers(*, include_protocol: bool = True) -> dict[str, str]:
            headers = {"Authorization": f"Bearer {token}"}
            if session_id:
                headers["Mcp-Session-Id"] = session_id
            if include_protocol and protocol_version:
                headers["MCP-Protocol-Version"] = protocol_version
            return headers

        init_resp = client.post(url, headers=auth_headers(include_protocol=False), json=init_payload(1))
        if init_resp.status_code != 200:
            raise AssertionError(f"initialize HTTP {init_resp.status_code}: {init_resp.text[:300]}")
        session_id = init_resp.headers.get("mcp-session-id") or session_id
        init_result = extract_result(find_response(parse_http_messages(init_resp), 1), "HTTP initialize")
        protocol_version = str(init_result.get("protocolVersion") or PROTOCOL_VERSION)
        result["protocol_version"] = protocol_version
        result["server_info"] = init_result.get("serverInfo")
        result["session_id_returned"] = bool(session_id)

        note_resp = client.post(url, headers=auth_headers(), json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        result["status_notification"] = note_resp.status_code
        if note_resp.status_code not in (200, 202, 204):
            result["errors"].append(f"notifications/initialized returned {note_resp.status_code}")

        tools_resp = client.post(url, headers=auth_headers(), json=tools_payload(2))
        if tools_resp.status_code != 200:
            raise AssertionError(f"tools/list HTTP {tools_resp.status_code}: {tools_resp.text[:300]}")
        names = extract_tool_names(extract_result(find_response(parse_http_messages(tools_resp), 2), "HTTP tools/list"))
        result["tool_count"] = len(names)
        result["tool_names"] = names
        result["ok_with_token"] = (
            result["status_without_token"] == 401
            and result["status_with_wrong_token"] == 401
            and len(names) == EXPECTED_TOOL_COUNT
            and not result["errors"]
        )
        if len(names) != EXPECTED_TOOL_COUNT:
            result["errors"].append(f"expected {EXPECTED_TOOL_COUNT} tools, got {len(names)}")
    except Exception as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if proc is not None:
            if proc.poll() is None:
                result["stopped_by_verifier"] = True
                if sys.platform == "win32":
                    # The venv freefall.exe launcher may own a python child; kill the tree.
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True, timeout=5, check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                else:
                    proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3.0)
            result["returncode"] = proc.poll()
            result["process_exited"] = proc.poll() is not None
        deadline = time.monotonic() + 5.0
        released = False
        while time.monotonic() < deadline:
            if port_is_free(port):
                released = True
                break
            time.sleep(0.1)
        result["port_released"] = released
        if not released:
            result["errors"].append(f"port {port} still in use after server exit")
        result["stderr_tail"] = list(stderr_lines)[-10:]
        result["stdout_tail"] = list(stdout_lines)[-5:]
        result["duration_s"] = round(time.monotonic() - started, 3)
    result["ok_with_token"] = bool(result["ok_with_token"] and result["process_exited"] and result["port_released"])
    return result