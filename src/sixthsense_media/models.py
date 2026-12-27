"""Strongly typed schemas for SixthSense media perception reports."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MediaMeta(_StrictModel):
    """Basic container/stream metadata from ffprobe."""

    path: str
    duration_s: float = Field(ge=0.0)
    sample_rate: int = Field(ge=0)
    channels: int = Field(ge=0)
    codec: str
    bit_rate: int = Field(default=0, ge=0)


class LoudnessMetrics(_StrictModel):
    """EBU R128 / true-peak loudness measurement."""

    integrated_lufs: float
    true_peak_dbtp: float
    lra_lu: float = Field(ge=0.0)
    # One value per second (or fixed stride), capped to keep JSON compact.
    short_term_curve: list[float] = Field(default_factory=list, max_length=120)


class SilenceInterval(_StrictModel):
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    duration_s: float = Field(ge=0.0)


class BandEnergy(_StrictModel):
    """Average spectral power distribution across five musical bands."""

    sub_bass_ratio: float = Field(ge=0.0, le=1.0)  # 20-120 Hz
    low_mid_ratio: float = Field(ge=0.0, le=1.0)  # 120-500 Hz
    mid_ratio: float = Field(ge=0.0, le=1.0)  # 500-2500 Hz
    high_mid_ratio: float = Field(ge=0.0, le=1.0)  # 2500-6000 Hz
    air_ratio: float = Field(ge=0.0, le=1.0)  # 6000-8000 Hz
    summary_hint: str


class HighlightWindow(_StrictModel):
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    mean_rms_db: float
    peak_score: float = Field(ge=0.0, le=1.0)


class PcmFeatures(_StrictModel):
    """PCM-only features returned by analyze_pcm before container merging."""

    noise_floor_dbfs: float
    band_energy: BandEnergy
    bpm: float = Field(ge=0.0)
    bpm_confidence: float = Field(ge=0.0, le=1.0)
    beat_times_s: list[float] = Field(default_factory=list)
    onsets_s: list[float] = Field(default_factory=list)
    highlights: list[HighlightWindow] = Field(default_factory=list)


class AudioReport(_StrictModel):
    """Complete auditory perception report for one audio/video span."""

    schema_version: Literal["1.0"] = "1.0"
    meta: MediaMeta
    loudness: LoudnessMetrics
    noise_floor_dbfs: float
    silences: list[SilenceInterval] = Field(default_factory=list)
    band_energy: BandEnergy
    bpm: float = Field(ge=0.0)
    bpm_confidence: float = Field(ge=0.0, le=1.0)
    beat_times_s: list[float] = Field(default_factory=list)
    onsets_s: list[float] = Field(default_factory=list)
    highlights: list[HighlightWindow] = Field(default_factory=list)
    elapsed_s: float = Field(ge=0.0)


class VideoMeta(_StrictModel):
    """Basic video stream metadata from ffprobe."""

    path: str
    duration_s: float = Field(ge=0.0)
    width: int = Field(ge=0)
    height: int = Field(ge=0)
    fps: float = Field(ge=0.0)
    codec: str
    bit_rate: int = Field(default=0, ge=0)

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


class SceneCut(_StrictModel):
    time_s: float = Field(ge=0.0)
    score: float = Field(ge=0.0, le=1.0)


class MotionPoint(_StrictModel):
    time_s: float = Field(ge=0.0)
    score: float = Field(ge=0.0, le=1.0)


class SegmentPalette(_StrictModel):
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    hex_color: str
    rgb: list[int]
    hue_deg: float | None = Field(default=None, ge=0.0, le=360.0)
    saturation: float = Field(ge=0.0, le=1.0)
    valid_ratio: float = Field(ge=0.0, le=1.0)
    is_monochrome: bool


class KeyframeItem(_StrictModel):
    time_s: float = Field(ge=0.0)
    path: str


class VisualReport(_StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    path: str
    start_s: float = Field(ge=0.0)
    duration_s: float = Field(ge=0.0)
    width: int = Field(ge=0)
    height: int = Field(ge=0)
    fps: float = Field(ge=0.0)
    codec: str
    scene_cuts: list[SceneCut] = Field(default_factory=list)
    motion_curve: list[MotionPoint] = Field(default_factory=list)
    palettes: list[SegmentPalette] = Field(default_factory=list)
    keyframes: list[KeyframeItem] = Field(default_factory=list)
    contact_sheet_path: str | None = None
    elapsed_s: float = Field(ge=0.0)


class AVSegment(_StrictModel):
    index: int = Field(ge=0)
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    duration_s: float = Field(ge=0.0)
    mean_rms_db: float | None = None
    motion_mean: float | None = None
    hex_color: str
    scene_cut_count: int = Field(ge=0)
    is_highlight: bool
    is_silence: bool


class AVTimelineReport(_StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    audio: AudioReport
    visual: VisualReport
    segments: list[AVSegment] = Field(default_factory=list)
    elapsed_s: float = Field(ge=0.0)


class EditClip(_StrictModel):
    index: int = Field(ge=0)
    start_s: float = Field(ge=0.0)
    end_s: float = Field(gt=0.0)
    duration_s: float = Field(gt=0.0)
    reason: str
    hex_color: str
    target_lufs: float = -14.0


class EditPlan(_StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    source_path: str
    style: str
    total_duration_s: float = Field(ge=0.0)
    clips: list[EditClip]
    lessons_consulted: list[str] = Field(default_factory=list)
    audio_target_lufs: float = -14.0
    output_resolution: str = "1920x1080"


class RenderResult(_StrictModel):
    ok: bool
    output_path: str
    duration_s: float = Field(ge=0.0)
    size_bytes: int = Field(ge=0)
    video_codec: str
    audio_codec: str
    lesson_recorded_id: int | None = None
    elapsed_s: float = Field(ge=0.0)
    error: str | None = None


class WordTiming(_StrictModel):
    word: str
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    probability: float = Field(default=0.0, ge=0.0, le=1.0)


class TranscriptSegment(_StrictModel):
    index: int = Field(ge=0)
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    text: str
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    words: list[WordTiming] = Field(default_factory=list)


class VocalCuePoint(_StrictModel):
    time_s: float = Field(ge=0.0)
    kind: Literal["phrase_start", "phrase_end", "breath_gap", "chorus_candidate", "keyword_hit"]
    text: str
    duration_s: float = Field(default=0.0, ge=0.0)
    score: float = Field(default=0.0, ge=0.0, le=1.0)


class TranscriptReport(_StrictModel):
    """Local Whisper speech & lyric transcription with edit cue points."""

    schema_version: Literal["1.0"] = "1.0"
    path: str
    start_s: float = Field(ge=0.0)
    duration_s: float = Field(ge=0.0)
    model: str
    device: str
    compute_type: str
    language: str
    language_probability: float = Field(default=0.0, ge=0.0, le=1.0)
    full_text: str
    segments: list[TranscriptSegment] = Field(default_factory=list)
    cue_points: list[VocalCuePoint] = Field(default_factory=list)
    elapsed_s: float = Field(ge=0.0)
