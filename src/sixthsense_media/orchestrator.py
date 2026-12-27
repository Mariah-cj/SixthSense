"""SixthSense professional media edit orchestrator (plan -> render -> learn)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from sixthsense_learn import LessonStore, seed_builtin_lessons

from .models import EditClip, EditPlan, RenderResult, SegmentPalette
from .pipeline import analyze_media

DEFAULT_LUFS = -14.0
DEFAULT_RESOLUTION = "1920x1080"
_PROTECTED_ENV = os.environ.get("SIXTHSENSE_PROTECTED_MEDIA_ROOT", "").strip()
PROTECTED_MEDIA_ROOT: Path | None = Path(_PROTECTED_ENV).expanduser() if _PROTECTED_ENV else None
LessonsArg = LessonStore | str | Path | None


def _store_for(lessons_db: LessonsArg) -> LessonStore:
    return lessons_db if isinstance(lessons_db, LessonStore) else LessonStore(lessons_db)


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path.expanduser().resolve())))


def _is_under(path: Path, root: Path) -> bool:
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r + os.sep)


def _tool_path(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    ff_dir = os.environ.get("SIXTHSENSE_FFMPEG_DIR", "").strip()
    if ff_dir:
        fallback = Path(ff_dir) / (f"{name}.exe" if os.name == "nt" else name)
        if fallback.is_file():
            return str(fallback)
    raise FileNotFoundError(f"{name} not found in PATH (or SIXTHSENSE_FFMPEG_DIR)")


def _positive(value: object, name: str) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是有限正数") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} 必须是有限正数（例如 {name}=15.0）")
    return number


def _parse_resolution(value: str) -> tuple[int, int]:
    text = value.strip().lower().replace("×", "x")
    try:
        w_s, h_s = text.split("x", 1)
        width, height = int(w_s), int(h_s)
    except (AttributeError, ValueError):
        raise ValueError("output_resolution 必须是 WxH 格式（例如 1920x1080）") from None
    if width <= 0 or height <= 0 or width % 2 or height % 2:
        raise ValueError("output_resolution 的宽高必须是正偶数（例如 1920x1080）")
    return width, height


def _consult_lessons(store: LessonStore, style: str) -> list[str]:
    if not store.list_all():
        seed_builtin_lessons(store)
    query = f"{style.replace('_', ' ')} ffmpeg H.265 剪辑 高光 highlight montage render concert"
    lessons = store.search(query, limit=5)
    for lesson in lessons:
        if lesson.id is not None:
            try:
                store.mark_used(lesson.id)
            except Exception:
                pass
    return [lesson.summary for lesson in lessons]


def _snap_to_beat(target: float, beats: list[float], lo: float, hi: float) -> float:
    candidates = [beat for beat in beats if lo - 1e-6 <= beat <= hi + 1e-6]
    if not candidates:
        return min(max(target, lo), hi)
    return min(candidates, key=lambda beat: (abs(beat - target), beat))


def _palette_hex(palettes: list[SegmentPalette], start: float, end: float) -> str:
    best_hex, best_overlap = "", -1.0
    for palette in palettes:
        overlap = max(0.0, min(end, palette.end_s) - max(start, palette.start_s))
        if overlap > best_overlap:
            best_hex, best_overlap = palette.hex_color, overlap
    if best_hex and best_overlap > 0:
        return best_hex
    if palettes:
        mid = (start + end) / 2.0
        nearest = min(palettes, key=lambda p: abs((p.start_s + p.end_s) / 2.0 - mid))
        return nearest.hex_color
    return "#808080"


def plan_highlight_montage(
    source_path: str | Path,
    start_s: float | None = None,
    duration_s: float | None = None,
    target_total_s: float = 15.0,
    clip_len_s: float = 5.0,
    style: str = "concert_hype",
    lessons_db: LessonsArg = None,
) -> EditPlan:
    """Plan a beat-snapped, non-overlapping highlight montage using M2 perception and lessons."""
    if not math.isfinite(target_total_s) or target_total_s <= 0:
        raise ValueError("target_total_s must be a finite number > 0")
    if not math.isfinite(clip_len_s) or clip_len_s <= 0:
        raise ValueError("clip_len_s must be a finite number > 0")
    if not isinstance(style, str) or not style.strip():
        raise ValueError("style must be a non-empty string")
    source = Path(source_path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"media source not found: {source_path}")
    source = source.resolve()
    store = _store_for(lessons_db)
    consulted = _consult_lessons(store, style.strip())
    media = analyze_media(source, start_s=start_s, duration_s=duration_s)
    span = float(media.visual.duration_s or media.audio.meta.duration_s)
    if span <= 0:
        raise ValueError("analyzed media span is empty")
    range_start = float(start_s if start_s is not None else 0.0)
    range_end = range_start + span
    n_clips = max(1, math.ceil(target_total_s / clip_len_s - 1e-9))
    nominal = min(target_total_s, span) / n_clips
    beats = sorted(
        float(beat) for beat in media.audio.beat_times_s if range_start - 1e-6 <= beat <= range_end + 1e-6
    )
    highlights = list(media.audio.highlights)
    if len(highlights) >= n_clips:
        chosen = sorted(
            sorted(highlights, key=lambda item: item.peak_score, reverse=True)[:n_clips],
            key=lambda item: item.start_s,
        )
        anchors = [min(range_end, max(range_start, (h.start_s + h.end_s) / 2.0)) for h in chosen]
    else:
        anchors = [range_start + span * (i + 0.5) / n_clips for i in range(n_clips)]
    palettes = list(media.visual.palettes)
    clips: list[EditClip] = []
    cursor = range_start
    for anchor in anchors:
        if len(clips) >= n_clips or range_end - cursor < 0.15:
            break
        remaining = n_clips - len(clips)
        local_nominal = min(nominal, max(0.15, (range_end - cursor) / remaining))
        lo = max(range_start, cursor)
        start = _snap_to_beat(anchor - local_nominal / 2.0, beats, lo, max(lo, range_end - 0.15))
        start = max(round(start, 3), round(lo, 3))
        if start >= range_end - 0.1:
            break
        end = _snap_to_beat(start + local_nominal, beats, start + 0.15, range_end)
        if end <= start + 0.1:
            end = min(range_end, start + max(0.2, local_nominal))
        end = round(min(end, range_end), 3)
        if end - start < 0.1:
            continue
        hex_color = _palette_hex(palettes, start, end)
        clips.append(EditClip(
            index=len(clips), start_s=start, end_s=end, duration_s=round(end - start, 3),
            reason=f"highlight anchor {anchor:.3f}s; beat-snapped {start:.3f}-{end:.3f}s; palette {hex_color}",
            hex_color=hex_color, target_lufs=DEFAULT_LUFS,
        ))
        cursor = end
    if not clips:
        a = round(range_start, 3)
        b = round(min(range_end, range_start + max(0.2, min(target_total_s, span))), 3)
        clips.append(EditClip(
            index=0, start_s=a, end_s=b, duration_s=round(b - a, 3), reason="fallback contiguous clip",
            hex_color=_palette_hex(palettes, a, b), target_lufs=DEFAULT_LUFS,
        ))
    return EditPlan(
        source_path=str(source), style=style.strip(), total_duration_s=round(sum(c.duration_s for c in clips), 3),
        clips=clips, lessons_consulted=consulted, audio_target_lufs=DEFAULT_LUFS,
        output_resolution=DEFAULT_RESOLUTION,
    )


def _build_ffmpeg_cmd(
    src: Path, out: Path, plan: EditPlan, threads: int, loudnorm: bool, width: int, height: int
) -> list[str]:
    if not plan.clips:
        raise ValueError("plan contains no clips")
    cmd = [
        _tool_path("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
        "-filter_threads", str(threads), "-filter_complex_threads", str(threads),
    ]
    for clip in plan.clips:
        cmd.extend(["-ss", f"{clip.start_s:.3f}", "-t", f"{clip.duration_s:.3f}", "-i", str(src)])
    parts: list[str] = []
    labels: list[str] = []
    for i, clip in enumerate(plan.clips):
        dur = float(clip.duration_s)
        parts.append(
            f"[{i}:v]trim=duration={dur:.3f},setpts=PTS-STARTPTS,fps=30,"
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]"
        )
        parts.append(
            f"[{i}:a]atrim=duration={dur:.3f},asetpts=PTS-STARTPTS,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[a{i}]"
        )
        labels.append(f"[v{i}][a{i}]")
    parts.append(f"{''.join(labels)}concat=n={len(plan.clips)}:v=1:a=1[vcat][acat]")
    if loudnorm:
        parts.append(
            f"[vcat]null[vout];[acat]loudnorm=I={plan.audio_target_lufs:g}:TP=-1.5:LRA=11[aout]"
        )
    else:
        parts.append("[vcat]null[vout];[acat]anull[aout]")
    cmd.extend([
        "-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k", "-movflags", "+faststart",
        "-threads", str(threads), str(out),
    ])
    return cmd


def _probe_output(out: Path, expected_duration: float) -> dict[str, Any]:
    cmd = [
        _tool_path("ffprobe"), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {(proc.stderr or '').strip()[-300:]}")
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None or audio is None:
        raise RuntimeError("ffprobe validation failed: missing video or audio stream")
    duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0.0)
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("ffprobe validation failed: invalid duration")
    tolerance = max(0.75, expected_duration * 0.15)
    if abs(duration - expected_duration) > tolerance:
        raise RuntimeError(
            f"ffprobe duration mismatch: got {duration:.3f}s, expected {expected_duration:.3f}s"
        )
    return {
        "duration_s": round(duration, 3),
        "size_bytes": out.stat().st_size,
        "video_codec": str(video.get("codec_name") or ""),
        "audio_codec": str(audio.get("codec_name") or ""),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
    }


def _record_render(
    plan: EditPlan, lessons_db: LessonsArg, *, ok: bool, duration_s: float, size_bytes: int,
    video_codec: str, audio_codec: str, threads: int, loudnorm: bool, elapsed_s: float, error: str | None,
) -> int | None:
    try:
        store = _store_for(lessons_db)
        ranges = ",".join(f"{clip.start_s:.2f}-{clip.end_s:.2f}" for clip in plan.clips)
        if ok:
            summary = (
                f"highlight montage render success: {plan.style} {duration_s:.2f}s "
                f"{plan.output_resolution} {video_codec}/{audio_codec} threads={threads}"
            )
            steps = [
                f"clips={len(plan.clips)} ranges={ranges} total={duration_s:.2f}s",
                f"encode={video_codec}/{audio_codec} res={plan.output_resolution} threads={threads} loudnorm={loudnorm}",
                f"output={Path(plan.source_path).name}->{size_bytes} bytes elapsed={elapsed_s:.3f}s",
            ]
            pitfall = ""
            tags = ["ffmpeg", "montage", plan.style, plan.output_resolution, video_codec, audio_codec]
            confidence = 0.9
        else:
            brief = " ".join((error or "unknown error").split())[:300]
            summary = f"highlight montage render failure: {plan.style} - {brief[:120]}"
            steps = [
                f"clips={len(plan.clips)} ranges={ranges} threads={threads} loudnorm={loudnorm}",
                f"error={brief}",
            ]
            pitfall = brief
            tags = ["ffmpeg", "montage", plan.style, "failure"]
            confidence = 0.6
        lesson = store.record({
            "app": "ffmpeg", "task_type": "highlight_montage",
            "outcome": "success" if ok else "failure", "summary": summary,
            "steps": steps, "pitfall": pitfall, "tags": tags, "confidence": confidence,
        })
        return lesson.id
    except Exception:
        return None


def render_edit_plan(
    plan: EditPlan,
    output_path: str,
    dry_run: bool = False,
    loudnorm: bool = False,
    threads: int = 4,
    lessons_db: LessonsArg = None,
) -> RenderResult:
    """Safely render an EditPlan with FFmpeg, validate with ffprobe, and write back a lesson."""
    started = time.perf_counter()
    if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1 or threads > 8:
        raise ValueError("threads must be an integer between 1 and 8 (ffmpeg thread budget <= 8)")
    if not isinstance(output_path, str) or not output_path.strip():
        raise ValueError("output_path must be a non-empty file path")
    src = Path(plan.source_path).expanduser()
    out = Path(output_path).expanduser()
    if _norm(out) == _norm(src):
        raise ValueError("output_path must not equal source_path: refusing to overwrite the input file")
    if PROTECTED_MEDIA_ROOT is not None and _is_under(out, PROTECTED_MEDIA_ROOT):
        raise PermissionError(f"refusing to write inside read-only protected media directory {PROTECTED_MEDIA_ROOT}")
    if out.exists() and out.is_dir():
        raise ValueError(f"output_path is a directory, expected a file path: {out}")
    width, height = _parse_resolution(plan.output_resolution)
    expected = float(plan.total_duration_s or sum(clip.duration_s for clip in plan.clips))
    if dry_run:
        _build_ffmpeg_cmd(src, out, plan, threads, loudnorm, width, height)
        return RenderResult(
            ok=True, output_path=str(out), duration_s=round(max(0.0, expected), 3),
            size_bytes=0, video_codec="h264", audio_codec="aac",
            lesson_recorded_id=None, elapsed_s=round(time.perf_counter() - started, 3), error=None,
        )
    try:
        if not src.is_file():
            raise FileNotFoundError(f"source media not found: {src}")
        cmd = _build_ffmpeg_cmd(src, out, plan, threads, loudnorm, width, height)
        out.parent.mkdir(parents=True, exist_ok=True)
        timeout_s = max(60.0, min(600.0, 30.0 + expected * 20.0))
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_s,
        )
        if proc.returncode != 0:
            tail = " ".join((proc.stderr or "").strip().split())[-300:]
            raise RuntimeError(f"ffmpeg failed rc={proc.returncode}: {tail or 'no stderr'}")
        info = _probe_output(out, expected)
        elapsed = round(time.perf_counter() - started, 3)
        lesson_id = _record_render(
            plan, lessons_db, ok=True, duration_s=info["duration_s"], size_bytes=info["size_bytes"],
            video_codec=info["video_codec"], audio_codec=info["audio_codec"], threads=threads,
            loudnorm=loudnorm, elapsed_s=elapsed, error=None,
        )
        return RenderResult(
            ok=True, output_path=str(out), duration_s=float(info["duration_s"]),
            size_bytes=int(info["size_bytes"]), video_codec=str(info["video_codec"]),
            audio_codec=str(info["audio_codec"]), lesson_recorded_id=lesson_id,
            elapsed_s=elapsed, error=None,
        )
    except Exception as exc:
        elapsed = round(time.perf_counter() - started, 3)
        error = f"{type(exc).__name__}: {exc}"
        if out.exists() and out.is_file():
            try:
                out.unlink()
            except OSError:
                pass
        lesson_id = _record_render(
            plan, lessons_db, ok=False, duration_s=0.0, size_bytes=0,
            video_codec="", audio_codec="", threads=threads, loudnorm=loudnorm,
            elapsed_s=elapsed, error=error,
        )
        return RenderResult(
            ok=False, output_path=str(out), duration_s=0.0, size_bytes=0,
            video_codec="", audio_codec="", lesson_recorded_id=lesson_id,
            elapsed_s=elapsed, error=error[:500],
        )