#!/usr/bin/env python3
"""Thin Doubao CLI bridge for SixthSense v2 (singleton loopback Streamable HTTP MCP).

No desktop logic is duplicated here: the first call spawns ``sixthsense-mcp.exe --http 127.0.0.1:<port>``
hidden (CREATE_NO_WINDOW) with a per-user random Bearer token stored in ``~/.sixthsense/doubao_bridge.json``.
Every subsequent CLI call talks over loopback MCP Streamable HTTP (``trust_env=False``) to the same
resident ``DesktopRuntime`` so ``@eN`` refs, focus snapshot, soft-glow Esc overlay, and Ollama keep-alive
persist across separate Doubao shell calls.

Usage (PowerShell):
  $py  = ".\\.venv\\Scripts\\python.exe"
  $cli = ".\\connectors\\doubao\\sixthsense_cli.py"

  & $py $cli list
  & $py $cli schema sixthsense_inspect
  & $py $cli windows --json '{"action":"list"}'
  & $py $cli call sixthsense_app_catalog --json '{"running_only":true}'
  & $py $cli call sixthsense_act --args-file .\\args.json
  & $py $cli daemon status | start | stop | restart
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
MCP_EXE = ROOT / ".venv" / "Scripts" / "sixthsense-mcp.exe"
BRIDGE_FILE = Path.home() / ".sixthsense" / "daemon.json"
LEGACY_BRIDGE_FILE = Path.home() / ".sixthsense" / "doubao_bridge.json"
LOG_FILE = ROOT / ".tmp" / "doubao_daemon.log"
SHOTS_DIR = ROOT / ".tmp" / "doubao_shots"
DEFAULT_PORT = 8766
PROTOCOL_VERSION = "2025-03-26"
CLIENT_HOST = "Doubao"
CLIENT_ID = "doubao-cli"


def _reconfigure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _load_bridge() -> dict[str, Any] | None:
    for candidate in (BRIDGE_FILE, LEGACY_BRIDGE_FILE):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return None


def _save_bridge(data: dict[str, Any]) -> None:
    BRIDGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    BRIDGE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _pick_port(preferred: int = DEFAULT_PORT) -> int:
    if not _port_open("127.0.0.1", preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _parse_mcp_messages(resp: httpx.Response) -> list[dict[str, Any]]:
    ctype = (resp.headers.get("content-type") or "").lower()
    raw = resp.text
    if "text/event-stream" in ctype:
        msgs: list[dict[str, Any]] = []
        data_lines: list[str] = []
        for line in raw.splitlines() + [""]:
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                payload = "\n".join(data_lines).strip()
                data_lines.clear()
                if payload and payload != "[DONE]":
                    try:
                        obj = json.loads(payload)
                        if isinstance(obj, dict):
                            msgs.append(obj)
                    except json.JSONDecodeError:
                        pass
        return msgs
    obj = json.loads(raw)
    if isinstance(obj, list):
        return [m for m in obj if isinstance(m, dict)]
    return [obj] if isinstance(obj, dict) else []


def _rpc_post(url: str, token: str, payload: dict[str, Any], timeout: float = 120.0) -> dict[str, Any]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {token}",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "X-SixthSense-Host": CLIENT_HOST,
        "X-SixthSense-Client-Id": CLIENT_ID,
        "X-SixthSense-Client-Pid": str(os.getpid()),
    }
    with httpx.Client(timeout=httpx.Timeout(timeout), trust_env=False, follow_redirects=False) as client:
        resp = client.post(url, headers=headers, json=payload)
    if resp.status_code != 200:
        raise RuntimeError(f"MCP HTTP {resp.status_code}: {resp.text[:300]}")
    msgs = _parse_mcp_messages(resp)
    req_id = payload.get("id")
    for msg in msgs:
        if msg.get("id") == req_id:
            if "error" in msg:
                raise RuntimeError(f"MCP error: {json.dumps(msg['error'], ensure_ascii=False)}")
            return msg.get("result", {})
    raise RuntimeError(f"No matching MCP response for id={req_id}: {resp.text[:300]}")


def _probe_bridge(info: dict[str, Any]) -> bool:
    url = str(info.get("url") or "")
    token = str(info.get("token") or "")
    if not url or not token:
        return False
    try:
        res = _rpc_post(
            url,
            token,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "doubao-sixthsense-cli", "version": "1.0.0"},
                },
            },
            timeout=5.0,
        )
        return isinstance(res, dict) and "serverInfo" in res
    except Exception:
        return False


def ensure_daemon(timeout_sec: float = 20.0) -> dict[str, Any]:
    src_dir = str(ROOT / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    try:
        from sixthsense_mcp.daemon import ensure_shared_daemon

        return ensure_shared_daemon(host=CLIENT_HOST, client_id=CLIENT_ID, timeout_s=timeout_sec)
    except Exception:
        pass

    info = _load_bridge()
    if info and _probe_bridge(info):
        return info

    if not MCP_EXE.is_file():
        raise FileNotFoundError(f"Missing sixthsense-mcp executable: {MCP_EXE}")

    port = _pick_port(DEFAULT_PORT)
    token = secrets.token_hex(32)
    url = f"http://127.0.0.1:{port}/mcp"

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env.setdefault("SIXTHSENSE_LESSONS_DB", str(Path.home() / ".sixthsense" / "lessons.db"))
    env.setdefault("SIXTHSENSE_VISUAL_MODEL", "qwen3-vl:4b-instruct")
    env["SIXTHSENSE_MCP_TOKEN"] = token

    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log_fh = open(LOG_FILE, "a", encoding="utf-8")

    extra: dict[str, Any] = {}
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        extra["startupinfo"] = si
        extra["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )

    proc = subprocess.Popen(
        [str(MCP_EXE), "--daemon", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log_fh,
        stderr=log_fh,
        close_fds=True,
        **extra,
    )
    info = {
        "pid": proc.pid,
        "port": port,
        "base_url": f"http://127.0.0.1:{port}",
        "url": url,
        "token": token,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "started_by": CLIENT_HOST,
    }
    _save_bridge(info)

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"sixthsense-mcp daemon exited early (rc={proc.returncode}); check {LOG_FILE}")
        if _port_open("127.0.0.1", port, timeout=0.3) and _probe_bridge(info):
            return info
        time.sleep(0.2)
    raise TimeoutError(f"Timed out waiting for sixthsense-mcp HTTP daemon on {url}")


def stop_daemon() -> dict[str, Any]:
    info = _load_bridge()
    if not info:
        return {"ok": True, "stopped": False, "reason": "no bridge state"}
    pid = int(info.get("pid") or 0)
    if pid and _pid_alive(pid):
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
        else:
            os.kill(pid, 15)
        time.sleep(0.4)
    BRIDGE_FILE.unlink(missing_ok=True)
    return {"ok": True, "stopped": True, "pid": pid}


def _normalize_tool_name(name: str) -> str:
    n = name.strip()
    if n.startswith("sixthsense_"):
        return n
    return f"sixthsense_{n}"


def _list_tools(info: dict[str, Any]) -> list[dict[str, Any]]:
    res = _rpc_post(info["url"], info["token"], {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tools = res.get("tools", [])
    return tools if isinstance(tools, list) else []


def _save_image_bytes(data_b64: str, mime: str) -> str:
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    ext = ".jpg" if "jpeg" in mime.lower() or "jpg" in mime.lower() else ".png"
    out = SHOTS_DIR / f"ss_{int(time.time() * 1000)}_{secrets.token_hex(2)}{ext}"
    out.write_bytes(base64.b64decode(data_b64))
    return str(out)


def _format_and_print_result(result: dict[str, Any]) -> None:
    content = result.get("content", [])
    saved_paths: list[str] = []
    texts: list[str] = []
    for item in content if isinstance(content, list) else []:
        itype = item.get("type")
        if itype == "text":
            texts.append(str(item.get("text") or ""))
        elif itype == "image" and item.get("data"):
            saved_paths.append(_save_image_bytes(str(item["data"]), str(item.get("mimeType") or "image/jpeg")))

    if texts:
        print("\n".join(texts))
    elif result.get("structuredContent"):
        print(json.dumps(result["structuredContent"], ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))

    if saved_paths:
        print("\n[Screenshots saved]")
        for p in saved_paths:
            print(p)

    if result.get("isError"):
        raise SystemExit(1)


def _parse_kv(pair: str) -> tuple[str, Any]:
    if "=" not in pair:
        raise ValueError(f"Expected key=value, got: {pair!r}")
    key, raw = pair.split("=", 1)
    key = key.strip()
    val_s = raw.strip()
    try:
        return key, json.loads(val_s)
    except Exception:
        return key, val_s


def _load_json_args(json_str: str | None, args_file: str | None, kv_pairs: list[str] | None = None) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    if args_file:
        text = Path(args_file).read_text(encoding="utf-8-sig")
        loaded = json.loads(text)
        if not isinstance(loaded, dict):
            raise ValueError("Tool arguments must be a JSON object")
        obj.update(loaded)
    elif json_str:
        if json_str.startswith("@") and Path(json_str[1:]).is_file():
            loaded = json.loads(Path(json_str[1:]).read_text(encoding="utf-8-sig"))
        else:
            loaded = json.loads(json_str)
        if not isinstance(loaded, dict):
            raise ValueError("Tool arguments must be a JSON object")
        obj.update(loaded)
    for pair in kv_pairs or []:
        k, v = _parse_kv(pair)
        obj[k] = v
    return obj


def main(argv: list[str] | None = None) -> int:
    _reconfigure_stdio()
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        args_list = ["list"]

    cmd = args_list[0].strip()

    if cmd == "daemon":
        sub = args_list[1] if len(args_list) > 1 else "status"
        if sub == "status":
            info = _load_bridge()
            if not info:
                print(json.dumps({"running": False}, ensure_ascii=False, indent=2))
                return 0
            alive = _pid_alive(int(info.get("pid") or 0)) and _probe_bridge(info)
            print(
                json.dumps(
                    {
                        "running": alive,
                        "pid": info.get("pid"),
                        "port": info.get("port"),
                        "url": info.get("url"),
                        "started_at": info.get("started_at"),
                        "token_configured": bool(info.get("token")),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if sub == "start":
            info = ensure_daemon()
            print(json.dumps({"running": True, "pid": info["pid"], "url": info["url"]}, ensure_ascii=False, indent=2))
            return 0
        if sub == "stop":
            print(json.dumps(stop_daemon(), ensure_ascii=False, indent=2))
            return 0
        if sub == "restart":
            stop_daemon()
            info = ensure_daemon()
            print(json.dumps({"running": True, "restarted": True, "pid": info["pid"], "url": info["url"]}, ensure_ascii=False, indent=2))
            return 0
        raise ValueError(f"Unknown daemon subcommand: {sub!r}")

    if cmd == "list":
        info = ensure_daemon()
        tools = _list_tools(info)
        out = [{"name": t.get("name"), "description": (t.get("description") or "").splitlines()[0]} for t in tools]
        print(json.dumps({"count": len(out), "url": info["url"], "tools": out}, ensure_ascii=False, indent=2))
        return 0

    if cmd == "schema":
        if len(args_list) < 2:
            raise ValueError("Usage: sixthsense_cli.py schema <tool_name>")
        info = ensure_daemon()
        target = _normalize_tool_name(args_list[1])
        for t in _list_tools(info):
            if t.get("name") == target:
                print(json.dumps(t, ensure_ascii=False, indent=2))
                return 0
        raise KeyError(f"Tool not found: {target}")

    parser = argparse.ArgumentParser(prog="sixthsense_cli.py")
    parser.add_argument("--json", dest="json_str", default=None)
    parser.add_argument("--args-file", dest="args_file", default=None)
    parser.add_argument("--set", dest="kv_pairs", action="append", default=None)

    if cmd == "call":
        if len(args_list) < 2:
            raise ValueError("Usage: sixthsense_cli.py call <tool_name> [--json '...' | --args-file path | --set k=v]")
        tool_name = _normalize_tool_name(args_list[1])
        ns = parser.parse_args(args_list[2:])
    else:
        tool_name = _normalize_tool_name(cmd)
        ns = parser.parse_args(args_list[1:])

    tool_args = _load_json_args(ns.json_str, ns.args_file, ns.kv_pairs)
    info = ensure_daemon()
    res = _rpc_post(
        info["url"],
        info["token"],
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": tool_args},
        },
        timeout=180.0,
    )
    _format_and_print_result(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
