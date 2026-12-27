"""SixthSense media perception primitives (local, CPU-only)."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from sixthsense_media.models import (
    AudioReport,
    AVSegment,
    AVTimelineReport,
    BandEnergy,
    EditClip,
    EditPlan,
    HighlightWindow,
    KeyframeItem,
    LoudnessMetrics,
    MediaMeta,
    MotionPoint,
    PcmFeatures,
    RenderResult,
    SceneCut,
    SegmentPalette,
    SilenceInterval,
    TranscriptReport,
    TranscriptSegment,
    VideoMeta,
    VisualReport,
    VocalCuePoint,
    WordTiming,
)

if TYPE_CHECKING:
    from sixthsense_media.audio import (
        analyze_audio,
        analyze_pcm,
        decode_mono_pcm,
        detect_silences,
        format_summary,
        measure_loudness,
        probe_audio_meta,
    )
    from sixthsense_media.pipeline import analyze_media
    from sixthsense_media.transcribe import extract_vocal_cues, transcribe_media, unload_whisper_model
    from sixthsense_media.visual import (
        analyze_visual,
        compute_motion_curve,
        detect_scene_cuts,
        extract_segment_palettes,
        probe_video_meta,
        sample_frames_rgb,
        save_contact_sheet,
    )

_LAZY_EXPORTS = {
    "analyze_audio": "sixthsense_media.audio",
    "analyze_pcm": "sixthsense_media.audio",
    "decode_mono_pcm": "sixthsense_media.audio",
    "detect_silences": "sixthsense_media.audio",
    "format_summary": "sixthsense_media.audio",
    "measure_loudness": "sixthsense_media.audio",
    "probe_audio_meta": "sixthsense_media.audio",
    "analyze_media": "sixthsense_media.pipeline",
    "extract_vocal_cues": "sixthsense_media.transcribe",
    "transcribe_media": "sixthsense_media.transcribe",
    "unload_whisper_model": "sixthsense_media.transcribe",
    "analyze_visual": "sixthsense_media.visual",
    "compute_motion_curve": "sixthsense_media.visual",
    "detect_scene_cuts": "sixthsense_media.visual",
    "extract_segment_palettes": "sixthsense_media.visual",
    "probe_video_meta": "sixthsense_media.visual",
    "sample_frames_rgb": "sixthsense_media.visual",
    "save_contact_sheet": "sixthsense_media.visual",
}

__all__ = [
    "AudioReport", "AVSegment", "AVTimelineReport", "BandEnergy", "EditClip", "EditPlan",
    "HighlightWindow", "KeyframeItem", "LoudnessMetrics", "MediaMeta", "MotionPoint", "PcmFeatures",
    "RenderResult", "SceneCut", "SegmentPalette", "SilenceInterval",
    "TranscriptReport", "TranscriptSegment", "VideoMeta", "VisualReport", "VocalCuePoint", "WordTiming",
    "analyze_audio", "analyze_media", "analyze_pcm", "analyze_visual",
    "compute_motion_curve", "decode_mono_pcm", "detect_scene_cuts", "detect_silences",
    "extract_segment_palettes", "extract_vocal_cues", "format_summary", "measure_loudness",
    "probe_audio_meta", "probe_video_meta", "sample_frames_rgb", "save_contact_sheet",
    "transcribe_media", "unload_whisper_model",
]


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is not None:
        return getattr(import_module(module_name), name)
    raise AttributeError(f"module 'sixthsense_media' has no attribute {name!r}")