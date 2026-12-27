"""Tests for SixthSense v2 unified video_studio engine."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from sixthsense_media.video_studio import probe_media, run_video_studio, trim_media

FFMPEG = shutil.which("ffmpeg") or ""


@pytest.fixture(scope="module")
def sample_mp4(tmp_path_factory: pytest.TempPathFactory) -> Path:
    p = tmp_path_factory.mktemp("v2_studio") / "sample.mp4"
    subprocess.run(
        [
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x112233:s=320x180:d=3:r=30",
            "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=48000:duration=3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(p),
        ],
        check=True, capture_output=True, timeout=60,
    )
    return p


def test_video_studio_probe_trim_and_sensitive_path_guard(sample_mp4: Path, tmp_path: Path) -> None:
    p_res = probe_media(str(sample_mp4))
    assert p_res["ok"] is True
    assert p_res["width"] == 320 and p_res["height"] == 180
    assert p_res["duration_sec"] == pytest.approx(3.0, abs=0.2)

    trimmed = tmp_path / "cut.mp4"
    t_res = trim_media(str(sample_mp4), start_sec=0.5, duration_sec=1.5, output_path=str(trimmed), stream_copy=True)
    assert t_res["ok"] is True and trimmed.is_file()

    # Sensitive path refused
    bad = run_video_studio("probe", input_path=r"C:\Windows\System32\drivers\etc\hosts")
    assert bad["ok"] is False and bad.get("blocked_sensitive") is True

    # Offline Resolve bridge fails clearly with hint
    r_stat = run_video_studio("resolve_status")
    assert "ok" in r_stat
    if not r_stat["ok"]:
        assert "CursorBridge" in str(r_stat.get("error", ""))
