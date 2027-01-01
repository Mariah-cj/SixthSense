"""Single shared SixthSense Core Daemon & thin stdio MCP proxy (v2.3).

All local Agents (Antigravity, VS Code, Doubao, Codex, Trae CN, DSH, MCP Inspector)
transparently connect to ONE resident Core Daemon on 127.0.0.1 with one system tray,
one 3-layer glow overlay, one global Esc abort hook, one shared ControlLeaseManager,
and one unified cross-host ACTION_LOG.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx

from .schemas import SIXTHSENSE_VERSION

DAEMON_STATE_FILE = Path.home() / ".sixthsense" / "daemon.json"
LEGACY_DOUBAO_BRIDGE = Path.home() / ".sixthsense" / "doubao_bridge.json"
DEFAULT_DAEMON_PORT = 8766
DEFAULT_HEARTBEAT_INTERVAL_S = 60.0
DEFAULT_IDLE_EXIT_S = 60.0
PROTOCOL_VERSION = "2025-03-26"
STARTUP_MUTEX_NAME = "Local\\SixthSenseCoreDaemonV23Startup"

_KNOWN_HOSTS: tuple[tuple[str, str], ...] = (
    ("antigravity", "Antigravity"),
    ("code - insiders", "VS Code Insiders"),
    ("code.exe", "VS Code"),
    ("doubao", "Doubao"),
    ("trae", "Trae CN"),
    ("codex", "Codex"),
    ("dsh", "DSH"),
    ("deepseek", "DSH"),
    ("cursor", "Cursor"),
    ("claude", "Claude"),
    ("windsurf", "Windsurf"),
)


def detect_caller_host(explicit: str = "") -> str:
    """Detect which Agent host spawned this MCP proxy by walking parent processes."""
    if explicit.strip():
        return explicit.strip()[:40]
    env_host = (os.environ.get("SIXTHSENSE_CLIENT_HOST") or "").strip()
    if env_host:
        return env_host[:40]
    try:
        import psutil

        proc = psutil.Process(os.getpid())
        for parent in proc.parents():
            name = (parent.name() or "").lower()
            cmdline = ""
            try:
                cmdline = " ".join(parent.cmdline()).lower()
            except Exception:
                pass
            if "inspector" in cmdline and "modelcontextprotocol" in cmdline:
                return "MCP Inspector"
            for needle, label in _KNOWN_HOSTS:
                if needle in name or (needle in ("antigravity", "doubao", "codex", "trae") and needle in cmdline):
                    return label
    except Exception:
        pass
    return "MCP Client"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = ctypes.c_ulong(0)
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _port_open(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _pick_free_port(preferred: int = DEFAULT_DAEMON_PORT) -> int:
    if not _port_open(preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def load_daemon_state(state_file: Path = DAEMON_STATE_FILE) -> dict[str, Any] | None:
    if not state_file.is_file():
        return None
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_daemon_state(data: dict[str, Any], state_file: Path = DAEMON_STATE_FILE) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(state_file)
    # Keep legacy Doubao bridge file in sync if pointing to default home state
    if state_file == DAEMON_STATE_FILE:
        try:
            LEGACY_DOUBAO_BRIDGE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass


def cleanup_daemon_state(state_file: Path = DAEMON_STATE_FILE, *, owner_pid: int | None = None) -> bool:
    """Remove daemon state file(s) only when still owned by ``owner_pid``."""
    removed = False
    targets = [state_file]
    if state_file == DAEMON_STATE_FILE:
        targets.append(LEGACY_DOUBAO_BRIDGE)
    for path in targets:
        if not path.is_file():
            continue
        if owner_pid is not None:
            data = load_daemon_state(path)
            if not data or int(data.get("pid") or 0) != int(owner_pid):
                continue
        try:
            path.unlink(missing_ok=True)
            removed = True
        except Exception:
            pass
    return removed


def probe_daemon_health(
    info: dict[str, Any],
    *,
    host: str = "",
    client_id: str = "",
    timeout: float = 1.5,
) -> dict[str, Any] | None:
    base_url = str(info.get("base_url") or "")
    if not base_url and info.get("url"):
        base_url = str(info["url"]).removesuffix("/mcp")
    token = str(info.get("token") or "")
    if not base_url or not token:
        return None
    headers = {"Authorization": f"Bearer {token}"}
    if host:
        headers["X-SixthSense-Host"] = urllib.parse.quote(host, safe="")
    if client_id:
        headers["X-SixthSense-Client-Id"] = client_id
    headers["X-SixthSense-Client-Pid"] = str(os.getpid())
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout), trust_env=False, follow_redirects=False) as c:
            r = c.get(f"{base_url}/health", headers=headers)
        if r.status_code == 200:
            body = r.json()
            if isinstance(body, dict) and body.get("ok"):
                return body
    except Exception:
        pass
    return None


def _acquire_startup_mutex(timeout_ms: int = 12000) -> int:
    if sys.platform != "win32":
        return 0
    import ctypes

    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k32.WaitForSingleObject.restype = ctypes.c_uint32
    handle = k32.CreateMutexW(None, False, STARTUP_MUTEX_NAME)
    if handle:
        k32.WaitForSingleObject(handle, int(timeout_ms))
    return int(handle or 0)


def _release_startup_mutex(handle: int) -> None:
    if sys.platform != "win32" or not handle:
        return
    import ctypes

    k32 = ctypes.windll.kernel32
    k32.ReleaseMutex.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    try:
        k32.ReleaseMutex(ctypes.c_void_p(handle))
    except Exception:
        pass
    try:
        k32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass


def _resolve_daemon_cmd(port: int) -> list[str]:
    if sys.platform == "win32":
        pyw = Path(sys.executable).parent / "pythonw.exe"
        if pyw.is_file():
            return [str(pyw), "-m", "sixthsense_mcp.cli", "--daemon", "--port", str(port)]
    exe_name = Path(sys.argv[0]).name.lower() if sys.argv else ""
    if exe_name.startswith("sixthsense-mcp") and Path(sys.argv[0]).is_file():
        return [str(Path(sys.argv[0]).resolve()), "--daemon", "--port", str(port)]
    candidate = Path(sys.executable).parent / "sixthsense-mcp.exe"
    if candidate.is_file():
        return [str(candidate), "--daemon", "--port", str(port)]
    return [sys.executable, "-m", "sixthsense_mcp.cli", "--daemon", "--port", str(port)]


def ensure_shared_daemon(
    *,
    host: str = "",
    client_id: str = "",
    state_file: Path = DAEMON_STATE_FILE,
    preferred_port: int = DEFAULT_DAEMON_PORT,
    timeout_s: float = 18.0,
) -> dict[str, Any]:
    """Return connection info for the single resident Core Daemon, auto-spawning it if absent."""
    caller_host = detect_caller_host(host)
    existing = load_daemon_state(state_file)
    if existing:
        health = probe_daemon_health(existing, host=caller_host, client_id=client_id)
        if health and health.get("version") == SIXTHSENSE_VERSION:
            return existing

    mutex = _acquire_startup_mutex()
    try:
        # Double-check after acquiring startup mutex in case another host just spawned it
        existing = load_daemon_state(state_file)
        if existing:
            health = probe_daemon_health(existing, host=caller_host, client_id=client_id)
            if health and health.get("version") == SIXTHSENSE_VERSION:
                return existing
            # If an older version daemon is running on state_file, terminate it cleanly before upgrading
            old_pid = int(existing.get("pid") or 0)
            if old_pid and old_pid != os.getpid() and _pid_alive(old_pid):
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(old_pid), "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                    )
                    time.sleep(0.35)
                except Exception:
                    pass

        port = _pick_free_port(preferred_port)
        token = secrets.token_hex(32)
        base_url = f"http://127.0.0.1:{port}"
        url = f"{base_url}/mcp"

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["SIXTHSENSE_MCP_TOKEN"] = token
        env["SIXTHSENSE_DAEMON_STATE_FILE"] = str(state_file)
        env.setdefault("SIXTHSENSE_LESSONS_DB", str(Path.home() / ".sixthsense" / "lessons.db"))
        env.setdefault("SIXTHSENSE_VISUAL_MODEL", "qwen3-vl:4b-instruct")

        log_dir = Path.home() / ".sixthsense" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_fp = open(log_dir / "core_daemon.log", "a", encoding="utf-8")

        extra: dict[str, Any] = {}
        if sys.platform == "win32":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            extra["startupinfo"] = si
            extra["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            _resolve_daemon_cmd(port),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fp,
            stderr=log_fp,
            close_fds=True,
            **extra,
        )
        log_fp.close()

        info = {
            "pid": proc.pid,
            "port": port,
            "base_url": base_url,
            "url": url,
            "token": token,
            "version": SIXTHSENSE_VERSION,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "started_by": caller_host,
        }
        save_daemon_state(info, state_file=state_file)

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if proc.poll() is not None and not _port_open(port):
                raise RuntimeError(f"SixthSense Core Daemon exited prematurely (code={proc.returncode})")
            health = probe_daemon_health(info, host=caller_host, client_id=client_id, timeout=1.0)
            if health is not None:
                real_pid = int(health.get("daemon_pid") or proc.pid)
                if real_pid != info["pid"]:
                    info["pid"] = real_pid
                    save_daemon_state(info, state_file=state_file)
                return info
            time.sleep(0.2)
        raise RuntimeError(f"SixthSense Core Daemon did not become healthy within {timeout_s:.1f}s")
    finally:
        _release_startup_mutex(mutex)


def _extract_jsonrpc_messages(resp: httpx.Response) -> list[dict[str, Any]]:
    ctype = (resp.headers.get("content-type") or "").lower()
    raw = resp.text
    if not raw.strip():
        return []
    if "text/event-stream" in ctype:
        msgs: list[dict[str, Any]] = []
        buf: list[str] = []
        for line in raw.splitlines() + [""]:
            if line.startswith("data:"):
                buf.append(line[5:].lstrip())
            elif not line.strip() and buf:
                chunk = "\n".join(buf).strip()
                buf.clear()
                if chunk and chunk != "[DONE]":
                    try:
                        obj = json.loads(chunk)
                        if isinstance(obj, dict):
                            msgs.append(obj)
                    except json.JSONDecodeError:
                        pass
        return msgs
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(obj, list):
        return [m for m in obj if isinstance(m, dict)]
    return [obj] if isinstance(obj, dict) else []


async def _proxy_heartbeat_loop(
    client: httpx.AsyncClient,
    get_info,
    get_host,
    client_id: str,
    interval_s: float = DEFAULT_HEARTBEAT_INTERVAL_S,
) -> None:
    """Keep this idle proxy registered in the shared daemon's connected_hosts list."""
    while True:
        await asyncio.sleep(max(0.01, float(interval_s)))
        info = get_info()
        host_name = get_host()
        try:
            await client.get(
                f"{info['base_url']}/health",
                headers={
                    "Authorization": f"Bearer {info['token']}",
                    "X-SixthSense-Host": urllib.parse.quote(host_name, safe=""),
                    "X-SixthSense-Client-Id": client_id,
                    "X-SixthSense-Client-Pid": str(os.getpid()),
                },
                timeout=3.0,
            )
        except Exception:
            pass


