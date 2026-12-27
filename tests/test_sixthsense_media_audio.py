"""Local synthetic tests for the M2-01 auditory perception engine."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from sixthsense_media import AudioReport, analyze_audio, analyze_pcm, format_summary
from sixthsense_media.audio import decode_mono_pcm, detect_silences, probe_audio_meta

ROOT = Path(__file__).resolve().parents[1]
SR = 16000


def _write_wav(path: Path, samples: np.ndarray, sr: int = SR) -> Path:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sr)
        wav.writeframes(pcm.tobytes())
    return path


def _rhythm_signal(duration_s: float = 12.0) -> tuple[np.ndarray, float, float]:
    """120 BPM percussive pulses, background noise, a zero gap [6.0, 6.8] and boosted ending."""
    n = int(duration_s * SR)
    rng = np.random.default_rng(20261224)
    x = rng.normal(0.0, 0.03, n).astype(np.float64)
    for k in range(int(duration_s / 0.5)):
        beat = 0.25 + 0.5 * k
        if 5.9 <= beat < 7.0:
            continue
        amp = 0.95 if beat >= 8.5 else 0.35
        length = int(0.09 * SR)
        t = np.arange(length, dtype=np.float64) / SR
        tone = np.exp(-t * 35.0) * (
            0.7 * np.sin(2.0 * np.pi * 150.0 * t) + 0.35 * np.sin(2.0 * np.pi * 700.0 * t)
        )
        click = rng.normal(0.0, 1.0, length) * np.exp(-t * 65.0) * 0.35
        pulse = amp * (0.65 * tone + click)
        start = int(beat * SR)
        end = min(n, start + length)
        x[start:end] += pulse[: end - start]
    x[int(6.0 * SR) : int(6.8 * SR)] = 0.0
    return x.astype(np.float32), 6.0, 6.8


def test_rhythm_signal_bpm_silence_noise_floor_and_highlights(tmp_path: Path) -> None:
    samples, gap_start, gap_end = _rhythm_signal(12.0)
    wav = _write_wav(tmp_path / "rhythm.wav", samples)
    report = analyze_audio(wav, noise_db=-35.0, min_silence_s=0.4)
    assert abs(report.bpm - 120.0) <= 3.0, f"bpm={report.bpm}"
    assert report.bpm_confidence > 0.2, report.bpm_confidence
    assert report.silences, "silence interval in the zero gap was not detected"
    nearest = min(
        report.silences,
        key=lambda s: abs(s.start_s - gap_start) + abs(s.end_s - gap_end),
    )
    assert abs(nearest.start_s - gap_start) <= 0.15, nearest
    assert abs(nearest.end_s - gap_end) <= 0.15, nearest
    assert -42.0 <= report.noise_floor_dbfs <= -23.0, report.noise_floor_dbfs
    assert report.highlights, "highlights should not be empty"
    high_energy = (8.5, 11.5)
    assert any(
        max(0.0, min(h.end_s, high_energy[1]) - max(h.start_s, high_energy[0])) >= 1.0
        for h in report.highlights
    ), report.highlights
    assert report.highlights[0].peak_score > 0.0


def test_low_and_high_sine_band_energy_dominance() -> None:
    t = np.arange(SR * 3, dtype=np.float64) / SR
    low = analyze_pcm((0.3 * np.sin(2 * np.pi * 80.0 * t)).astype(np.float32), SR)
    assert low.band_energy.sub_bass_ratio > 0.80, low.band_energy
    assert low.band_energy.high_mid_ratio < 0.10, low.band_energy
    assert "低频" in low.band_energy.summary_hint

    high = analyze_pcm((0.3 * np.sin(2 * np.pi * 4000.0 * t)).astype(np.float32), SR)
    assert high.band_energy.high_mid_ratio > 0.80, high.band_energy
    assert high.band_energy.sub_bass_ratio < 0.10, high.band_energy
    assert "高频" in high.band_energy.summary_hint

    silence = analyze_pcm(np.zeros(SR, dtype=np.float32), SR)
    assert silence.noise_floor_dbfs == -120.0
    assert silence.highlights and silence.band_energy.sub_bass_ratio == 0.0


def test_ffmpeg_wav_end_to_end_cli_and_no_audio_stream(tmp_path: Path) -> None:
    sine = tmp_path / "sine.wav"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", "sine=frequency=440:sample_rate=16000:duration=4", "-af", "volume=0.3", "-ac", "1", str(sine),
        ],
        check=True,
    )
    silent = tmp_path / "silent.wav"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", "anullsrc=r=16000:cl=mono", "-t", "4", str(silent),
        ],
        check=True,
    )
    report = analyze_audio(sine)
    assert isinstance(report, AudioReport)
    assert report.schema_version == "1.0"
    assert abs(report.meta.duration_s - 4.0) < 0.05
    assert (report.meta.sample_rate, report.meta.channels) == (16000, 1)
    restored = AudioReport.model_validate_json(report.model_dump_json())
    assert restored.meta.path == str(sine)
    for value in (report.loudness.integrated_lufs, report.loudness.true_peak_dbtp, report.noise_floor_dbfs, report.bpm):
        assert math.isfinite(value)
    assert "LUFS" in format_summary(report) and "BPM" in format_summary(report)

    quiet = analyze_audio(silent)
    assert quiet.noise_floor_dbfs == -120.0
    assert math.isfinite(quiet.loudness.integrated_lufs)

    out = tmp_path / "report.json"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    cli = subprocess.run(
        [sys.executable, "-m", "sixthsense_media.audio", "analyze", str(sine), "--out", str(out)],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert cli.returncode == 0, cli.stderr
    assert "媒体听觉感知摘要" in cli.stdout
    payload = json.loads(out.read_text(encoding="utf-8"))
    parsed = AudioReport.model_validate(payload)
    assert parsed.schema_version == "1.0" and parsed.meta.sample_rate == 16000

    video = tmp_path / "video_only.mp4"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", "color=c=black:s=64x64:d=1", "-c:v", "mpeg4", "-an", str(video),
        ],
        check=True,
    )
    with pytest.raises(ValueError, match="音频"):
        analyze_audio(video)
    with pytest.raises(ValueError, match="音频"):
        probe_audio_meta(video)
    with pytest.raises(FileNotFoundError):
        analyze_audio(tmp_path / "missing.wav")


def test_slice_offsets_are_applied_to_beats_silences_and_highlights(tmp_path: Path) -> None:
    samples, _, _ = _rhythm_signal(8.0)
    # Zero gap in the 8 s source at [3.2, 4.0]; slice starts at 2 s.
    samples[int(3.2 * SR) : int(4.0 * SR)] = 0.0
    wav = _write_wav(tmp_path / "slice.wav", samples)
    start = 2.0
    report = analyze_audio(wav, start_s=start, duration_s=4.0, noise_db=-35.0, min_silence_s=0.4)
    assert abs(report.meta.duration_s - 4.0) < 0.05
    assert abs(report.bpm - 120.0) <= 4.0, report.bpm
    assert report.silences, "sliced silence missing"
    nearest = min(report.silences, key=lambda s: abs(s.start_s - 3.2) + abs(s.end_s - 4.0))
    assert abs(nearest.start_s - 3.2) <= 0.2, nearest
    assert abs(nearest.end_s - 4.0) <= 0.2, nearest
    assert report.beat_times_s and all(start <= t <= start + 4.05 for t in report.beat_times_s)
    assert report.onsets_s and all(start <= t <= start + 4.05 for t in report.onsets_s)
    assert report.highlights
    for h in report.highlights:
        assert start - 1e-6 <= h.start_s < h.end_s <= start + 4.05, h
    # Direct PCM analysis honours start_offset_s too.
    pcm = np.asarray(samples[: int(4.0 * SR)], dtype=np.float32)
    features = analyze_pcm(pcm, SR, start_offset_s=10.0)
    assert features.beat_times_s and all(t >= 10.0 for t in features.beat_times_s)
    assert features.onsets_s and all(t >= 10.0 for t in features.onsets_s)
    assert features.highlights and all(h.start_s >= 10.0 for h in features.highlights)
    assert detect_silences(wav, noise_db=-35.0, start_s=start, duration_s=4.0)
    decoded = decode_mono_pcm(wav, sample_rate=8000, start_s=start, duration_s=4.0)
    assert abs(decoded.size - 4 * 8000) < 800