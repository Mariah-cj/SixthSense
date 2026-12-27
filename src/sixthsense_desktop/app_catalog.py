"""Fast cached Windows App Catalog & Creative Toolchain Discovery."""

from __future__ import annotations

import http.client
import os
import shutil
import time
import winreg
from pathlib import Path
from typing import Any

from .policy import AccessPolicy, normalize_app_name
from .win32_input import list_top_windows

CURATED_APPS: dict[str, dict[str, Any]] = {
    "resolve": {
        "display_name": "DaVinci Resolve",
        "category": "video_editing",
        "candidates": [
            r"C:\Program Files\Blackmagic Design\DaVinci Resolve\Resolve.exe",
        ],
    },
    "jianyingpro": {
        "display_name": "剪映专业版 (JianyingPro)",
        "category": "video_editing",
        "candidates": [
            os.path.expandvars(r"%LOCALAPPDATA%\JianyingPro\Apps\JianyingPro.exe"),
            r"C:\Program Files\JianyingPro\Apps\JianyingPro.exe",
        ],
    },
    "obs64": {
        "display_name": "OBS Studio",
        "category": "video_editing",
        "candidates": [
            r"C:\Program Files\obs-studio\bin\64bit\obs64.exe",
            r"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe",
        ],
    },
    "chrome": {
        "display_name": "Google Chrome",
        "category": "browser",
        "candidates": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ],
    },
    "msedge": {
        "display_name": "Microsoft Edge",
        "category": "browser",
        "candidates": [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
    },
    "code": {
        "display_name": "Visual Studio Code",
        "category": "developer",
        "candidates": [
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
            r"C:\Program Files\Microsoft VS Code\Code.exe",
        ],
    },
    "wps": {
        "display_name": "WPS Office",
        "category": "office",
        "candidates": [
            os.path.expandvars(r"%LOCALAPPDATA%\Kingsoft\WPS Office\ksolaunch.exe"),
        ],
    },
    "notepad": {
        "display_name": "Windows Notepad",
        "category": "utility",
        "candidates": [r"C:\Windows\System32\notepad.exe"],
    },
    "explorer": {
        "display_name": "Windows File Explorer",
        "category": "system",
        "candidates": [r"C:\Windows\explorer.exe"],
    },
    "calculatorapp": {
        "display_name": "Windows Calculator",
        "category": "utility",
        "candidates": [r"C:\Windows\System32\calc.exe"],
    },
}

_CATALOG_CACHE: tuple[float, dict[str, str]] | None = None
_CREATIVE_CACHE: tuple[float, bool, dict[str, Any]] | None = None
_CACHE_TTL_SEC = 60.0
_BRIDGE_TTL_SEC = 10.0


def _scan_registry_app_paths() -> dict[str, str]:
    found: dict[str, str] = {}
    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as root:
                count = winreg.QueryInfoKey(root)[0]
                for idx in range(count):
                    try:
                        exe_name = winreg.EnumKey(root, idx)
                        with winreg.OpenKey(root, exe_name, 0, winreg.KEY_READ) as k:
                            val, _ = winreg.QueryValueEx(k, "")
                            if isinstance(val, str):
                                clean = val.strip().strip('"')
                                if clean and os.path.isfile(clean):
                                    found.setdefault(normalize_app_name(exe_name), clean)
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def get_installed_exe_map(*, force_refresh: bool = False) -> dict[str, str]:
    global _CATALOG_CACHE
    now = time.monotonic()
    if not force_refresh and _CATALOG_CACHE is not None and (now - _CATALOG_CACHE[0]) < _CACHE_TTL_SEC:
        return _CATALOG_CACHE[1]

    exe_map = _scan_registry_app_paths()
    for app_id, meta in CURATED_APPS.items():
        for cand in meta["candidates"]:
            if cand and os.path.isfile(cand):
                exe_map[app_id] = cand
                break
        if app_id not in exe_map:
            which_hit = shutil.which(app_id)
            if which_hit:
                exe_map[app_id] = which_hit

    _CATALOG_CACHE = (now, exe_map)
    return exe_map


def find_app_executable(app: str) -> str | None:
    if not app:
        return None
    if os.path.isfile(app):
        return app
    norm = normalize_app_name(app)
    exe_map = get_installed_exe_map()
    if norm in exe_map:
        return exe_map[norm]
    return shutil.which(app) or shutil.which(norm)


