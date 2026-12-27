"""Tests for local faster-whisper transcription and vocal/lyric cue extraction."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from sixthsense_media.models import TranscriptReport, TranscriptSegment
from sixthsense_media.transcribe import extract_vocal_cues, transcribe_media
from sixthsense_mcp.server import build_server


def test_extract_vocal_cues_detects_breath_gaps_chorus_and_keyword() -> None:
    segs = [
        TranscriptSegment(index=0, start_s=10.0, end_s=12.5, text="梦里的星光在闪烁"),
        TranscriptSegment(index=1, start_s=14.0, end_s=16.2, text="夜风吹过窗前"),
        TranscriptSegment(index=2, start_s=16.5, end_s=19.0, text="梦里的星光在闪烁！"),
    ]
    cues = extract_vocal_cues(segs, min_breath_gap_s=0.8, keyword="星光")
    kinds = [c.kind for c in cues]
    assert kinds.count("phrase_start") == 3
    assert kinds.count("breath_gap") == 1
    assert kinds.count("chorus_candidate") == 2
    assert kinds.count("keyword_hit") == 2
    gap = next(c for c in cues if c.kind == "breath_gap")
    assert gap.time_s == pytest.approx(12.5)
    assert gap.duration_s == pytest.approx(1.5)


def test_transcribe_media_offsets_timestamps_and_falls_back_on_cuda_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_wav = tmp_path / "song.wav"
    fake_wav.write_bytes(b"RIFF0000WAVE")

    monkeypatch.setattr(
        "sixthsense_media.transcribe._decode_f32_16k",
        lambda p, s, d: np.zeros(16000 * 5, dtype=np.float32),
    )

    class _FailingCudaModel:
        def transcribe(self, *args: Any, **kwargs: Any):
            raise RuntimeError("Library cublas64_12.dll is not found")

    class _FakeCpuModel:
        def transcribe(self, pcm: np.ndarray, **kwargs: Any):
            w1 = SimpleNamespace(word="你好", start=0.2, end=0.8, probability=0.95)
            w2 = SimpleNamespace(word="世界", start=0.9, end=1.4, probability=0.92)
            s1 = SimpleNamespace(start=0.2, end=1.4, text="你好世界", avg_logprob=-0.25, no_speech_prob=0.02, words=[w1, w2])
            s2 = SimpleNamespace(start=2.8, end=4.0, text="你好世界", avg_logprob=-0.20, no_speech_prob=0.01, words=[])
            info = SimpleNamespace(language="zh", language_probability=0.99)
            return iter([s1, s2]), info

    def _fake_load(model_size: str, device: str, compute_type: str):
        if device == "auto":
            return _FailingCudaModel(), "cuda", "int8_float16"
        return _FakeCpuModel(), "cpu", "int8"

    monkeypatch.setattr("sixthsense_media.transcribe._load_whisper_model", _fake_load)

    report = transcribe_media(
        fake_wav,
        start_s=20.0,
        duration_s=5.0,
        model="small",
        device="auto",
        word_timestamps=True,
        keyword="世界",
    )
    assert report.device == "cpu"
    assert report.compute_type == "int8"
    assert report.language == "zh"
    assert len(report.segments) == 2
    assert report.segments[0].start_s == pytest.approx(20.2)
    assert report.segments[0].words[1].end_s == pytest.approx(21.4)
    assert any(c.kind == "breath_gap" and c.time_s == pytest.approx(21.4) for c in report.cue_points)
    assert any(c.kind == "chorus_candidate" for c in report.cue_points)
    assert any(c.kind == "keyword_hit" for c in report.cue_points)


def test_transcribe_media_mcp_tool_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_wav = tmp_path / "vocals.wav"
    fake_wav.write_bytes(b"RIFF0000WAVE")
    monkeypatch.setenv("SIXTHSENSE_STATE_DIR", str(tmp_path))

    mock_report = TranscriptReport(
        path=str(fake_wav),
        start_s=0.0,
        duration_s=3.0,
        model="small",
        device="cpu",
        compute_type="int8",
        language="zh",
        language_probability=0.98,
        full_text="测试歌词",
        segments=[TranscriptSegment(index=0, start_s=0.5, end_s=2.0, text="测试歌词")],
        cue_points=[],
        elapsed_s=0.12,
    )
    monkeypatch.setattr("sixthsense_media.mcp_tools.transcribe_media", lambda *a, **k: mock_report)

    async def run() -> dict[str, Any]:
        async with create_connected_server_and_client_session(build_server()) as client:
            res = await client.call_tool(
                "sixthsense_transcribe_media",
                {"path": str(fake_wav), "model": "small", "keyword": "歌词"},
            )
            assert not res.isError
            return json.loads(res.content[0].text)

    data = asyncio.run(run())
    validated = TranscriptReport.model_validate(data)
    assert validated.full_text == "测试歌词"
    assert validated.language == "zh"
