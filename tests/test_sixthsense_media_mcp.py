"""Tests for SixthSense v2 media perception & studio MCP tools."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from sixthsense_media.models import AudioReport, AVTimelineReport, VisualReport
from sixthsense_mcp.server import TOOL_NAMES, build_server

FFMPEG = shutil.which("ffmpeg") or ""


def _error_text(result: Any) -> str:
    return " ".join(part.text for part in result.content if getattr(part, "text", None))


@pytest.fixture(scope="module")
def av_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("v2_media") / "clip.mp4"
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0x3366CC:s=160x90:d=3:r=25",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-shortest", str(out),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    return out


def test_build_registers_all_17_v2_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIXTHSENSE_STATE_DIR", str(tmp_path))

    async def run() -> list[Any]:
        async with create_connected_server_and_client_session(build_server()) as client:
            return list((await client.list_tools()).tools)

    tools = asyncio.run(run())
    names = {tool.name for tool in tools}
    assert len(tools) == 19
    assert names == set(TOOL_NAMES)
    assert all(tool.description and tool.inputSchema for tool in tools)


def test_bad_args_are_clear_tool_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIXTHSENSE_STATE_DIR", str(tmp_path))
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"placeholder")
    cases = [
        ("sixthsense_analyze_audio", {"path": str(tmp_path / "missing.mp4")}, "path"),
        ("sixthsense_analyze_audio", {"path": str(clip), "start_s": -0.5}, "start_s"),
        ("sixthsense_analyze_visual", {"path": str(clip), "sheet_dir": str(tmp_path)}, "sheet_dir"),
    ]

    async def run() -> list[tuple[Any, str]]:
        async with create_connected_server_and_client_session(build_server()) as client:
            return [(await client.call_tool(name, args), needle) for name, args, needle in cases]

    for result, needle in asyncio.run(run()):
        assert result.isError, needle
        text = _error_text(result)
        assert needle in text, text
        assert "Traceback" not in text and 'File "' not in text, text


def test_media_tools_via_v2_mcp(av_clip: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fallback_bin = Path(FFMPEG).parent
    if not shutil.which("ffmpeg") and fallback_bin.exists():
        monkeypatch.setenv("PATH", str(fallback_bin) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("SIXTHSENSE_STATE_DIR", str(tmp_path))

    calls: list[tuple[str, dict[str, Any], type[Any]]] = [
        ("sixthsense_analyze_audio", {"path": str(av_clip)}, AudioReport),
        ("sixthsense_analyze_visual", {"path": str(av_clip), "sheet_dir": str(tmp_path / "visual_sheet")}, VisualReport),
        ("sixthsense_analyze_media", {"path": str(av_clip), "sheet_dir": str(tmp_path / "media_sheet")}, AVTimelineReport),
    ]

    async def run() -> list[tuple[str, dict[str, Any], type[Any]]]:
        results: list[tuple[str, dict[str, Any], type[Any]]] = []
        async with create_connected_server_and_client_session(build_server()) as client:
            for name, args, model in calls:
                result = await client.call_tool(name, args)
                assert not result.isError, _error_text(result)
                results.append((name, json.loads(result.content[0].text), model))
        return results

    reports = {name: model.model_validate(data) for name, data, model in asyncio.run(run())}
    assert reports["sixthsense_analyze_audio"].meta.duration_s == pytest.approx(3.0, abs=0.2)
    assert reports["sixthsense_analyze_visual"].duration_s == pytest.approx(3.0, abs=0.2)
    assert reports["sixthsense_analyze_media"].segments
    assert Path(reports["sixthsense_analyze_visual"].contact_sheet_path or "").is_file()
    assert Path(reports["sixthsense_analyze_media"].visual.contact_sheet_path or "").is_file()
