"""Local Whisper speech & lyric perception for SixthSense v2.1 (faster-whisper).

Decodes any local audio/video span via ffmpeg (<=4 threads, 16 kHz mono float32 pipe,
zero temp files on disk) and runs local CTranslate2 faster-whisper with automatic
CUDA -> CPU int8 fallback to stay well within the RTX 4060 8 GB VRAM budget.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

from sixthsense_media.audio import THREADS, _require_file, _round, _run_bytes, _span_args, _timeout_s, _validate_span
from sixthsense_media.models import TranscriptReport, TranscriptSegment, VocalCuePoint, WordTiming

DEFAULT_WHISPER_MODEL = os.environ.get("SIXTHSENSE_WHISPER_MODEL", "small")
DEFAULT_HF_MIRROR = "https://hf-mirror.com"
SAMPLE_RATE = 16000
MAX_CPU_THREADS = min(8, max(2, (os.cpu_count() or 4) // 2))

_MODEL_LOCK = threading.Lock()
_CACHED_KEY: tuple[str, str, str] | None = None
_CACHED_MODEL: Any = None


def unload_whisper_model() -> bool:
    """Release cached Whisper model from memory/VRAM."""
    global _CACHED_KEY, _CACHED_MODEL
    with _MODEL_LOCK:
        had = _CACHED_MODEL is not None
        _CACHED_MODEL = None
        _CACHED_KEY = None
        return had


def _decode_f32_16k(path: Path, start_s: float, duration_s: float | None) -> np.ndarray:
    """Decode audio span to 16 kHz mono float32 PCM in memory (no temp files)."""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        str(THREADS),
        *_span_args(start_s, duration_s),
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "f32le",
        "pipe:1",
    ]
    proc = _run_bytes(cmd, _timeout_s(duration_s, minimum=30.0, maximum=300.0), "ffmpeg 16kHz PCM 解码")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"音频解码失败: {err or f'exit={proc.returncode}'}")
    if not proc.stdout:
        return np.zeros(0, dtype=np.float32)
    usable = len(proc.stdout) - (len(proc.stdout) % 4)
    return np.frombuffer(proc.stdout[:usable], dtype=np.float32).copy()


def _detect_device_plan(device: str, compute_type: str) -> list[tuple[str, str]]:
    req_dev = (device or "auto").strip().lower()
    req_ct = (compute_type or "auto").strip().lower()

    if req_dev == "cpu":
        return [("cpu", "int8" if req_ct == "auto" else req_ct)]

    cuda_ok = False
    try:
        import ctranslate2

        cuda_ok = int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        cuda_ok = False

    if req_dev == "cuda":
        if not cuda_ok:
            raise RuntimeError("未检测到可用 CUDA 设备，请改用 device='cpu' 或 device='auto'")
        return [("cuda", "int8_float16" if req_ct == "auto" else req_ct)]

    plan: list[tuple[str, str]] = []
    if cuda_ok:
        plan.append(("cuda", "int8_float16" if req_ct == "auto" else req_ct))
    plan.append(("cpu", "int8" if req_ct == "auto" else req_ct))
    return plan


def _load_whisper_model(model_size: str, device: str, compute_type: str) -> tuple[Any, str, str]:
    global _CACHED_KEY, _CACHED_MODEL

    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError("未安装 faster-whisper，请在项目 .venv 中执行 uv pip install faster-whisper") from exc

    # Respect user HF_HOME / HF_ENDPOINT configuration; optionally use mirror only if explicitly enabled.
    prev_hf_endpoint = os.environ.get("HF_ENDPOINT")
    if not prev_hf_endpoint and os.environ.get("SIXTHSENSE_USE_HF_MIRROR", "").strip().lower() in ("1", "true", "yes"):
        os.environ["HF_ENDPOINT"] = DEFAULT_HF_MIRROR

    plan = _detect_device_plan(device, compute_type)
    last_err: Exception | None = None

    with _MODEL_LOCK:
        for dev, ct in plan:
            key = (model_size, dev, ct)
            if _CACHED_KEY == key and _CACHED_MODEL is not None:
                return _CACHED_MODEL, dev, ct
            try:
                _CACHED_MODEL = None
                _CACHED_KEY = None
                model = WhisperModel(
                    model_size,
                    device=dev,
                    compute_type=ct,
                    cpu_threads=MAX_CPU_THREADS,
                )
                _CACHED_KEY = key
                _CACHED_MODEL = model
                return model, dev, ct
            except Exception as exc:
                last_err = exc
                continue

    raise RuntimeError(f"本地 Whisper 模型加载失败（model={model_size}）: {last_err}")


def _normalize_lyric_line(text: str) -> str:
    cleaned = re.sub(r"[\s,，。！？!?、;；:：\"'“”‘’()（）\[\]【】—\-~·]+", "", text.strip().lower())
    return cleaned


def extract_vocal_cues(
    segments: list[TranscriptSegment],
    *,
    min_breath_gap_s: float = 0.8,
    keyword: str = "",
) -> list[VocalCuePoint]:
    """Derive edit-ready vocal & lyric cut points from transcribed segments."""
    cues: list[VocalCuePoint] = []
    if not segments:
        return cues

    norm_counts = Counter(_normalize_lyric_line(seg.text) for seg in segments if len(_normalize_lyric_line(seg.text)) >= 4)
    kw = keyword.strip().lower()

    for i, seg in enumerate(segments):
        text = seg.text.strip()
        if not text:
            continue
        dur = max(0.0, seg.end_s - seg.start_s)
        cues.append(
            VocalCuePoint(
                time_s=_round(seg.start_s),
                kind="phrase_start",
                text=text,
                duration_s=_round(dur),
                score=0.7,
            )
        )
        norm = _normalize_lyric_line(text)
        if len(norm) >= 4 and norm_counts[norm] >= 2:
            cues.append(
                VocalCuePoint(
                    time_s=_round(seg.start_s),
                    kind="chorus_candidate",
                    text=text,
                    duration_s=_round(dur),
                    score=min(1.0, 0.75 + 0.1 * (norm_counts[norm] - 1)),
                )
            )
        if kw and kw in text.lower():
            cues.append(
                VocalCuePoint(
                    time_s=_round(seg.start_s),
                    kind="keyword_hit",
                    text=text,
                    duration_s=_round(dur),
                    score=1.0,
                )
            )
        if i + 1 < len(segments):
            gap = segments[i + 1].start_s - seg.end_s
            if gap >= min_breath_gap_s:
                cues.append(
                    VocalCuePoint(
                        time_s=_round(seg.end_s),
                        kind="breath_gap",
                        text=f"气口/停顿 ({gap:.2f}s)",
                        duration_s=_round(gap),
                        score=min(1.0, 0.6 + min(gap, 3.0) * 0.12),
                    )
                )
    cues.sort(key=lambda c: (c.time_s, c.kind))
    return cues


def transcribe_media(
    path: str | Path,
    *,
    start_s: float | None = None,
    duration_s: float | None = None,
    model: str = DEFAULT_WHISPER_MODEL,
    language: str | None = None,
    device: str = "auto",
    compute_type: str = "auto",
    word_timestamps: bool = False,
    vad_filter: bool = True,
    initial_prompt: str = "",
    keyword: str = "",
    min_breath_gap_s: float = 0.8,
    release_after: bool = False,
) -> TranscriptReport:
    """Transcribe local audio/video via faster-whisper and return timed lyrics + edit cues."""
    t0 = time.perf_counter()
    media_path = _require_file(path)
    span_start, span_dur = _validate_span(start_s, duration_s)

    pcm = _decode_f32_16k(media_path, span_start, span_dur)
    actual_dur = len(pcm) / float(SAMPLE_RATE)
    if pcm.size == 0:
        return TranscriptReport(
            path=str(media_path),
            start_s=_round(span_start),
            duration_s=0.0,
            model=model,
            device="none",
            compute_type="none",
            language=language or "unknown",
            language_probability=0.0,
            full_text="",
            segments=[],
            cue_points=[],
            elapsed_s=_round(time.perf_counter() - t0),
        )

    lang_arg = language.strip() if isinstance(language, str) and language.strip() and language.strip().lower() != "auto" else None
    prompt_arg = initial_prompt.strip() or None

    whisper_model, used_dev, used_ct = _load_whisper_model(model, device, compute_type)

    def _run_transcribe(mdl: Any) -> tuple[list[TranscriptSegment], str, float]:
        seg_iter, info = mdl.transcribe(
            pcm,
            language=lang_arg,
            beam_size=5,
            vad_filter=vad_filter,
            word_timestamps=word_timestamps,
            initial_prompt=prompt_arg,
            condition_on_previous_text=True,
        )
        out_segs: list[TranscriptSegment] = []
        for idx, raw in enumerate(seg_iter):
            text = (getattr(raw, "text", "") or "").strip()
            if not text:
                continue
            words: list[WordTiming] = []
            if word_timestamps and getattr(raw, "words", None):
                for w in raw.words:
                    w_text = (getattr(w, "word", "") or "").strip()
                    if not w_text:
                        continue
                    words.append(
                        WordTiming(
                            word=w_text,
                            start_s=_round(span_start + max(0.0, float(w.start))),
                            end_s=_round(span_start + max(0.0, float(w.end))),
                            probability=_round(min(1.0, max(0.0, float(getattr(w, "probability", 0.0) or 0.0))), 4),
                        )
                    )
            out_segs.append(
                TranscriptSegment(
                    index=idx,
                    start_s=_round(span_start + max(0.0, float(raw.start))),
                    end_s=_round(span_start + max(0.0, float(raw.end))),
                    text=text,
                    avg_logprob=_round(float(raw.avg_logprob), 4) if getattr(raw, "avg_logprob", None) is not None else None,
                    no_speech_prob=_round(float(raw.no_speech_prob), 4) if getattr(raw, "no_speech_prob", None) is not None else None,
                    words=words,
                )
            )
        det_lang = str(getattr(info, "language", "") or lang_arg or "unknown")
        det_prob = float(getattr(info, "language_probability", 0.0) or 0.0)
        return out_segs, det_lang, min(1.0, max(0.0, det_prob))

    try:
        try:
            segments, det_lang, det_prob = _run_transcribe(whisper_model)
        except Exception as exc:
            # If CUDA runtime DLLs (e.g. cublas64_12.dll / cudnn) are missing at execution time,
            # cleanly fall back to CPU int8 when device=='auto'.
            if used_dev == "cuda" and (device or "auto").strip().lower() == "auto":
                whisper_model, used_dev, used_ct = _load_whisper_model(model, "cpu", "int8")
                segments, det_lang, det_prob = _run_transcribe(whisper_model)
            else:
                raise exc
    finally:
        if release_after:
            unload_whisper_model()

    cues = extract_vocal_cues(segments, min_breath_gap_s=min_breath_gap_s, keyword=keyword)
    full_text = "\n".join(seg.text for seg in segments)
    return TranscriptReport(
        path=str(media_path),
        start_s=_round(span_start),
        duration_s=_round(actual_dur),
        model=model,
        device=used_dev,
        compute_type=used_ct,
        language=det_lang,
        language_probability=_round(det_prob, 4),
        full_text=full_text,
        segments=segments,
        cue_points=cues,
        elapsed_s=_round(time.perf_counter() - t0),
    )
