"""Synthetic tests for M2-02 visual perception and AV timeline pipeline."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from sixthsense_media import (
    AVTimelineReport,
    analyze_media,
    analyze_visual,
    compute_motion_curve,
    detect_scene_cuts,
    extract_segment_palettes,
    probe_video_meta,
    sample_frames_rgb,
    save_contact_sheet,
)

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = shutil.which("ffmpeg") or ""
FFMPEG_BIN_DIR = str(Path(FFMPEG).parent)


@pytest.fixture(scope="module")
def rgb_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("m202_video") / "rgb_audio.mp4"
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0xFF0000:s=160x90:d=2:r=25",
        "-f", "lavfi", "-i", "color=c=0x00FF00:s=160x90:d=2:r=25",
        "-f", "lavfi", "-i", "color=c=0x0000FF:s=160x90:d=2:r=25",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=6",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map", "[v]", "-map", "3:a", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(out),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    return out


def _all_finite(obj: object) -> bool:
    if isinstance(obj, float):
        return math.isfinite(obj)
    if isinstance(obj, dict):
        return all(_all_finite(v) for v in obj.values())
    if isinstance(obj, list):
        return all(_all_finite(v) for v in obj)
    return True


def test_probe_and_scene_cuts(rgb_video: Path, tmp_path: Path) -> None:
    meta = probe_video_meta(rgb_video)
    assert (meta.width, meta.height) == (160, 90)
    assert abs(meta.fps - 25.0) < 0.01 and meta["codec"] == "h264"
    assert abs(meta.duration_s - 6.0) < 0.1
    cuts = detect_scene_cuts(rgb_video, threshold=0.35)
    times = [c.time_s for c in cuts]
    assert len(cuts) == 2, cuts
    assert abs(times[0] - 2.0) <= 0.25 and abs(times[1] - 4.0) <= 0.25
    assert all(0.35 <= c.score <= 1.0 for c in cuts)

    audio_only = tmp_path / "tone.wav"
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", str(audio_only)],
        check=True, capture_output=True, timeout=30,
    )
    with pytest.raises(ValueError, match="视频"):
        probe_video_meta(audio_only)
    with pytest.raises(FileNotFoundError):
        probe_video_meta(tmp_path / "missing.mp4")


def test_palettes_and_black_white_filtering(rgb_video: Path) -> None:
    frames = sample_frames_rgb(rgb_video, fps=1.0, width=64)
    assert frames.shape == (6, 36, 64, 3) and frames.dtype == np.uint8
    palettes = extract_segment_palettes(frames, 1.0, [(0, 2), (2, 4), (4, 6)])
    assert len(palettes) == 3
    assert abs((palettes[0].hue_deg or 0.0) - 0.0) < 15.0
    assert abs((palettes[1].hue_deg or 0.0) - 120.0) < 15.0
    assert abs((palettes[2].hue_deg or 0.0) - 240.0) < 15.0
    for p in palettes:
        assert not p.is_monochrome and p.saturation > 0.8 and p.valid_ratio > 0.95
        assert p.hex_color.startswith("#") and len(p.hex_color) == 7
    assert palettes[0].rgb[0] > palettes[0].rgb[1] + 100
    assert palettes[1].rgb[1] > palettes[1].rgb[0] + 100
    assert palettes[2].rgb[2] > palettes[2].rgb[0] + 100

    black = np.zeros((24, 32, 3), dtype=np.uint8)
    white = np.full((24, 32, 3), 255, dtype=np.uint8)
    red = np.zeros((24, 32, 3), dtype=np.uint8)
    red[:, :, 0] = 255
    gray = np.full((24, 32, 3), 128, dtype=np.uint8)
    stack = np.stack([black, white, red, gray])
    pal = extract_segment_palettes(stack, 1.0, [(0, 2), (2, 3), (3, 4), (0, 3)])
    assert pal[0].valid_ratio == 0.0 and pal[0].is_monochrome and pal[0].hue_deg is None
    assert pal[1].is_monochrome is False and abs((pal[1].hue_deg or 0.0) - 0.0) < 5.0
    assert pal[1].valid_ratio == 1.0 and pal[1].rgb == [255, 0, 0]
    assert pal[2].is_monochrome and pal[2].valid_ratio == 1.0 and pal[2].saturation == 0.0
    assert abs(pal[3].valid_ratio - 1.0 / 3.0) < 0.02 and pal[3].is_monochrome is False


def test_motion_curve_high_at_cuts(rgb_video: Path) -> None:
    frames = sample_frames_rgb(rgb_video, fps=2.0, width=64)
    motion = compute_motion_curve(frames, 2.0)
    assert len(motion) == len(frames)
    by_time = {round(p.time_s, 2): p.score for p in motion}
    cut1 = max(p.score for p in motion if abs(p.time_s - 2.0) <= 0.26)
    cut2 = max(p.score for p in motion if abs(p.time_s - 4.0) <= 0.26)
    static = max(p.score for p in motion if abs(p.time_s - 1.0) <= 0.01 or abs(p.time_s - 3.0) <= 0.01)
    assert cut1 > 0.3 and cut2 > 0.3 and static < 0.02
    assert cut1 > static * 10 and cut2 > static * 10
    assert 1.0 in by_time and 2.0 in by_time


def test_contact_sheet_png(rgb_video: Path, tmp_path: Path) -> None:
    items, sheet = save_contact_sheet(rgb_video, [0.5, 2.5, 4.5], tmp_path / "sheet", cols=2, tile_w=160)
    assert len(items) == 3 and all(Path(item.path).is_file() for item in items)
    sheet_path = Path(sheet)
    assert sheet_path.name == "contact_sheet.png" and sheet_path.is_file()
    assert sheet_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    with Image.open(sheet_path) as im:
        assert im.format == "PNG" and im.width > 160 and im.height > 80


def test_analyze_visual_and_media_slice_and_cli(rgb_video: Path, tmp_path: Path) -> None:
    visual = analyze_visual(rgb_video, max_keyframes=4)
    assert visual.width == 160 and visual.height == 90
    assert len(visual.scene_cuts) == 2 and len(visual.palettes) == 3
    assert len(visual.motion_curve) == 6 and visual.keyframes == [] and visual.contact_sheet_path is None

    report = analyze_media(rgb_video, sheet_dir=tmp_path / "av_sheet")
    assert isinstance(report, AVTimelineReport) and report.schema_version == "1.0"
    assert len(report.segments) >= 3
    assert [s.index for s in report.segments] == list(range(len(report.segments)))
    assert report.visual.contact_sheet_path and Path(report.visual.contact_sheet_path).is_file()
    assert report.visual.keyframes and len(report.visual.keyframes) <= 8
    for seg in report.segments:
        assert 0.0 <= seg.start_s < seg.end_s <= 6.05
        assert seg.duration_s == round(seg.end_s - seg.start_s, 3) or abs(seg.duration_s - (seg.end_s - seg.start_s)) < 0.01
        assert seg.mean_rms_db is not None and seg.motion_mean is not None
        assert seg.hex_color.startswith("#") and len(seg.hex_color) == 7
    payload = report.model_dump(mode="json")
    assert _all_finite(payload)
    assert AVTimelineReport.model_validate_json(report.model_dump_json()).schema_version == "1.0"

    sliced = analyze_media(rgb_video, start_s=2.0, duration_s=4.0)
    assert abs(sliced.visual.start_s - 2.0) < 1e-6 and abs(sliced.visual.duration_s - 4.0) < 0.1
    assert abs(sliced.audio.meta.duration_s - 4.0) < 0.1
    assert sliced.visual.scene_cuts and all(2.0 <= c.time_s <= 6.05 for c in sliced.visual.scene_cuts)
    assert sliced.visual.palettes and all(p.start_s >= 2.0 - 1e-6 and p.end_s <= 6.05 for p in sliced.visual.palettes)
    assert sliced.segments and all(2.0 - 1e-6 <= s.start_s < s.end_s <= 6.05 for s in sliced.segments)
    assert _all_finite(sliced.model_dump(mode="json"))

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PATH"] = FFMPEG_BIN_DIR + os.pathsep + env.get("PATH", "")
    out = tmp_path / "av.json"
    cli = subprocess.run(
        [sys.executable, "-m", "sixthsense_media.pipeline", "analyze", str(rgb_video),
         "--start", "2", "--duration", "4", "--sheet-dir", str(tmp_path / "cli_sheet"), "--out", str(out)],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    assert cli.returncode == 0, cli.stderr
    assert "音视频联合时间线摘要" in cli.stdout and out.is_file()
    parsed = json.loads(out.read_text(encoding="utf-8"))
    assert _all_finite(parsed)
    AVTimelineReport.model_validate(parsed)
    assert (tmp_path / "cli_sheet" / "contact_sheet.png").is_file()