def probe_resolve_bridge(host: str = "127.0.0.1", port: int = 9876, timeout: float = 0.15) -> dict[str, Any]:
    t0 = time.perf_counter()
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET", "/status")
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {"reachable": resp.status == 200, "status_code": resp.status, "latency_ms": ms, "raw": raw[:300]}
    except OSError:
        return {"reachable": False, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
    finally:
        conn.close()


def probe_creative_stack(*, resolve_is_running: bool = True, force_refresh: bool = False) -> dict[str, Any]:
    global _CREATIVE_CACHE
    now = time.monotonic()
    if (
        not force_refresh
        and _CREATIVE_CACHE is not None
        and _CREATIVE_CACHE[1] == resolve_is_running
        and (now - _CREATIVE_CACHE[0]) < _BRIDGE_TTL_SEC
    ):
        return _CREATIVE_CACHE[2]

    ffmpeg_dir = os.environ.get("SIXTHSENSE_FFMPEG_DIR", "").strip()
    ffmpeg = shutil.which("ffmpeg") or (
        str(Path(ffmpeg_dir) / "ffmpeg.exe") if ffmpeg_dir and (Path(ffmpeg_dir) / "ffmpeg.exe").is_file() else None
    )
    ffprobe = shutil.which("ffprobe") or (
        str(Path(ffmpeg_dir) / "ffprobe.exe") if ffmpeg_dir and (Path(ffmpeg_dir) / "ffprobe.exe").is_file() else None
    )
    dvc_script_env = os.environ.get("SIXTHSENSE_DVC_PROGRESS_SCRIPT", "").strip()
    dvc_studio = Path(dvc_script_env).expanduser() if dvc_script_env else None
    resolve_exe = find_app_executable("resolve")
    bridge = (
        probe_resolve_bridge()
        if resolve_is_running
        else {"reachable": False, "latency_ms": 0.0, "reason": "Resolve.exe not running"}
    )
    stack = {
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "dvc_progress_studio": str(dvc_studio) if (dvc_studio is not None and dvc_studio.is_file()) else None,
        "davinci_resolve_exe": resolve_exe,
        "davinci_cursor_bridge": bridge,
    }
    _CREATIVE_CACHE = (now, resolve_is_running, stack)
    return stack


def build_app_catalog(
    policy: AccessPolicy,
    *,
    query: str = "",
    running_only: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    exe_map = get_installed_exe_map(force_refresh=force_refresh)
    open_wins = list_top_windows(include_minimized=True)

    wins_by_app: dict[str, list[dict[str, Any]]] = {}
    for w in open_wins:
        app_id = normalize_app_name(w.get("process", ""))
        if app_id:
            wins_by_app.setdefault(app_id, []).append(
                {"hwnd": w["hwnd"], "title": w["title"], "minimized": w.get("minimized", False)}
            )

    all_ids = sorted(set(exe_map.keys()) | set(wins_by_app.keys()))
    needle = query.strip().lower()
    apps: list[dict[str, Any]] = []

    for app_id in all_ids:
        if policy.is_denied(app_id):
            continue
        wins = wins_by_app.get(app_id, [])
        if running_only and not wins:
            continue
        curated = CURATED_APPS.get(app_id, {})
        display = curated.get("display_name") or app_id
        category = curated.get("category") or "desktop"
        exe_path = exe_map.get(app_id)
        if needle and needle not in app_id and needle not in display.lower() and needle not in category:
            if not any(needle in (w["title"] or "").lower() for w in wins):
                continue
        allowed, _ = policy.is_allowed(app_id)
        apps.append(
            {
                "id": app_id,
                "display_name": display,
                "category": category,
                "exe_path": exe_path,
                "is_running": bool(wins),
                "authorized": allowed,
                "windows": wins,
            }
        )

    apps.sort(key=lambda a: (not a["is_running"], not a["authorized"], a["category"] != "video_editing", a["id"]))
    resolve_running = bool(wins_by_app.get("resolve"))
    return {
        "ok": True,
        "count": len(apps),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "creative_stack": probe_creative_stack(resolve_is_running=resolve_running, force_refresh=force_refresh),
        "apps": apps[:120],
    }