async def _run_stdio_proxy_async(explicit_host: str = "") -> None:
    host_name = detect_caller_host(explicit_host)
    client_id = f"{host_name.lower().replace(' ', '_')}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    info = await asyncio.to_thread(ensure_shared_daemon, host=host_name, client_id=client_id)
    write_lock = asyncio.Lock()
    state_lock = asyncio.Lock()
    pending: set[asyncio.Task[None]] = set()
    proto_ver = PROTOCOL_VERSION

    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    async def _send_stdout(obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        async with write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    async def _forward(client: httpx.AsyncClient, msg: dict[str, Any]) -> None:
        nonlocal info, host_name, proto_ver
        if msg.get("method") == "initialize":
            params = msg.get("params") or {}
            if isinstance(params, dict):
                if params.get("protocolVersion"):
                    proto_ver = str(params["protocolVersion"])
                cinfo = params.get("clientInfo") or {}
                cname = str(cinfo.get("name") or "").strip() if isinstance(cinfo, dict) else ""
                if cname and host_name == "MCP Client":
                    host_name = cname[:40]

        has_id = "id" in msg and msg["id"] is not None
        for attempt in range(2):
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {info['token']}",
                "MCP-Protocol-Version": proto_ver,
                "X-SixthSense-Host": urllib.parse.quote(host_name, safe=""),
                "X-SixthSense-Client-Id": client_id,
                "X-SixthSense-Client-Pid": str(os.getpid()),
            }
            try:
                resp = await client.post(info["url"], headers=headers, json=msg)
                if resp.status_code == 401 and attempt == 0:
                    async with state_lock:
                        info = await asyncio.to_thread(ensure_shared_daemon, host=host_name, client_id=client_id)
                    continue
                if not has_id:
                    return
                if resp.status_code not in (200, 202):
                    await _send_stdout(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {"code": -32000, "message": f"SixthSense Core Daemon HTTP {resp.status_code}: {resp.text[:240]}"},
                        }
                    )
                    return
                msgs = _extract_jsonrpc_messages(resp)
                for m in msgs:
                    if m.get("id") == msg["id"]:
                        await _send_stdout(m)
                        return
                if msgs:
                    await _send_stdout(msgs[-1])
                return
            except httpx.TransportError as exc:
                if attempt == 0:
                    async with state_lock:
                        info = await asyncio.to_thread(ensure_shared_daemon, host=host_name, client_id=client_id)
                    continue
                if has_id:
                    await _send_stdout(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {"code": -32001, "message": f"SixthSense Core Daemon unreachable: {exc}"},
                        }
                    )
                return

    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0), trust_env=False, follow_redirects=False) as client:
        hb_task = asyncio.create_task(
            _proxy_heartbeat_loop(
                client,
                lambda: info,
                lambda: host_name,
                client_id,
                interval_s=DEFAULT_HEARTBEAT_INTERVAL_S,
            )
        )
        try:
            while True:
                raw_line = await asyncio.to_thread(sys.stdin.readline)
                if not raw_line:
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                task = asyncio.create_task(_forward(client, msg))
                pending.add(task)
                task.add_done_callback(pending.discard)
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            hb_task.cancel()
            try:
                await hb_task
            except (asyncio.CancelledError, Exception):
                pass
            try:
                await client.post(
                    f"{info['base_url']}/disconnect",
                    headers={
                        "Authorization": f"Bearer {info['token']}",
                        "X-SixthSense-Host": urllib.parse.quote(host_name, safe=""),
                        "X-SixthSense-Client-Id": client_id,
                    },
                    timeout=1.5,
                )
            except Exception:
                pass


def run_stdio_proxy(explicit_host: str = "") -> None:
    """Run the lightweight MCP stdio proxy connected to the single shared Core Daemon."""
    asyncio.run(_run_stdio_proxy_async(explicit_host=explicit_host))
