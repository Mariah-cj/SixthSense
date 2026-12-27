"""Unit tests for the thin Doubao CLI connector (connectors/doubao/sixthsense_cli.py)."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

CLI_PATH = Path(__file__).resolve().parents[1] / "connectors" / "doubao" / "sixthsense_cli.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("sixthsense_doubao_cli", CLI_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_normalize_tool_name_and_kv_parsing(tmp_path: Path) -> None:
    cli = _load_cli()
    assert cli._normalize_tool_name("windows") == "sixthsense_windows"
    assert cli._normalize_tool_name("sixthsense_inspect") == "sixthsense_inspect"

    args = cli._load_json_args(None, None, ["hwnd=123", "include_text=false", "mode=uia", "ratio=0.5"])
    assert args == {"hwnd": 123, "include_text": False, "mode": "uia", "ratio": 0.5}

    jf = tmp_path / "args.json"
    jf.write_text(json.dumps({"hwnd": 42, "actions": [{"action": "wait", "timeout_ms": 100}]}), encoding="utf-8")
    merged = cli._load_json_args(None, str(jf), ["hwnd=99"])
    assert merged["hwnd"] == 99
    assert merged["actions"][0]["action"] == "wait"

    at_args = cli._load_json_args(f"@{jf}", None, None)
    assert at_args["hwnd"] == 42


def test_parse_mcp_sse_and_json_messages() -> None:
    cli = _load_cli()
    sse_resp = SimpleNamespace(
        headers={"content-type": "text/event-stream; charset=utf-8"},
        text='event: message\ndata: {"jsonrpc":"2.0","id":3,"result":{"ok":true}}\n\n',
    )
    msgs = cli._parse_mcp_messages(sse_resp)
    assert len(msgs) == 1 and msgs[0]["id"] == 3 and msgs[0]["result"]["ok"] is True

    json_resp = SimpleNamespace(
        headers={"content-type": "application/json"},
        text='{"jsonrpc":"2.0","id":2,"result":{"tools":[]}}',
    )
    assert cli._parse_mcp_messages(json_resp)[0]["id"] == 2


def test_format_and_print_result_saves_screenshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    cli = _load_cli()
    monkeypatch.setattr(cli, "SHOTS_DIR", tmp_path)
    fake_jpg = b"\xff\xd8\xff\xe0fakejpeg"
    cli._format_and_print_result(
        {
            "content": [
                {"type": "text", "text": '{"ok": true}'},
                {"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(fake_jpg).decode("ascii")},
            ]
        }
    )
    out = capsys.readouterr().out
    assert '{"ok": true}' in out
    assert "[Screenshots saved]" in out
    saved = list(tmp_path.glob("ss_*.jpg"))
    assert len(saved) == 1
    assert saved[0].read_bytes() == fake_jpg
