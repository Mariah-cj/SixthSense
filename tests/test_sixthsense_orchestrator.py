"""Tests for M3-02 media edit orchestrator, automatic lessons and 16 MCP tools."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from sixthsense_learn import LessonStore, seed_builtin_lessons
from sixthsense_mcp.server import TOOL_NAMES, build_server
from sixthsense_media.models import EditClip, EditPlan, RenderResult
from sixthsense_media.orchestrator import plan_highlight_montage, render_edit_plan

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = shutil.which("ffmpeg") or ""
FFPROBE = shutil.which("ffprobe") or ""


def _error_text(result: Any) -> str:
    return " ".join(part.text for part in result.content if getattr(part, "text", None))


def _parse_lessons_result(result: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for part in result.content:
        text = getattr(part, "text", None)
        if not text:
            continue
        data = json.loads(text)
        if isinstance(data, list):
            items.extend(item for item in data if isinstance(item, dict))
        elif isinstance(data, dict):
            items.append(data)
    return items


@pytest.fixture(scope="module")
def synthetic_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("m302_video") / "synthetic_12s.mp4"
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0xCC2222:s=160x90:d=4:r=25",
        "-f", "lavfi", "-i", "color=c=0x22CC22:s=160x90:d=4:r=25",
        "-f", "lavfi", "-i", "color=c=0x2222CC:s=160x90:d=4:r=25",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=12",
        "-filter_complex",
        "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v];"
        "[3:a]volume='if(lt(mod(t,0.5),0.08),1,0.05)':eval=frame[a]",
        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(out),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    return out


def _make_plan(video: Path, db: Path) -> EditPlan:
    store = LessonStore(db)
    seed_builtin_lessons(store)
    return plan_highlight_montage(
        video, target_total_s=6.0, clip_len_s=3.0,
        style="concert_hype", lessons_db=store,
    )


def test_plan_highlight_montage_beat_snapped_and_consulted(
    synthetic_video: Path, tmp_path: Path
) -> None:
    db = tmp_path / "lessons.db"
    store = LessonStore(db)
    seed_builtin_lessons(store)
    plan = plan_highlight_montage(
        synthetic_video, target_total_s=6.0, clip_len_s=3.0,
        style="concert_hype", lessons_db=store,
    )
    assert plan.schema_version == "1.0" and plan.style == "concert_hype"
    assert plan.source_path == str(synthetic_video.resolve())
    assert plan.output_resolution == "1920x1080" and plan.audio_target_lufs == -14.0
    assert plan.lessons_consulted
    assert any("H.265" in item or "FFmpeg" in item for item in plan.lessons_consulted)
    assert 1 <= len(plan.clips) <= 3
    assert plan.total_duration_s == pytest.approx(sum(c.duration_s for c in plan.clips), abs=0.002)
    assert 5.0 <= plan.total_duration_s <= 7.5
    assert [clip.index for clip in plan.clips] == list(range(len(plan.clips)))
    for clip in plan.clips:
        assert 0.0 <= clip.start_s < clip.end_s <= 12.01
        assert clip.duration_s == pytest.approx(clip.end_s - clip.start_s, abs=0.002)
        assert clip.target_lufs == -14.0
        assert re.fullmatch(r"#[0-9a-fA-F]{6}", clip.hex_color)
        assert "beat-snapped" in clip.reason
    for left, right in zip(plan.clips, plan.clips[1:]):
        assert right.start_s >= left.end_s - 1e-6

    from sixthsense_media.audio import analyze_audio

    beats = analyze_audio(synthetic_video).beat_times_s
    assert beats, "synthetic pulse audio should produce beat grid"
    for clip in plan.clips:
        for boundary in (clip.start_s, clip.end_s):
            near_end = boundary >= 11.99
            assert near_end or min(abs(boundary - beat) for beat in beats) <= 0.02


def test_dry_run_and_safety_guards(synthetic_video: Path, tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "lessons.db")
    seed_builtin_lessons(store)
    plan = plan_highlight_montage(
        synthetic_video, target_total_s=6.0, clip_len_s=3.0, lessons_db=store,
    )
    out = tmp_path / "dry_run.mp4"
    before = len(store.list_all())
    result = render_edit_plan(plan, str(out), dry_run=True, lessons_db=store)
    assert result.ok is True and result.size_bytes == 0 and result.error is None
    assert result.duration_s == pytest.approx(plan.total_duration_s, abs=0.01)
    assert not out.exists()
    assert len(store.list_all()) == before

    with pytest.raises(ValueError):
        render_edit_plan(plan, str(synthetic_video), dry_run=True, lessons_db=store)
    with pytest.raises(ValueError):
        render_edit_plan(plan, str(out), dry_run=True, threads=9, lessons_db=store)
    import sixthsense_media.orchestrator as orch_mod

    protected_dir = tmp_path / "protected_masters"
    protected_dir.mkdir(parents=True, exist_ok=True)
    old_root = orch_mod.PROTECTED_MEDIA_ROOT
    orch_mod.PROTECTED_MEDIA_ROOT = protected_dir
    try:
        with pytest.raises(PermissionError):
            render_edit_plan(plan, str(protected_dir / "must_not_write.mp4"), dry_run=True, lessons_db=store)
    finally:
        orch_mod.PROTECTED_MEDIA_ROOT = old_root


def test_render_success_ffprobe_and_lesson_writeback(synthetic_video: Path, tmp_path: Path) -> None:
    db = tmp_path / "lessons.db"
    store = LessonStore(db)
    seed_builtin_lessons(store)
    plan = plan_highlight_montage(
        synthetic_video, target_total_s=6.0, clip_len_s=3.0, lessons_db=store,
    )
    out = tmp_path / "montage_6s.mp4"
    result = render_edit_plan(plan, str(out), dry_run=False, loudnorm=True, threads=4, lessons_db=store)
    assert result.ok is True, result.error
    assert isinstance(result, RenderResult)
    assert out.is_file() and result.size_bytes == out.stat().st_size and result.size_bytes > 0
    assert result.video_codec == "h264" and result.audio_codec == "aac"
    assert result.duration_s == pytest.approx(plan.total_duration_s, abs=1.0)
    assert result.lesson_recorded_id is not None

    probe = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(out)],
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
    )
    info = json.loads(probe.stdout)
    streams = info["streams"]
    video = next(s for s in streams if s["codec_type"] == "video")
    audio = next(s for s in streams if s["codec_type"] == "audio")
    assert video["codec_name"] == "h264" and (video["width"], video["height"]) == (1920, 1080)
    assert audio["codec_name"] == "aac" and audio["sample_rate"] == "48000" and audio["channels"] == 2
    assert float(info["format"]["duration"]) == pytest.approx(result.duration_s, abs=0.1)

    saved = LessonStore(db)
    recorded = next(item for item in saved.list_all() if item.id == result.lesson_recorded_id)
    assert recorded.outcome == "success" and recorded.app == "ffmpeg"
    joined = " ".join(recorded.steps) + " " + recorded.summary
    assert "threads=4" in joined and "loudnorm=True" in joined and "1920x1080" in joined
    assert recorded.id is not None and saved.search("montage success", outcome="success")


def test_render_failure_records_failure_lesson(synthetic_video: Path, tmp_path: Path) -> None:
    db = tmp_path / "lessons.db"
    store = LessonStore(db)
    seed_builtin_lessons(store)
    plan = plan_highlight_montage(
        synthetic_video, target_total_s=6.0, clip_len_s=3.0, lessons_db=store,
    )
    bad_plan = plan.model_copy(update={"source_path": str(tmp_path / "missing_source.mp4")})
    out = tmp_path / "should_fail.mp4"
    result = render_edit_plan(bad_plan, str(out), dry_run=False, threads=4, lessons_db=store)
    assert result.ok is False and result.error
    assert result.lesson_recorded_id is not None
    assert not out.exists()
    saved = LessonStore(db)
    failed = next(item for item in saved.list_all() if item.id == result.lesson_recorded_id)
    assert failed.outcome == "failure"
    assert "source media not found" in (failed.summary + " " + failed.pitfall)
    assert saved.search("", outcome="failure")


def test_mcp_v2_edit_and_learn_tools(
    synthetic_video: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SIXTHSENSE_LESSONS_DB", str(tmp_path / "mcp_lessons.db"))
    monkeypatch.setenv("SIXTHSENSE_STATE_DIR", str(tmp_path / "state"))

    async def run() -> None:
        async with create_connected_server_and_client_session(build_server()) as client:
            tools = (await client.list_tools()).tools
            names = {tool.name for tool in tools}
            assert len(tools) == 19
            assert names == set(TOOL_NAMES)

            rec = await client.call_tool(
                "sixthsense_record_lesson",
                {"app": "ffmpeg", "task_type": "encoding", "outcome": "success",
                 "summary": "MCP lesson roundtrip test", "steps": ["step a"], "tags": ["mcp"]},
            )
            assert not rec.isError, _error_text(rec)
            saved = json.loads(rec.content[0].text)
            assert saved["app"] == "ffmpeg" and saved["summary"] == "MCP lesson roundtrip test"

            searched = await client.call_tool("sixthsense_search_lessons", {"query": "MCP roundtrip", "limit": 5})
            assert not searched.isError, _error_text(searched)
            found = _parse_lessons_result(searched)
            assert any(item["summary"] == "MCP lesson roundtrip test" for item in found)

            planned = await client.call_tool(
                "sixthsense_plan_edit",
                {"path": str(synthetic_video), "target_total_s": 3.0, "style": "concert_hype"},
            )
            assert not planned.isError, _error_text(planned)
            plan_data = json.loads(planned.content[0].text)
            assert EditPlan.model_validate(plan_data).clips

            out = tmp_path / "mcp_dry.mp4"
            rendered = await client.call_tool(
                "sixthsense_render_plan",
                {"plan_json": json.dumps(plan_data), "output_path": str(out), "dry_run": True},
            )
            assert not rendered.isError, _error_text(rendered)
            render_data = json.loads(rendered.content[0].text)
            assert render_data["ok"] is True and render_data["size_bytes"] == 0
            assert not out.exists()

    asyncio.run(run())