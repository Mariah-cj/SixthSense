"""Unified single-core FastMCP server for SixthSense v2.3 (Desktop + AV + Learn + Cross-Host Lease)."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
import urllib.parse
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent, ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse, Response

from sixthsense_desktop.action_log import ACTION_LOG
from sixthsense_desktop.action_runner import DesktopRuntime
from sixthsense_desktop.app_catalog import build_app_catalog
from sixthsense_desktop.lease import (
    LEASE_MANAGER,
    CallerIdentity,
    reset_current_caller,
    set_current_caller,
)
from sixthsense_desktop.policy import AccessPolicy, normalize_app_name
from sixthsense_desktop.safety import contains_secret_literal, is_sensitive_file_path
from sixthsense_desktop.visual_grounder import locate_visual_target
from sixthsense_desktop.win32_input import (
    list_displays,
    read_clipboard_summary,
    write_clipboard_files,
    write_clipboard_image,
    write_clipboard_text,
)
from sixthsense_learn.mcp_tools import LEARN_TOOL_NAMES, register_learn_tools
from sixthsense_media.mcp_tools import register_media_tools
from sixthsense_security.mcp_tools import SECURITY_TOOL_NAMES, register_security_tools

from .schemas import SIXTHSENSE_VERSION, ActionStep

TOOL_NAMES: tuple[str, ...] = (
    "sixthsense_app_catalog",
    "sixthsense_request_access",
    "sixthsense_windows",
    "sixthsense_open_app",
    "sixthsense_inspect",
    "sixthsense_locate_visual",
    "sixthsense_act",
    "sixthsense_control",
    "sixthsense_analyze_audio",
    "sixthsense_analyze_visual",
    "sixthsense_analyze_media",
    "sixthsense_transcribe_media",
    "sixthsense_plan_edit",
    "sixthsense_render_plan",
    "sixthsense_video_studio",
    *LEARN_TOOL_NAMES,
    *SECURITY_TOOL_NAMES,
)
EXPECTED_TOOL_COUNT = len(TOOL_NAMES)


def _http_auth_token() -> str:
    return os.environ.get("SIXTHSENSE_MCP_TOKEN") or os.environ.get("FREEFALL_MCP_TOKEN") or ""


class LocalHTTP(FastMCP):
    """Streamable HTTP transport protected by Bearer token + cross-host caller identity middleware."""

    def streamable_http_app(self):
        token = _http_auth_token()
        if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("Set SIXTHSENSE_MCP_TOKEN (32+ printable ASCII chars, no spaces)")
        expected = ("Bearer " + token).encode()
        app = super().streamable_http_app()

        def authenticate(next_app):
            async def handle(scope, receive, send):
                if scope["type"] != "http":
                    return await next_app(scope, receive, send)

                headers_list = scope.get("headers") or []
                auth_vals = [v for k, v in headers_list if k.lower() == b"authorization"]
                if len(auth_vals) != 1 or not hmac.compare_digest(auth_vals[0], expected):
                    return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(
                        scope, receive, send
                    )

                hdr_map = {k.lower(): v.decode("latin-1", errors="ignore") for k, v in headers_list}
                raw_host = urllib.parse.unquote(hdr_map.get(b"x-sixthsense-host", "")).strip() or "HTTP Client"
                client_id = hdr_map.get(b"x-sixthsense-client-id", "").strip() or f"http-{raw_host.lower()}"
                try:
                    client_pid = int(hdr_map.get(b"x-sixthsense-client-pid", "0") or 0)
                except ValueError:
                    client_pid = 0
                caller = CallerIdentity(client_id=client_id, host=raw_host, pid=client_pid)
                LEASE_MANAGER.heartbeat(caller)

                path = scope.get("path", "")
                method = (scope.get("method") or "GET").upper()
                if path == "/health" and method == "GET":
                    from sixthsense_desktop.overlay import OVERLAY
                    tok = set_current_caller(caller)
                    try:
                        body = {"ok": True, "version": SIXTHSENSE_VERSION, **OVERLAY.session_info()}
                    finally:
                        reset_current_caller(tok)
                    return await JSONResponse(body)(scope, receive, send)

                if path == "/disconnect" and method == "POST":
                    released = LEASE_MANAGER.disconnect(client_id)
                    rt_ref = getattr(self, "_sixthsense_runtime", None)
                    if rt_ref is not None:
                        try:
                            rt_ref.clear_client_meta(client_id)
                        except Exception:
                            pass
                    if released:
                        try:
                            from sixthsense_desktop.overlay import OVERLAY
                            OVERLAY.end_session()
                        except Exception:
                            pass
                    return await JSONResponse({"ok": True, "released": released, "client_id": client_id})(
                        scope, receive, send
                    )

                tok = set_current_caller(caller)
                try:
                    await next_app(scope, receive, send)
                finally:
                    reset_current_caller(tok)

            return handle

        app.add_middleware(authenticate)
        return app


def build_server(
    runtime: DesktopRuntime | None = None,
    host: str = "127.0.0.1",
    port: int = 8766,
    *,
    http: bool = False,
) -> FastMCP:
    """Create the single-core SixthSense v2.3 FastMCP server (17 tools across 3 pillars)."""
    rt = runtime or DesktopRuntime(AccessPolicy.load_default())
    rt.start_stop_signal_watcher()
    try:
        from sixthsense_desktop.overlay import OVERLAY
        OVERLAY.ensure_started()
    except Exception:
        pass

    server_cls = LocalHTTP if http else FastMCP
    mcp = server_cls(
        "sixthsense",
        host=host,
        port=port,
        stateless_http=http,
        instructions=(
            f"SixthSense v{SIXTHSENSE_VERSION} — Shared single-daemon Windows Desktop Eye-Hand, Media Studio & "
            "Self-Learning MCP. Multiple local Agents share one tray/overlay/lease state: check "
            "sixthsense_control(action='status') to see active_owner, connected_hosts and can_takeover. "
            "Desktop actions run silent UIA/PrintWindow/WinRT OCR first (include_words=False keeps OCR compact); "
            "for webpage links/buttons prefer target='ocr+visual:text' or target='visual:icon description'."
        ),
    )
    setattr(mcp, "_sixthsense_runtime", rt)

    ro = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    desktop_rw = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
    local_rw = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)

    @mcp.tool(annotations=ro)
    async def sixthsense_app_catalog(
        query: Annotated[str, Field(description="Optional substring filter for app name or executable.")] = "",
        running_only: Annotated[bool, Field(description="If true, list only currently running desktop apps.")] = False,
        force_refresh: Annotated[bool, Field(description="If true, bypass cached installed-app index and rescan.")] = False,
    ) -> str:
        """Read-only: list installed & running Windows apps, window handles, authorizations, FFmpeg & Resolve CursorBridge."""
        res = await asyncio.to_thread(
            build_app_catalog, rt.policy, query=query, running_only=running_only, force_refresh=force_refresh
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool(annotations=local_rw)
    async def sixthsense_request_access(
        app: Annotated[str, Field(description="Process/app name to authorize (e.g. 'msedge', 'code', 'resolve', or '*' for non-protected apps).")],
        reason: Annotated[str, Field(description="Short human-readable explanation of why control permission is needed.")] = "",
    ) -> str:
        """Grant persistent non-protected desktop control permission for `app` (or '*' for non-protected apps)."""
        ok, msg = rt.policy.grant(app, reason=reason)
        norm = "*" if app.strip().lower() in ("*", "all", "desktop") else normalize_app_name(app)
        return json.dumps({"granted": ok, "app": norm, "message": msg}, ensure_ascii=False, indent=2)

    @mcp.tool(annotations=desktop_rw)
    async def sixthsense_windows(
        action: Annotated[str, Field(description="Window command: 'list' (silent), 'focus', 'minimize', 'maximize', 'restore', or 'close'.")] = "list",
        title_or_process: Annotated[str, Field(description="Optional window title or process substring when hwnd is 0.")] = "",
        hwnd: Annotated[int, Field(description="Optional Win32 window handle (HWND) returned by a previous list/open_app call.")] = 0,
    ) -> str:
        """Manage top-level windows: `list` (completely silent), `focus`, `minimize`, `maximize`, `restore`, `close`."""
        res = await asyncio.to_thread(rt.manage_window, action=action, title_or_process=title_or_process, hwnd=hwnd)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool(annotations=desktop_rw)
    async def sixthsense_open_app(
        app: Annotated[str, Field(description="Authorized app name or full executable path (e.g. 'msedge', 'notepad', 'C:\\\\...\\\\App.exe').")],
        url: Annotated[str, Field(description="Optional URL to open when app is a browser ('msedge' or 'chrome').")] = "",
        new_window: Annotated[bool, Field(description="If true, launch a new window instead of reusing an existing one.")] = False,
        focus: Annotated[bool, Field(description="If true (default), bring the launched/reused window to foreground.")] = True,
    ) -> str:
        """Launch or focus an authorized Windows app (supports opening URLs in chrome/msedge)."""
        res = await asyncio.to_thread(rt.open_application, app, url=url, new_window=new_window, focus=focus)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool(annotations=ro)
    async def sixthsense_inspect(
        hwnd: Annotated[int, Field(description="Target Win32 HWND (0 resolves title_or_process or foreground window).")] = 0,
        title_or_process: Annotated[str, Field(description="Window title or process substring when hwnd is 0 (e.g. 'msedge').")] = "",
        mode: Annotated[str, Field(description="Inspection mode: 'uia' (controls), 'ocr' (visible text + line centers), 'snapshot' (image only), or 'all'.")] = "uia",
        include_text: Annotated[bool, Field(description="If true (default), include full UIA document text when mode is 'uia' or 'all'.")] = True,
        include_screenshot: Annotated[bool, Field(description="If true, attach a JPEG screenshot image to the response.")] = False,
        annotate: Annotated[bool, Field(description="If true (default), draw @eN bounding boxes on UIA screenshots.")] = True,
        window_only: Annotated[bool, Field(description="If true (default), silently capture only the target window via PrintWindow.")] = True,
        query: Annotated[str, Field(description="Optional text substring to locate via OCR and return query_match.screen_point.")] = "",
        max_elements: Annotated[int, Field(description="Maximum UIA elements to enumerate (default 160).")] = 160,
        max_width: Annotated[int, Field(description="Maximum JPEG screenshot width in pixels (default 1280).")] = 1280,
        include_words: Annotated[bool, Field(description="If false (default), omit per-word bounding boxes in OCR to keep JSON compact (~3KB instead of ~90KB).")] = False,
    ) -> list[TextContent | ImageContent]:
        """Read-only silent window inspection: `mode='uia' | 'ocr' | 'snapshot' | 'all'`. Uses PrintWindow when occluded."""
        res = await asyncio.to_thread(
            rt.inspect,
            hwnd=hwnd,
            title_or_process=title_or_process,
            mode=mode,
            include_text=include_text,
            include_screenshot=include_screenshot,
            annotate=annotate,
            window_only=window_only,
            query=query,
            max_elements=max_elements,
            max_width=max_width,
            include_words=include_words,
        )
        jpeg_b64 = res.pop("jpeg_b64", None)
        out: list[TextContent | ImageContent] = [
            TextContent(type="text", text=json.dumps(res, ensure_ascii=False, indent=2))
        ]
        if jpeg_b64:
            out.append(ImageContent(type="image", data=jpeg_b64, mimeType="image/jpeg"))
        return out

    @mcp.tool(annotations=ro)
    async def sixthsense_locate_visual(
        target_desc: Annotated[str, Field(description="Natural-language description of the visual UI icon/button/link to locate.")],
        hwnd: Annotated[int, Field(description="Optional Win32 HWND to inspect (0 uses window_title or current screen).")] = 0,
        window_title: Annotated[str, Field(description="Optional window title or process substring when hwnd is 0.")] = "",
        region: Annotated[list[int] | None, Field(description="Optional [x1, y1, x2, y2] sub-region crop in screen pixels.")] = None,
        window_only: Annotated[bool, Field(description="If true (default), capture only the specified window.")] = True,
        max_edge: Annotated[int, Field(description="Max image dimension sent to the VLM (default 1024).")] = 1024,
        provider: Annotated[str, Field(description="VLM backend: ''/'auto' (local Ollama preferred, cloud fallback), 'ollama', or 'openai_compat'.")] = "",
        refine_crop: Annotated[bool, Field(description="If true, run a Stage-2 zoomed crop refinement around the coarse hit for tiny taskbar/toolbar icons.")] = False,
        include_preview: Annotated[bool, Field(description="If true, attach an annotated JPEG marking the detected point.")] = False,
    ) -> list[TextContent | ImageContent]:
        """Read-only local Ollama (Qwen3-VL) or Cloud OpenAI-compatible visual eye: locate unlabeled icons/buttons into physical screen pixels."""

        def _run() -> dict[str, Any]:
            from sixthsense_desktop.overlay import OVERLAY
            target_hwnd = hwnd
            if not target_hwnd and window_title.strip():
                target_hwnd, _, _ = rt.enforce_window_access(0, window_title.strip())
            elif target_hwnd:
                rt.enforce_window_access(target_hwnd, "")
            reg_tuple = tuple(int(v) for v in region) if (region and len(region) == 4) else None
            OVERLAY.set_observing(f"视觉定位: {target_desc[:20]}")
            try:
                res = locate_visual_target(
                    target_desc,
                    hwnd=target_hwnd,
                    region=reg_tuple,  # type: ignore[arg-type]
                    display_index=rt.current_display,
                    window_only=window_only,
                    max_edge=max_edge,
                    provider=provider,
                    refine_crop=refine_crop,
                    draw_marker=include_preview,
                )
                ACTION_LOG.record(
                    state="observing",
                    mode="visual_grounder",
                    app=window_title or f"hwnd:{target_hwnd}",
                    action="locate_visual",
                    target=target_desc,
                    elapsed_ms=float(res.get("elapsed_ms") or 0.0),
                    ok=bool(res.get("ok") and res.get("found")),
                    detail=str(res.get("screen_point") or res.get("error") or ""),
                )
                return res
            finally:
                OVERLAY.end_observing()

        res = await asyncio.to_thread(_run)
        preview = res.pop("preview_jpeg", None)
        out: list[TextContent | ImageContent] = [
            TextContent(type="text", text=json.dumps(res, ensure_ascii=False, indent=2))
        ]
        if preview is not None:
            out.append(
                ImageContent(type="image", data=base64.b64encode(preview).decode("ascii"), mimeType="image/jpeg")
            )
        return out

    @mcp.tool(annotations=desktop_rw)
    async def sixthsense_act(
        actions: Annotated[list[ActionStep], Field(description="Ordered list of ActionStep dicts to execute atomically. Prefer target='@eN' or 'ocr+visual:keyword' over raw coordinates.")],
        hwnd: Annotated[int, Field(description="Target Win32 HWND (0 resolves title_or_process or foreground window).")] = 0,
        title_or_process: Annotated[str, Field(description="Window title or process substring when hwnd is 0 (e.g. 'msedge').")] = "",
        execution_mode: Annotated[str, Field(description="'auto' (silent UIA first, lazy foreground takeover), 'background' (UIA only), or 'takeover' (foreground with glow border).")] = "auto",
        finish: Annotated[str, Field(description="Post-action output: 'screenshot' (default, returns updated window image) or 'none'.")] = "screenshot",
        verify_expect: Annotated[str, Field(description="Optional post-condition check: 'any_change', 'title:...', 'ocr:...', or 'text:...'.")] = "",
        settle_ms: Annotated[int, Field(description="Milliseconds to wait after final step before capturing screenshot (default 120).")] = 120,
        hold_control: Annotated[bool, Field(description="If false (default), immediately release control lease & glow border when finished; set true only for tight multi-turn chains.")] = False,
        restore_focus: Annotated[bool, Field(description="If true, restore previous foreground window after releasing control.")] = False,
        window_only: Annotated[bool, Field(description="If true, capture target window via PrintWindow for finish='screenshot'.")] = False,
        max_width: Annotated[int, Field(description="Maximum JPEG screenshot width in pixels (default 1280).")] = 1280,
        coord_space: Annotated[str, Field(description="How raw coordinate=[x,y] is interpreted: 'auto', 'physical' (screen pixels), or 'image' (last screenshot pixels).")] = "auto",
        ocr_fallback_visual: Annotated[bool, Field(description="If true, automatically fall back missed 'ocr:...' targets to local Qwen3-VL visual grounding.")] = False,
    ) -> list[TextContent | ImageContent]:
        """Single-process desktop executor for 1 or multiple steps (`click`, `double_click`, `right_click`, `drag`,
        `scroll`, `type`, `set_value`, `hotkey`, `key_down`, `key_up`, `wait`). Supports targets `@eN`, `Type:Name`,
        `id:...`, `ocr:...`, `ocr+visual:...`, `visual:...` (Qwen3-VL 0.8s), or `coordinate:[x,y]`.
        Acquires shared cross-host control lease automatically and returns CONTROL_LEASE_HELD if another host is active."""
        raw_actions = [
            step.model_dump(exclude_none=True) if isinstance(step, ActionStep) else dict(step)
            for step in actions
        ]
        res = await asyncio.to_thread(
            rt.run_act,
            raw_actions,
            hwnd=hwnd,
            title_or_process=title_or_process,
            execution_mode=execution_mode,
            finish=finish,
            verify_expect=verify_expect,
            settle_ms=settle_ms,
            hold_control=hold_control,
            restore_focus=restore_focus,
            window_only=window_only,
            max_width=max_width,
            coord_space=coord_space,
            ocr_fallback_visual=ocr_fallback_visual,
        )
        jpeg_b64 = res.pop("jpeg_b64", None)
        out: list[TextContent | ImageContent] = [
            TextContent(type="text", text=json.dumps(res, ensure_ascii=False, indent=2))
        ]
        if jpeg_b64:
            out.append(ImageContent(type="image", data=jpeg_b64, mimeType="image/jpeg"))
        return out

    @mcp.tool(annotations=local_rw)
    async def sixthsense_control(
        action: Annotated[str, Field(description="Control command: 'status' (shared daemon/owner/hosts/can_takeover), 'begin', 'end', 'history', 'test_overlay', 'restart_shell', 'switch_display', 'clipboard_read', 'clipboard_write', 'clipboard_write_image', 'clipboard_write_files', or 'revoke_access'.")] = "status",
        text: Annotated[str, Field(description="Status banner text for 'begin', text payload for 'clipboard_write', or app name for 'revoke_access'.")] = "",
        path: Annotated[str, Field(description="Single local file/image path for clipboard_write_image or clipboard_write_files.")] = "",
        paths: Annotated[list[str] | None, Field(description="List of local file paths for clipboard_write_files.")] = None,
        app: Annotated[str, Field(description="App name to revoke when action='revoke_access'.")] = "",
        display_index: Annotated[int, Field(description="1-based monitor index for action='switch_display' (0 lists monitors).")] = 0,
        restore_focus: Annotated[bool, Field(description="If true (default), restore prior window focus on action='end'.")] = True,
        limit: Annotated[int, Field(description="Number of recent cross-host action log entries to return for action='history' (1-100, default 20).")] = 20,
        duration_ms: Annotated[int, Field(description="Duration in milliseconds for action='test_overlay' (400-5000, default 1500).")] = 1500,
    ) -> str:
        """Manage shared 4-state shell, cross-host control lease (`status`, `begin`, `end`, `history`, `test_overlay`,
        `restart_shell`), display selection (`switch_display`), clipboard, and `revoke_access`."""
        act = (action or "status").strip().lower()
        if act == "status":
            from sixthsense_desktop.overlay import OVERLAY
            return json.dumps({"ok": True, **OVERLAY.session_info()}, ensure_ascii=False, indent=2)
        if act == "history":
            n = min(100, max(1, int(limit)))
            return json.dumps(
                {"ok": True, "count": ACTION_LOG.count(), "limit": n, "entries": ACTION_LOG.recent(n)},
                ensure_ascii=False,
                indent=2,
            )
        if act == "test_overlay":
            from sixthsense_desktop.overlay import OVERLAY
            return json.dumps(OVERLAY.test_overlay(duration_ms=duration_ms), ensure_ascii=False, indent=2)
        if act == "restart_shell":
            from sixthsense_desktop.overlay import OVERLAY
            OVERLAY.restart_ui()
            return json.dumps({"ok": True, **OVERLAY.session_info()}, ensure_ascii=False, indent=2)
        if act == "begin":
            ok_lease, lease_info = rt.begin_control_session(text or "SixthSense 控制中")
            if not ok_lease:
                return json.dumps(lease_info, ensure_ascii=False, indent=2)
            from sixthsense_desktop.overlay import OVERLAY
            return json.dumps({"ok": True, **OVERLAY.session_info()}, ensure_ascii=False, indent=2)
        if act == "end":
            return json.dumps(rt.handback_control_session(restore_focus=restore_focus), ensure_ascii=False, indent=2)
        if act == "switch_display":
            displays = list_displays()
            if display_index >= 1:
                if display_index > len(displays):
                    return json.dumps({"ok": False, "error": f"显示器 {display_index} 超出范围", "displays": displays}, ensure_ascii=False)
                rt.current_display = display_index
            return json.dumps({"ok": True, "current_display": rt.current_display, "displays": displays}, ensure_ascii=False, indent=2)
        if act == "revoke_access":
            ok, msg = rt.policy.revoke(app or text)
            return json.dumps({"revoked": ok, "message": msg}, ensure_ascii=False, indent=2)
        if act == "clipboard_read":
            summary = await asyncio.to_thread(read_clipboard_summary)
            if contains_secret_literal(summary.get("text", "")):
                summary["text"] = "[REDACTED: 检测到疑似明文密钥或私钥，已脱敏]"
                summary["redacted"] = True
            return json.dumps(summary, ensure_ascii=False, indent=2)
        if act == "clipboard_write":
            if contains_secret_literal(text):
                return json.dumps({"ok": False, "blocked_sensitive": True, "error": "禁止通过剪贴板写入疑似明文密钥/私钥。"}, ensure_ascii=False)
            await asyncio.to_thread(write_clipboard_text, text, True)
            return json.dumps({"ok": True, "format": "CF_UNICODETEXT", "chars": len(text)}, ensure_ascii=False)
        if act == "clipboard_write_image":
            if not path or is_sensitive_file_path(path):
                return json.dumps({"ok": False, "blocked_sensitive": is_sensitive_file_path(path), "error": "图片路径缺失或位于敏感目录"}, ensure_ascii=False)
            return json.dumps(await asyncio.to_thread(write_clipboard_image, path, True), ensure_ascii=False)
        if act == "clipboard_write_files":
            targets = list(paths or []) + ([path] if path else [])
            if not targets or any(is_sensitive_file_path(p) for p in targets):
                return json.dumps({"ok": False, "blocked_sensitive": bool(targets), "error": "文件路径缺失或触及敏感目录"}, ensure_ascii=False)
            return json.dumps(await asyncio.to_thread(write_clipboard_files, targets, True), ensure_ascii=False)
        return json.dumps({"ok": False, "error": f"不支持的 control action: {action!r}"}, ensure_ascii=False)

    register_media_tools(mcp)
    register_learn_tools(mcp)
    register_security_tools(mcp)
    return mcp


def _parse_idle_exit_s(raw: str | None = None, default: float = 60.0) -> float:
    text = (raw if raw is not None else os.environ.get("SIXTHSENSE_IDLE_EXIT_S", "")).strip()
    if not text:
        return default
    try:
        val = float(text)
    except ValueError:
        return default
    return max(0.0, val)


def run_server(
    *,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8766,
    standalone: bool = False,
    daemon: bool = False,
    host_name: str = "",
) -> None:
    if daemon or transport in ("streamable-http", "http"):
        if host != "127.0.0.1":
            raise ValueError("MCP HTTP requires loopback 127.0.0.1")

        async def _serve_http() -> None:
            from pathlib import Path
            import uvicorn

            from sixthsense_desktop.overlay import OVERLAY
            from .daemon import (
                DAEMON_STATE_FILE,
                DEFAULT_IDLE_EXIT_S,
                _pid_alive,
                cleanup_daemon_state,
            )

            idle_exit_s = _parse_idle_exit_s(default=DEFAULT_IDLE_EXIT_S) if daemon else 0.0
            if daemon:
                LEASE_MANAGER.set_pid_alive_checker(_pid_alive)

            mcp = build_server(host=host, port=port, http=True)
            config = uvicorn.Config(
                mcp.streamable_http_app(),
                host=mcp.settings.host,
                port=mcp.settings.port,
                log_level=mcp.settings.log_level.lower(),
            )
            server = uvicorn.Server(config)

            def _request_exit() -> None:
                server.should_exit = True

            if daemon:
                OVERLAY.set_quit_handler(_request_exit)

            async def _idle_watchdog() -> None:
                import time

                idle_since: float | None = None
                poll_s = min(5.0, max(0.5, idle_exit_s / 4.0))
                while not server.should_exit:
                    await asyncio.sleep(poll_s)
                    if LEASE_MANAGER.is_idle():
                        now = time.monotonic()
                        if idle_since is None:
                            idle_since = now
                        elif (now - idle_since) >= idle_exit_s:
                            server.should_exit = True
                            break
                    else:
                        idle_since = None

            watchdog_task = asyncio.create_task(_idle_watchdog()) if (daemon and idle_exit_s > 0) else None
            state_path_raw = (os.environ.get("SIXTHSENSE_DAEMON_STATE_FILE") or "").strip()
            state_path = Path(state_path_raw) if state_path_raw else DAEMON_STATE_FILE
            try:
                await server.serve()
            finally:
                if watchdog_task is not None:
                    watchdog_task.cancel()
                    try:
                        await watchdog_task
                    except (asyncio.CancelledError, Exception):
                        pass
                if daemon:
                    OVERLAY.set_quit_handler(None)
                    OVERLAY.shutdown()
                    LEASE_MANAGER.set_pid_alive_checker(None)
                    cleanup_daemon_state(state_path, owner_pid=os.getpid())

        asyncio.run(_serve_http())
    elif standalone or os.environ.get("SIXTHSENSE_STANDALONE") == "1":
        build_server().run(transport="stdio")
    else:
        from .daemon import run_stdio_proxy

        run_stdio_proxy(explicit_host=host_name)
