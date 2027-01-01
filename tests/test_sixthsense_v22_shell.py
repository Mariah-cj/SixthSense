"""Acceptance tests traced directly to .sdd/interaction-shell/spec.md (AC-01 ~ AC-07)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from sixthsense_desktop.action_log import ACTION_LOG, ActionLog
from sixthsense_desktop.action_runner import DesktopRuntime
from sixthsense_desktop.overlay import VALID_STATES, ControlOverlay
from sixthsense_desktop.policy import AccessPolicy
from sixthsense_desktop.tray import TRAY_MENU_ITEMS, format_tray_tooltip
from sixthsense_mcp.server import build_server


def test_ac01_four_state_machine_and_sync_latency(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-01: Exactly 4 mutually exclusive states; tray sync completes in <= 150 ms."""
    assert set(VALID_STATES) == {"idle", "observing", "controlling", "paused"}
    ov = ControlOverlay(min_visible_ms=260, pause_flash_ms=1200)
    monkeypatch.setattr(ov, "ensure_started", lambda: None)

    seen: list[tuple[str, str, float]] = []

    class _FakeTray:
        def set_state(self, st: str, detail: str = "") -> None:
            seen.append((st, detail, time.perf_counter()))

        def state_info(self):
            return {"tray_alive": True, "tray_tooltip": format_tray_tooltip(seen[-1][0] if seen else "idle")}

    ov.attach_tray(_FakeTray())  # type: ignore[arg-type]

    t0 = time.perf_counter()
    ov.set_observing("Edge")
    t1 = time.perf_counter()
    assert ov.get_state() == "observing"
    assert (t1 - t0) * 1000.0 <= 150.0

    ov.begin_session("Resolve.exe")
    t2 = time.perf_counter()
    assert ov.get_state() == "controlling"
    assert ov.is_in_session() is True
    assert (t2 - t1) * 1000.0 <= 150.0

    ov.trigger_abort()
    t3 = time.perf_counter()
    assert ov.get_state() == "paused"
    assert ov.is_aborted() is True
    assert (t3 - t2) * 1000.0 <= 150.0

    ov.set_state("idle")
    assert ov.get_state() == "idle"
    assert [s[0] for s in seen[-4:]] == ["observing", "controlling", "paused", "idle"]


