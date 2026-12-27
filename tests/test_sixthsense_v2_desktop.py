"""Unit tests for SixthSense v2 desktop safety, policy, target parser, delta diff & runner."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sixthsense_desktop.fast_action import check_expectation, diff_ui_snapshots
from sixthsense_desktop.ocr_engine import normalize_ocr_text
from sixthsense_desktop.policy import AccessPolicy, normalize_app_name
from sixthsense_desktop.safety import (
    contains_secret_literal,
    inspect_action_safety,
    inspect_batch_safety,
    is_sensitive_file_path,
    normalize_hotkey,
)
from sixthsense_desktop.uia_engine import parse_target_spec


def test_policy_per_app_and_wildcard_never_allows_protected(tmp_path: Path) -> None:
    policy = AccessPolicy(state_file=tmp_path / "policy.json")
    ok, _ = policy.is_allowed("msedge")
    assert not ok

    assert policy.grant("1password")[0] is False
    assert policy.grant("Edge", reason="browse")[0] is True
    assert policy.is_allowed("msedge.exe")[0] is True
    assert policy.is_allowed(r"C:\Program Files\Blackmagic Design\DaVinci Resolve\Resolve.exe")[0] is False

    # Wildcard enables normal apps (like Resolve) while keeping protected apps permanently denied
    assert policy.grant("*")[0] is True
    assert policy.is_allowed("resolve")[0] is True
    assert policy.is_allowed("credentialuibroker")[0] is False
    assert policy.is_allowed("sechealthui")[0] is False
    assert normalize_app_name("达芬奇") == "resolve"


def test_safety_guardrails_catch_split_chords_passwords_and_secrets() -> None:
    assert normalize_hotkey("Alt + F4") == "alt+f4"
    assert contains_secret_literal("sk-" + "A" * 24) is True
    assert is_sensitive_file_path(r"C:\Users\MCJ\.ssh\id_ed25519") is True
    assert is_sensitive_file_path(r"C:\Media\Work\out\clip.mp4") is False

    dec, cat, _ = inspect_action_safety({"action": "click"}, is_password=True)
    assert dec == "deny" and cat == "password_field"

    dec2, cat2, _ = inspect_action_safety({"action": "click", "target": "visual:立即付款按钮"})
    assert dec2 == "ask" and cat2 == "payment"

    # Split chord attack: key_down alt + key f4
    idx, dec3, _, _ = inspect_batch_safety([
        {"action": "key_down", "text": "alt"},
        {"action": "key", "text": "f4"},
    ])
    assert idx == 2 and dec3 == "ask"


def test_parse_target_spec_supports_all_v2_tiers() -> None:
    assert parse_target_spec("@e12") == ("ref", None, "@e12")
    assert parse_target_spec("id:SearchBox") == ("id", None, "SearchBox")
    assert parse_target_spec("按钮:导出") == ("name", "ButtonControl", "导出")
    assert parse_target_spec("uia:Button:Export") == ("name", "ButtonControl", "Export")
    assert parse_target_spec("ocr:导出视频") == ("ocr", None, "导出视频")
    assert parse_target_spec("ocr+visual:未完成") == ("ocr_or_visual", None, "未完成")
    assert parse_target_spec("ocr_or_visual:未完成") == ("ocr_or_visual", None, "未完成")
    assert parse_target_spec("visual:绿色播放箭头图标") == ("visual", None, "绿色播放箭头图标")
    assert normalize_ocr_text("导 出 视 频 v2") == "导出视频 v2"


def test_mixed_batch_runs_uia_silently_and_ocr_falls_back_to_visual(
    tmp_path: Path, monkeypatch
) -> None:
    from PIL import Image
    from sixthsense_desktop.action_runner import DesktopRuntime

    policy = AccessPolicy(state_file=tmp_path / "policy.json")
    policy.grant("msedge")
    rt = DesktopRuntime(policy=policy)

    monkeypatch.setattr(rt, "enforce_window_access", lambda h, t: (12345, "Edge", "msedge.exe"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.IsWindow", lambda h: True)
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.GetWindowText", lambda h: "Edge")
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.GetForegroundWindow", lambda: 12345)
    monkeypatch.setattr("sixthsense_desktop.action_runner.ensure_foreground", lambda h: True)
    monkeypatch.setattr("sixthsense_desktop.action_runner.get_held_key_names", lambda: [])
    monkeypatch.setattr("sixthsense_desktop.action_runner.release_all_held_inputs", lambda: None)
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.begin_session", lambda *a, **k: None)
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.update_status", lambda *a, **k: None)
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.end_session", lambda *a, **k: None)
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.is_aborted", lambda: False)
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.is_in_session", lambda: False)
    blank = Image.new("RGB", (64, 36), (0, 0, 0))
    monkeypatch.setattr("sixthsense_desktop.action_runner.capture_screen", lambda **k: (b"", None, blank))

    bg_calls: list[str] = []
    fg_clicks: list[tuple[int, int]] = []

    def _fake_bg(**kwargs):
        bg_calls.append(kwargs["target"])
        return {"ok": True, "action": kwargs["action"], "mode": "background_uia", "resolved": kwargs["target"]}

    monkeypatch.setattr("sixthsense_desktop.action_runner.try_background_uia_action", _fake_bg)
    monkeypatch.setattr("sixthsense_desktop.action_runner.mouse_click", lambda x, y, **k: fg_clicks.append((x, y)))
    monkeypatch.setattr("sixthsense_desktop.action_runner.inspect_control_at_point", lambda x, y: (False, "未完成"))
    monkeypatch.setattr(rt, "_run_ocr", lambda **k: ({"words": [], "text": ""}, None))
    monkeypatch.setattr(
        "sixthsense_desktop.action_runner.locate_visual_target",
        lambda desc, **k: {"found": True, "screen_point": [499, 241], "label": "未完成", "vlm_ms": 812.0},
    )

    # Mixed batch: Step 1 (UIA) -> Step 2 (ocr+visual miss -> Qwen3-VL fallback) -> Step 3 (UIA)
    out = rt.run_act(
        [
            {"action": "click", "target": "Tab:个人空间"},
            {"action": "click", "target": "ocr:未完成"},
            {"action": "click", "target": "作业"},
        ],
        hwnd=12345,
        execution_mode="auto",
        finish="none",
        settle_ms=0,
        ocr_fallback_visual=True,
    )
    assert out["ok"] is True
    assert out["execution_used"] == "hybrid_silent_first"
    assert out["background_steps"] == 2
    assert out["takeover_steps"] == 1
    assert bg_calls == ["Tab:个人空间", "作业"]
    assert fg_clicks == [(499, 241)]
    assert "ocr_fallback_visual:" in out["steps"][1]["resolved"]

    # Without fallback enabled, plain ocr: miss still fails clearly
    out_no_fb = rt.run_act(
        [{"action": "click", "target": "ocr:未完成"}],
        hwnd=12345,
        execution_mode="auto",
        finish="none",
        settle_ms=0,
        ocr_fallback_visual=False,
    )
    assert out_no_fb["ok"] is False
    assert "OCR 未识别到文本" in out_no_fb["steps"][0]["error"]


def test_takeover_mode_always_starts_control_overlay_session(tmp_path: Path, monkeypatch) -> None:
    from PIL import Image
    from sixthsense_desktop.action_runner import DesktopRuntime

    policy = AccessPolicy(state_file=tmp_path / "policy.json")
    policy.grant("resolve")
    rt = DesktopRuntime(policy=policy)

    monkeypatch.setattr(rt, "enforce_window_access", lambda h, t: (12345, "Resolve", "Resolve.exe"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.IsWindow", lambda h: True)
    monkeypatch.setattr("sixthsense_desktop.action_runner.win32gui.GetWindowText", lambda h: "Resolve")
    monkeypatch.setattr("sixthsense_desktop.action_runner.ensure_foreground", lambda h: True)
    monkeypatch.setattr("sixthsense_desktop.action_runner.get_held_key_names", lambda: [])
    monkeypatch.setattr("sixthsense_desktop.action_runner.release_all_held_inputs", lambda: None)
    blank = Image.new("RGB", (64, 36), (0, 0, 0))
    monkeypatch.setattr("sixthsense_desktop.action_runner.capture_screen", lambda **k: (b"", None, blank))
    monkeypatch.setattr("sixthsense_desktop.action_runner.mouse_click", lambda *a, **k: None)
    monkeypatch.setattr("sixthsense_desktop.action_runner.inspect_control_at_point", lambda x, y: (False, "btn"))

    events: list[str] = []
    monkeypatch.setattr(rt, "begin_control_session", lambda reason, capture_snapshot=True: events.append(f"begin:{reason}"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.update_status", lambda msg: events.append(f"update:{msg}"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.park_session", lambda msg: events.append(f"park:{msg}"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.end_session", lambda: events.append("end"))
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.is_aborted", lambda: False)
    monkeypatch.setattr("sixthsense_desktop.action_runner.OVERLAY.is_in_session", lambda: True)

    out = rt.run_act(
        [{"action": "click", "coordinate": [100, 100]}],
        hwnd=12345,
        execution_mode="takeover",
        finish="none",
        settle_ms=0,
        hold_control=True,
        coord_space="screen",
    )
    assert out["ok"] is True
    assert out["in_control_session"] is True
    assert any(e.startswith("begin:") for e in events), events
    assert any(e.startswith("park:") for e in events), events


def test_ui_delta_diff_and_expect_verification() -> None:
    before: dict[str, Any] = {
        "title": "New Tab",
        "fingerprint": "aaa111",
        "labels": ["EditControl:Address", "ButtonControl:Back"],
        "text_excerpt": "Search the web",
        "ocr_text": "",
    }
    after: dict[str, Any] = {
        "title": "Qwen3-VL Benchmark - Bing",
        "fingerprint": "bbb222",
        "labels": ["EditControl:Address", "LinkControl:Qwen3-VL GitHub"],
        "text_excerpt": "801 ms latency on RTX 4060",
        "ocr_text": "801 ms",
    }
    delta = diff_ui_snapshots(before, after)
    assert delta["changed"] is True
    assert delta["title_changed"] is True
    assert check_expectation("title:Bing", after, delta)[0] is True
    assert check_expectation("text:801 ms", after, delta)[0] is True
    assert check_expectation("ocr:801 ms", after, delta)[0] is True
    assert check_expectation("control:GitHub", after, delta)[0] is True
    assert check_expectation("missing_xyz", after, delta)[0] is False
