"""End-to-end in-memory MCP tests for SixthSense v2 unified server and hooks."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from sixthsense_desktop.action_runner import DesktopRuntime
from sixthsense_desktop.policy import AccessPolicy
from sixthsense_mcp.server import EXPECTED_TOOL_COUNT, TOOL_NAMES, build_server

ROOT = Path(__file__).resolve().parents[1]
HOOK_SCRIPT = ROOT / "plugin" / "hooks" / "guard.py"


def test_mcp_v2_exact_tool_surface_and_safety(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIXTHSENSE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("SIXTHSENSE_LESSONS_DB", str(tmp_path / "lessons.db"))
    rt = DesktopRuntime(AccessPolicy(state_file=tmp_path / "policy.json"))

    async def run() -> None:
        async with create_connected_server_and_client_session(build_server(rt)) as client:
            tools = (await client.list_tools()).tools
            names = {t.name for t in tools}
            assert len(tools) == EXPECTED_TOOL_COUNT == 19
            assert names == set(TOOL_NAMES)
            assert not any(n.startswith("freefall_") for n in names)
            assert {"sixthsense_security_audit", "sixthsense_security_guide"} <= names

            # Request access blocks protected app, grants normal app & persists
            deny_res = await client.call_tool("sixthsense_request_access", {"app": "1password"})
            assert json.loads(deny_res.content[0].text)["granted"] is False
            grant_res = await client.call_tool("sixthsense_request_access", {"app": "notepad", "reason": "test"})
            assert json.loads(grant_res.content[0].text)["granted"] is True

            # Secret leakage blocked in clipboard control
            sec_res = await client.call_tool(
                "sixthsense_control",
                {"action": "clipboard_write", "text": "sk-" + "B" * 24},
            )
            assert json.loads(sec_res.content[0].text)["blocked_sensitive"] is True

            # Split hotkey alt+f4 blocked before touching foreground window
            act_res = await client.call_tool(
                "sixthsense_act",
                {
                    "actions": [{"action": "key_down", "text": "alt"}, {"action": "key", "text": "f4"}],
                    "finish": "none",
                },
            )
            act_payload = json.loads(act_res.content[0].text)
            assert act_payload["ok"] is False and act_payload["blocked_sensitive"] is True

    asyncio.run(run())


def test_plugin_guard_hook_pretool_and_stop(tmp_path: Path) -> None:
    env = {"SYSTEMROOT": r"C:\Windows", "PATH": r"C:\Windows\System32", "SIXTHSENSE_STATE_DIR": str(tmp_path)}

    # 1. Stop writes stop_signal file cleanly
    stop_proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps({"hookEventName": "Stop"}),
        capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    assert json.loads(stop_proc.stdout) == {}
    assert (tmp_path / "stop_signal").is_file()

    # 2. Protected process denied in request_access
    deny_proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps({
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "sixthsense", "ToolName": "sixthsense_request_access", "Arguments": {"app": "keepass"}}},
        }),
        capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    assert json.loads(deny_proc.stdout)["decision"] == "deny"

    # 3. Unrelated MCP server passes immediately
    other_proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps({
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "context7", "ToolName": "query-docs", "Arguments": {}}},
        }),
        capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    assert json.loads(other_proc.stdout)["decision"] == "allow"
