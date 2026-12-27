"""Shared helpers and stdio verifier for SixthSense v2 MCP transport checks."""

from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL_VERSION = "2025-06-18"
EXPECTED_TOOL_COUNT = 19


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def mcp_command() -> list[str]:
    exe = Path(sys.executable).with_name("sixthsense-mcp.exe")
    if exe.exists():
        return [str(exe)]
    return [sys.executable, "-m", "sixthsense_mcp.cli"]


def base_env(state_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["SIXTHSENSE_STATE_PATH"] = str(state_path)
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    return env


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def error_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)[:800]


def parse_sse_messages(text: str) -> list[Any]:
    messages: list[Any] = []
    data_lines: list[str] = []

    def flush() -> None:
        if not data_lines:
            return
        raw = "\n".join(data_lines)
        data_lines.clear()
        try:
            messages.append(json.loads(raw))
        except json.JSONDecodeError:
            messages.append({"unparsed_sse": raw[:400]})

    for line in text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line == "":
            flush()
    flush()
    return messages


def parse_http_messages(response: Any) -> list[Any]:
    content_type = str(response.headers.get("content-type", "")).lower()
    if "text/event-stream" in content_type:
        return parse_sse_messages(response.text)
    if not response.text.strip():
        return []
    try:
        payload = response.json()
    except ValueError:
        return [{"unparsed": response.text[:400]}]
    return payload if isinstance(payload, list) else [payload]


def find_response(messages: list[Any], request_id: int) -> dict[str, Any]:
    for message in messages:
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    raise AssertionError(f"no JSON-RPC response for id={request_id}: {error_text(messages)}")


def init_payload(request_id: int = 1) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "sixthsense-transport-verify", "version": "0.1.0"},
        },
    }


def tools_payload(request_id: int = 2) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/list", "params": {}}


def extract_result(response: dict[str, Any], what: str) -> dict[str, Any]:
    if "error" in response:
        raise AssertionError(f"{what} failed: {error_text(response['error'])}")
    result = response.get("result")
    if not isinstance(result, dict):
        raise AssertionError(f"{what} returned no result object: {error_text(response)}")
    return result


def extract_tool_names(result: dict[str, Any]) -> list[str]:
    tools = result.get("tools")
    if not isinstance(tools, list):
        raise AssertionError(f"tools/list missing tools array: {error_text(result)}")
    names = [str(tool.get("name")) for tool in tools if isinstance(tool, dict) and tool.get("name")]
    if len(names) != len(tools):
        raise AssertionError(f"some tools are unnamed: {error_text(tools)}")
    return names


class StdioRpc:
    """Minimal newline-delimited JSON-RPC client for ``sixthsense-mcp`` stdio."""

    def __init__(self, cmd: list[str], env: dict[str, str], stderr_lines: deque[str]) -> None:
        extra: dict[str, Any] = {}
        if sys.platform == "win32":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            extra["startupinfo"] = si
            extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            cmd, cwd=str(ROOT), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1,
            **extra,
        )
        self._lines: "queue.Queue[str | None]" = queue.Queue()
        threading.Thread(target=self._read_stdout, name="mcp-stdio-out", daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(stderr_lines,), name="mcp-stdio-err", daemon=True).start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self._lines.put(line.rstrip("\r\n"))
        finally:
            self._lines.put(None)

    def _read_stderr(self, sink: deque[str]) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            sink.append(line.rstrip("\r\n"))

    def send(self, payload: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.proc.stdin.flush()

    def request(self, payload: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
        request_id = payload["id"]
        self.send(payload)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"timed out waiting for stdio response id={request_id}")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(f"timed out waiting for stdio response id={request_id}") from exc
            if line is None:
                raise RuntimeError(f"stdio server closed stdout (rc={self.proc.poll()})")
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and message.get("id") == request_id:
                return message

    def close(self, timeout: float = 5.0) -> None:
        if self.proc.stdin is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                    capture_output=True, timeout=5, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2.0)


def verify_stdio(env: dict[str, str]) -> dict[str, Any]:
    started = time.monotonic()
    stderr_lines: deque[str] = deque(maxlen=80)
    cmd = mcp_command()
    result: dict[str, Any] = {
        "command": cmd, "ok": False, "tool_count": 0,
        "tool_names": [], "errors": [],
    }
    rpc: StdioRpc | None = None
    try:
        rpc = StdioRpc(cmd, env, stderr_lines)
        init_result = extract_result(rpc.request(init_payload(1)), "stdio initialize")
        rpc.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        names = extract_tool_names(extract_result(rpc.request(tools_payload(2)), "stdio tools/list"))
        result["protocol_version"] = init_result.get("protocolVersion")
        result["server_info"] = init_result.get("serverInfo")
        result["tool_count"] = len(names)
        result["tool_names"] = names
        result["ok"] = len(names) == EXPECTED_TOOL_COUNT
        if not result["ok"]:
            result["errors"].append(f"expected {EXPECTED_TOOL_COUNT} tools, got {len(names)}")
    except Exception as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
    finally:
        if rpc is not None:
            rpc.close()
        result["returncode"] = rpc.proc.poll() if rpc is not None else None
        result["stderr_tail"] = list(stderr_lines)[-10:]
        result["duration_s"] = round(time.monotonic() - started, 3)
    return result