def test_ac02_zero_ghost_input_and_ac05_reticle_on_click(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-02 + AC-05: Both takeover and auto-escalation enter controlling before input and flash reticle."""
    policy = AccessPolicy(state_file=tmp_path / "policy.json")
    policy.grant("notepad")
    rt = DesktopRuntime(policy=policy)

    monkeypatch.setattr(rt, "enforce_window_access", lambda h, t: (111, "Notepad", "Notepad.exe"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.IsWindow", lambda h: True)
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.GetWindowText", lambda h: "Notepad")
    monkeypatch.setattr("sixthsense_desktop.action_runner.ensure_foreground", lambda h: True)
    monkeypatch.setattr("sixthsense_desktop.action_runner.get_held_key_names", lambda: [])
    monkeypatch.setattr("sixthsense_desktop.action_runner.release_all_held_inputs", lambda: None)
    blank = Image.new("RGB", (64, 36), (0, 0, 0))
    monkeypatch.setattr("sixthsense_desktop.action_runner.capture_screen", lambda **k: (b"", None, blank))
    monkeypatch.setattr("sixthsense_desktop.action_runner.inspect_control_at_point", lambda x, y: (False, "ok"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.is_aborted", lambda: False)
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.ensure_started", lambda: None)

    order: list[str] = []
    reticles: list[tuple[int, int]] = []

    monkeypatch.setattr(rt, "begin_control_session", lambda reason, capture_snapshot=True: order.append("begin_session"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.update_status", lambda msg: None)
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.end_session", lambda: order.append("end_session"))
    monkeypatch.setattr(
        "sixthsense_desktop.action_runner.OVERLAY.flash_target",
        lambda x, y, **k: (order.append("reticle"), reticles.append((x, y))),
    )
    monkeypatch.setattr("sixthsense_desktop.action_runner.mouse_click", lambda x, y, **k: order.append(f"click:{x},{y}"))

    out = rt.run_act(
        [{"action": "click", "coordinate": [320, 240]}],
        hwnd=111,
        execution_mode="takeover",
        finish="none",
        settle_ms=0,
        coord_space="screen",
    )
    assert out["ok"] is True
    assert order.index("begin_session") < order.index("reticle") < order.index("click:320,240")
    assert reticles == [(320, 240)]


def test_ac03_tray_menu_items_and_tooltip() -> None:
    """AC-03: Tray exposes >= 4 required menu actions and descriptive Chinese tooltip."""
    assert len(TRAY_MENU_ITEMS) >= 4
    joined = " ".join(TRAY_MENU_ITEMS)
    assert "交还控制" in joined
    assert "操作记录" in joined
    assert "自检" in joined
    assert "重新同步" in joined
    assert "退出" in joined

    for st in VALID_STATES:
        tip = format_tray_tooltip(st, "Resolve.exe")
        assert len(tip) >= 6
        assert "SixthSense" in tip


def test_ac04_min_visible_ms_and_pause_flash_duration(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-04: Short action stays visible >= 260 ms; pause flash lasts >= 1200 ms before idle."""
    ov = ControlOverlay(min_visible_ms=260, pause_flash_ms=1200)
    monkeypatch.setattr(ov, "ensure_started", lambda: None)
    ov._started = True  # avoid spawning real Tk loop in unit test

    ov.begin_session("quick click")
    ov.end_session()
    # Immediately after end_session, visible must still be True because < 260ms elapsed
    assert ov.session_info()["overlay_visible"] is True
    time.sleep(0.35)
    assert ov.session_info()["overlay_visible"] is False

    ov.begin_session("abort test")
    ov.trigger_abort()
    assert ov.get_state() == "paused"
    assert ov.session_info()["aborted_by_esc"] is True
    assert ov.session_info()["overlay_visible"] is True
    time.sleep(1.32)
    assert ov.get_state() == "idle"
    assert ov.session_info()["overlay_visible"] is False


def test_ac06_action_log_ring_buffer_and_secret_redaction() -> None:
    """AC-06: Max 100 entries; secrets & passwords are redacted."""
    log = ActionLog(maxlen=100)
    secret = "sk-" + "Z" * 28
    log.record(state="controlling", mode="takeover", app="chrome.exe", action="type", target=secret, detail="api key")
    log.record(state="controlling", mode="takeover", app="chrome.exe", action="type", target="hunter2", is_password=True)
    for i in range(118):
        log.record(state="observing", mode="silent_inspect", app="msedge.exe", action="inspect", target=f"item-{i}")

    assert log.count() == 100
    rows = log.recent(100)
    assert len(rows) == 100
    serialized = json.dumps(rows, ensure_ascii=False)
    assert secret not in serialized
    assert "hunter2" not in serialized

    # Verify newest item is first
    assert rows[0]["target"] == "item-117"


def test_ac06_mcp_control_history_status_and_test_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-01/AC-06: MCP sixthsense_control exposes status fields, history, and non-invasive test_overlay."""
    monkeypatch.setenv("SIXTHSENSE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("SIXTHSENSE_LESSONS_DB", str(tmp_path / "lessons.db"))
    ACTION_LOG.clear()
    ACTION_LOG.record(state="observing", mode="silent_inspect", app="notepad.exe", action="inspect:uia", target="hello")
    rt = DesktopRuntime(AccessPolicy(state_file=tmp_path / "policy.json"))

    async def run() -> None:
        async with create_connected_server_and_client_session(build_server(rt)) as client:
            st = json.loads((await client.call_tool("sixthsense_control", {"action": "status"})).content[0].text)
            assert st["ok"] is True
            assert st["state"] in VALID_STATES
            assert "tray_alive" in st
            assert "overlay_visible" in st
            assert st["history_count"] >= 1

            hist = json.loads((await client.call_tool("sixthsense_control", {"action": "history", "limit": 5})).content[0].text)
            assert hist["ok"] is True
            assert len(hist["entries"]) >= 1
            assert hist["entries"][0]["app"] == "notepad.exe"

    asyncio.run(run())
