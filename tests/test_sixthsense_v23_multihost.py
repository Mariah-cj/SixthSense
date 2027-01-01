"""Unit & contract tests for SixthSense v2.3 cross-host daemon, lease, schemas, OCR slimming & hints."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from sixthsense_desktop.action_log import ACTION_LOG
from sixthsense_desktop.action_runner import DesktopRuntime
from sixthsense_desktop.lease import (
    LEASE_MANAGER,
    CallerIdentity,
    ControlLeaseManager,
    reset_current_caller,
    set_current_caller,
)
from sixthsense_desktop.policy import AccessPolicy
from sixthsense_mcp.server import EXPECTED_TOOL_COUNT, build_server


def test_lease_manager_exclusivity_handoff_and_ttl() -> None:
    mgr = ControlLeaseManager(default_ttl_s=6.0, host_ttl_s=60.0)
    agy = CallerIdentity(client_id="agy-1", host="Antigravity", pid=1001)
    vsc = CallerIdentity(client_id="vsc-2", host="VS Code", pid=2002)

    mgr.heartbeat(agy)
    mgr.heartbeat(vsc)

    ok, owner = mgr.acquire(agy, reason="操作 Edge", wait_timeout_s=0.1)
    assert ok is True
    assert owner["host"] == "Antigravity"

    # Re-entrant acquire by same client succeeds
    ok_re, _ = mgr.acquire(agy, reason="继续操作 Edge", wait_timeout_s=0.1)
    assert ok_re is True

    # Snapshot for VS Code shows busy & active owner
    snap_vsc = mgr.snapshot("vsc-2")
    assert snap_vsc["can_takeover"] is False
    assert snap_vsc["active_owner"]["host"] == "Antigravity"
    assert set(snap_vsc["connected_hosts"]) == {"Antigravity", "VS Code"}

    # Competing host gets structured CONTROL_LEASE_HELD
    ok_b, busy = mgr.acquire(vsc, reason="操作记事本", wait_timeout_s=0.05)
    assert ok_b is False
    assert busy["busy"] is True
    assert busy["code"] == "CONTROL_LEASE_HELD"
    assert busy["owner"]["host"] == "Antigravity"

    # Non-owner cannot release without force
    assert mgr.release("vsc-2", force=False) is False
    assert mgr.snapshot("vsc-2")["can_takeover"] is False

    # Owner releases -> VS Code can immediately take over
    assert mgr.release("agy-1") is True
    assert mgr.snapshot("vsc-2")["can_takeover"] is True
    ok_b2, owner_b = mgr.acquire(vsc, reason="接手操作", wait_timeout_s=0.1)
    assert ok_b2 is True
    assert owner_b["host"] == "VS Code"

    # Disconnect releases lease & removes host
    assert mgr.disconnect("vsc-2") is True
    snap_after = mgr.snapshot("agy-1")
    assert snap_after["active_owner"] is None
    assert snap_after["connected_hosts"] == ["Antigravity"]


def test_all_17_tools_have_annotations_and_parameter_descriptions(tmp_path) -> None:
    mcp = build_server(runtime=DesktopRuntime(AccessPolicy(tmp_path / "policy.json")))
    tools = asyncio.run(mcp.list_tools())
    assert len(tools) == EXPECTED_TOOL_COUNT == 19

    missing_annotations = [t.name for t in tools if not t.annotations]
    assert missing_annotations == [], f"Missing ToolAnnotations: {missing_annotations}"

    missing_param_desc: list[str] = []
    for t in tools:
        props = (t.inputSchema or {}).get("properties") or {}
        for pname, pspec in props.items():
            if not pspec.get("description"):
                missing_param_desc.append(f"{t.name}.{pname}")
    assert missing_param_desc == [], f"Missing parameter descriptions: {missing_param_desc}"

    # Verify sixthsense_act exposes typed ActionStep schema
    act_tool = next(t for t in tools if t.name == "sixthsense_act")
    defs = (act_tool.inputSchema or {}).get("$defs") or {}
    assert "ActionStep" in defs
    step_props = defs["ActionStep"].get("properties") or {}
    for expected_key in ("action", "target", "coordinate", "duration_ms", "direction", "amount"):
        assert expected_key in step_props
        assert step_props[expected_key].get("description")


def test_inspect_ocr_omits_words_by_default_and_preserves_on_request(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = DesktopRuntime(AccessPolicy(tmp_path / "policy.json"))
    monkeypatch.setattr(rt, "enforce_window_access", lambda hwnd, title: (12345, "Edge", "msedge.exe"))
    fake_meta = SimpleNamespace(to_dict=lambda: {"origin_x": 0, "origin_y": 0, "phys_width": 1920, "phys_height": 1080})
    verbose_ocr = {
        "ok": True,
        "text": "Hello World",
        "line_count": 1,
        "lines": [
            {
                "text": "Hello World",
                "center": [100, 50],
                "screen_rect": [80, 40, 120, 60],
                "image_rect": [80, 40, 120, 60],
                "words": [{"text": "Hello", "center": [90, 50]}, {"text": "World", "center": [110, 50]}],
            }
        ],
    }
    monkeypatch.setattr(rt, "_run_ocr", lambda **kw: (verbose_ocr, fake_meta))
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.GetForegroundWindow", lambda: 12345)

    compact = rt.inspect(hwnd=12345, mode="ocr", include_screenshot=False)
    assert "words" not in compact["ocr"]["lines"][0]
    assert compact["ocr"]["lines"][0]["text"] == "Hello World"
    assert compact["ocr"]["lines"][0]["center"] == [100, 50]

    full = rt.inspect(hwnd=12345, mode="ocr", include_screenshot=False, include_words=True)
    assert "words" in full["ocr"]["lines"][0]
    assert len(full["ocr"]["lines"][0]["words"]) == 2


def test_exec_wait_honors_duration_ms_and_ms_aliases(tmp_path) -> None:
    rt = DesktopRuntime(AccessPolicy(tmp_path / "policy.json"))
    t0 = time.perf_counter()
    res1 = rt._exec_wait({"action": "wait", "duration_ms": 60})
    res2 = rt._exec_wait({"action": "wait", "ms": 60})
    elapsed = time.perf_counter() - t0
    assert res1["ok"] is True and res1["waited_ms"] == 60
    assert res2["ok"] is True and res2["waited_ms"] == 60
    assert elapsed < 1.5


def test_action_log_records_caller_host_and_noop_hint(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    LEASE_MANAGER.reset()
    ACTION_LOG.clear()
    rt = DesktopRuntime(AccessPolicy(tmp_path / "policy.json"))
    monkeypatch.setattr(rt, "enforce_window_access", lambda hwnd, title: (9999, "Edge", "msedge.exe"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.IsWindow", lambda h: False)
    monkeypatch.setattr("sixthsense_desktop.action_runner.capture_screen", lambda **kw: (b"", MagicMock(), MagicMock()))
    monkeypatch.setattr("sixthsense_desktop.action_runner.image_delta_pct", lambda a, b: 0.0)
    monkeypatch.setattr(rt, "_exec_foreground_step", lambda *a, **kw: {"ok": True, "action": "click", "mode": "takeover"})

    tok = set_current_caller(CallerIdentity(client_id="vsc-test", host="VS Code", pid=4321))
    try:
        res = rt.run_act(
            [{"action": "click", "coordinate": [200, 200]}],
            hwnd=9999,
            execution_mode="takeover",
            finish="none",
            settle_ms=0,
        )
    finally:
        reset_current_caller(tok)
        LEASE_MANAGER.reset()

    assert res["ok"] is True
    assert res["host"] == "VS Code"
    assert "hint" in res and "ocr+visual" in res["hint"]
    recent = ACTION_LOG.recent(1)
    assert recent and recent[0]["host"] == "VS Code"


def test_proxy_idle_heartbeat_loop_pings_health_and_cancels_cleanly() -> None:
    from sixthsense_mcp.daemon import DEFAULT_HEARTBEAT_INTERVAL_S, _proxy_heartbeat_loop

    assert DEFAULT_HEARTBEAT_INTERVAL_S == 60.0
    hits: list[tuple[str, dict[str, str]]] = []

    class _FakeClient:
        async def get(self, url: str, headers: dict[str, str], timeout: float = 3.0):
            hits.append((url, headers))
            return SimpleNamespace(status_code=200)

    async def _run() -> None:
        task = asyncio.create_task(
            _proxy_heartbeat_loop(
                _FakeClient(),  # type: ignore[arg-type]
                lambda: {"base_url": "http://127.0.0.1:8766", "token": "tok"},
                lambda: "VS Code",
                "vs_code-test-1",
                interval_s=0.02,
            )
        )
        await asyncio.sleep(0.08)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run())
    assert len(hits) >= 2
    assert hits[0][0] == "http://127.0.0.1:8766/health"
    assert hits[0][1]["X-SixthSense-Client-Id"] == "vs_code-test-1"
    assert hits[0][1]["X-SixthSense-Host"] == "VS%20Code"


def test_capture_meta_isolated_per_client_and_window(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sixthsense_desktop.win32_input import CaptureMeta

    rt = DesktopRuntime(AccessPolicy(tmp_path / "policy.json"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.inspect_control_at_point", lambda x, y: (False, ""))

    # Host A (Doubao) inspects Resolve (window 1001: full HD scaled to 1280x720 at origin 0,0)
    meta_resolve = CaptureMeta(
        display_index=0,
        origin_x=0,
        origin_y=0,
        phys_width=1920,
        phys_height=1080,
        img_width=1280,
        img_height=720,
    )
    # Host B (Antigravity) concurrently inspects Doubao (window 2002: shifted rect)
    meta_doubao = CaptureMeta(
        display_index=0,
        origin_x=300,
        origin_y=150,
        phys_width=1000,
        phys_height=800,
        img_width=1000,
        img_height=800,
    )

    tok_a = set_current_caller(CallerIdentity(client_id="doubao-1", host="Doubao", pid=111))
    try:
        rt._store_capture_meta(meta_resolve, hwnd=1001)
    finally:
        reset_current_caller(tok_a)

    tok_b = set_current_caller(CallerIdentity(client_id="agy-1", host="Antigravity", pid=222))
    try:
        rt._store_capture_meta(meta_doubao, hwnd=2002)
        # Host B maps via its own Doubao capture
        sx_b, sy_b, _, _ = rt._resolve_point(coordinate=[100, 100], hwnd=2002, coord_space="auto")
        assert (sx_b, sy_b) == (400, 250)
    finally:
        reset_current_caller(tok_b)

    # Host A's Resolve coordinate mapping must NOT be polluted by Host B's inspect
    tok_a2 = set_current_caller(CallerIdentity(client_id="doubao-1", host="Doubao", pid=111))
    try:
        sx_a, sy_a, desc_a, _ = rt._resolve_point(coordinate=[640, 360], hwnd=1001, coord_space="auto")
        assert (sx_a, sy_a) == (960, 540)
        assert "img(640,360)->screen(960,540)" in desc_a

        # Same host acting on a different uninspected window (hwnd=3003) does not mis-apply window 1001's crop
        sx_other, sy_other, desc_other, _ = rt._resolve_point(coordinate=[500, 400], hwnd=3003, coord_space="auto")
        assert (sx_other, sy_other) == (500, 400)
        assert desc_other == "screen(500,400)"
    finally:
        reset_current_caller(tok_a2)

    # Disconnecting Host A clears its cache without touching Host B
    rt.clear_client_meta("doubao-1")
    tok_a3 = set_current_caller(CallerIdentity(client_id="doubao-1", host="Doubao", pid=111))
    try:
        assert rt.last_meta is None
    finally:
        reset_current_caller(tok_a3)
    tok_b2 = set_current_caller(CallerIdentity(client_id="agy-1", host="Antigravity", pid=222))
    try:
        assert rt.last_meta == meta_doubao
    finally:
        reset_current_caller(tok_b2)


def test_per_step_coord_space_screen_override(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sixthsense_desktop.win32_input import CaptureMeta

    rt = DesktopRuntime(AccessPolicy(tmp_path / "policy.json"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.IsWindow", lambda h: False)
    monkeypatch.setattr("sixthsense_desktop.action_runner.inspect_control_at_point", lambda x, y: (False, ""))
    clicked: list[tuple[int, int]] = []
    monkeypatch.setattr(
        "sixthsense_desktop.action_runner.mouse_click",
        lambda x, y, button="left", clicks=1: clicked.append((x, y)),
    )

    rt._store_capture_meta(
        CaptureMeta(
            display_index=1,
            origin_x=0,
            origin_y=0,
            phys_width=1920,
            phys_height=1080,
            img_width=1280,
            img_height=720,
        ),
        hwnd=0,
    )
    res = rt._exec_foreground_step(
        {"action": "click", "coordinate": [1590, 924], "coord_space": "screen"},
        hwnd=0,
        coord_space="auto",
    )
    assert res["ok"] is True
    assert clicked == [(1590, 924)]
    assert res["point"] == [1590, 924]


def test_dead_pid_pruning_and_idle_detection() -> None:
    alive_pids = {1001, 2002}
    mgr = ControlLeaseManager(
        default_ttl_s=60.0,
        host_ttl_s=180.0,
        pid_alive_fn=lambda pid: pid in alive_pids,
        dead_pid_grace_s=0.0,
    )
    trae = CallerIdentity(client_id="trae-1", host="Trae CN", pid=1001)
    agy = CallerIdentity(client_id="agy-1", host="Antigravity", pid=2002)

    mgr.heartbeat(trae)
    mgr.heartbeat(agy)
    assert mgr.is_idle() is False

    # Dead host holding an active lease gets pruned & lease released immediately
    ok, _ = mgr.acquire(trae, reason="操作中", wait_timeout_s=0.1)
    assert ok is True
    alive_pids.remove(1001)

    snap = mgr.snapshot("agy-1")
    assert snap["connected_hosts"] == ["Antigravity"]
    assert snap["active_owner"] is None
    assert snap["can_takeover"] is True
    assert mgr.is_idle() is False

    # Once last live host exits, manager reports idle for daemon auto-exit
    alive_pids.remove(2002)
    assert mgr.is_idle() is True


def test_cleanup_daemon_state_respects_owner_pid(tmp_path) -> None:
    from sixthsense_mcp.daemon import cleanup_daemon_state, save_daemon_state

    state_file = tmp_path / "daemon.json"
    save_daemon_state({"pid": 99999, "port": 8766}, state_file=state_file)

    # Exiting older daemon must NOT delete a newer daemon's state file
    assert cleanup_daemon_state(state_file, owner_pid=12345) is False
    assert state_file.is_file()

    # Exiting owner daemon deletes cleanly
    assert cleanup_daemon_state(state_file, owner_pid=99999) is True
    assert not state_file.exists()


def test_overlay_quit_handler_and_shutdown_callback() -> None:
    from sixthsense_desktop.overlay import ControlOverlay

    ov = ControlOverlay()
    called: list[str] = []

    class _FakeTray:
        def set_state(self, st: str, detail: str = "") -> None:
            pass

        def stop(self) -> None:
            called.append("tray_stop")

    ov.attach_tray(_FakeTray())  # type: ignore[arg-type]
    ov.set_quit_handler(lambda: called.append("quit"))
    ov._handle_tray_quit()
    assert called == ["quit"]

    ov.shutdown()
    assert "tray_stop" in called


def test_parse_idle_exit_env() -> None:
    from sixthsense_mcp.server import _parse_idle_exit_s

    assert _parse_idle_exit_s("", 60.0) == 60.0
    assert _parse_idle_exit_s("0", 60.0) == 0.0
    assert _parse_idle_exit_s("30", 60.0) == 30.0
    assert _parse_idle_exit_s("-5", 60.0) == 0.0
    assert _parse_idle_exit_s("bad", 60.0) == 60.0



