"""Joint audio-visual timeline: merges M2-01 audio and M2-02 visual reports."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from sixthsense_media.audio import analyze_audio
from sixthsense_media.models import AVSegment, AVTimelineReport, SceneCut, SegmentPalette, SilenceInterval
from sixthsense_media.visual import analyze_visual

UNIFORM_STEP_S = 15.0


@contextmanager
def _ffmpeg_env():
    """Temporarily expose SIXTHSENSE_FFMPEG_DIR when tool PATH is stripped."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        ff_dir = os.environ.get("SIXTHSENSE_FFMPEG_DIR", "").strip()
        if ff_dir:
            base = Path(ff_dir)
            if (base / "ffmpeg.exe").is_file() or (base / "ffmpeg").is_file():
                old = os.environ.get("PATH")
                os.environ["PATH"] = str(base) + os.pathsep + (old or "")
                try:
                    yield
                finally:
                    if old is None:
                        os.environ.pop("PATH", None)
                    else:
                        os.environ["PATH"] = old
                return
    yield


def _overlap(a: float, b: float, c: float, d: float) -> float:
    return max(0.0, min(b, d) - max(a, c))


def _boundaries(start: float, dur: float, cuts: list[SceneCut], silences: list[SilenceInterval]) -> list[float]:
    end = start + dur
    internal = [c.time_s for c in cuts if start + 0.05 < c.time_s < end - 0.05]
    for s in silences:
        for t in (s.start_s, s.end_s):
            if start + 0.05 < t < end - 0.05:
                internal.append(t)
    grid = [
        start + UNIFORM_STEP_S * i
        for i in range(1, int(dur // UNIFORM_STEP_S) + 1)
        if start + UNIFORM_STEP_S * i < end - 0.05
    ]
    if len(internal) < max(1, len(grid)):
        internal.extend(grid)
    bounds = [start]
    for t in sorted(internal):
        if t - bounds[-1] >= 0.1:
            bounds.append(round(t, 3))
    if end - bounds[-1] < 0.1 and len(bounds) > 1:
        bounds[-1] = round(end, 3)
    else:
        bounds.append(round(end, 3))
    return sorted(set(bounds))


def _mean_rms_db(curve: list[float], start: float, dur: float, a: float, b: float) -> float | None:
    if not curve or dur <= 0:
        return None
    n = len(curve)
    i0 = int(math.floor((a - start) / dur * n + 1e-9))
    i1 = int(math.ceil((b - start) / dur * n - 1e-9))
    i0 = max(0, min(n - 1, i0))
    i1 = max(i0 + 1, min(n, i1))
    vals = curve[i0:i1]
    return round(sum(vals) / len(vals), 2) if vals else None


def _motion_mean(points: list, a: float, b: float) -> float | None:
    vals = [p.score for p in points if a - 1e-6 <= p.time_s < b - 1e-6]
    if not vals and points and (b - a) < 1.5:
        mid = (a + b) / 2.0
        vals = [min(points, key=lambda p: abs(p.time_s - mid)).score]
    return round(sum(vals) / len(vals), 4) if vals else None


def _segment_hex(palettes: list[SegmentPalette], a: float, b: float) -> str:
    if not palettes:
        return "#000000"
    best = max(palettes, key=lambda p: _overlap(a, b, p.start_s, p.end_s))
    if _overlap(a, b, best.start_s, best.end_s) <= 0:
        mid = (a + b) / 2.0
        best = min(palettes, key=lambda p: abs((p.start_s + p.end_s) / 2.0 - mid))
    return best.hex_color.lower()


def _is_highlight(a: float, b: float, highlights: list) -> bool:
    mid = (a + b) / 2.0
    for h in highlights:
        ov = _overlap(a, b, h.start_s, h.end_s)
        if ov > 0 and (ov >= 0.3 * (b - a) or h.start_s <= mid <= h.end_s):
            return True
    return False


def _is_silence(a: float, b: float, silences: list[SilenceInterval]) -> bool:
    mid = (a + b) / 2.0
    for s in silences:
        ov = _overlap(a, b, s.start_s, s.end_s)
        if ov > 0 and (ov >= 0.5 * (b - a) or s.start_s <= mid <= s.end_s):
            return True
    return False


def analyze_media(
    path: str | Path,
    start_s: float | None = None,
    duration_s: float | None = None,
    scene_threshold: float = 0.35,
    sheet_dir: str | Path | None = None,
    noise_db: float = -35.0,
    min_silence_s: float = 0.4,
) -> AVTimelineReport:
    """Run audio + visual analysis and build one ordered AV segment timeline."""
    started = time.perf_counter()
    with _ffmpeg_env():
        audio = analyze_audio(path, start_s=start_s, duration_s=duration_s,
                              noise_db=noise_db, min_silence_s=min_silence_s)
        visual = analyze_visual(path, start_s=start_s, duration_s=duration_s,
                                scene_threshold=scene_threshold, sheet_dir=sheet_dir)
    start = float(start_s if start_s is not None else 0.0)
    dur = float(min(audio.meta.duration_s, visual.duration_s) if visual.duration_s > 0 else audio.meta.duration_s)
    bounds = _boundaries(start, dur, visual.scene_cuts, audio.silences)
    curve = audio.loudness.short_term_curve
    segments: list[AVSegment] = []
    for i, (a, b) in enumerate(zip(bounds[:-1], bounds[1:])):
        if b <= a:
            continue
        cut_count = sum(1 for c in visual.scene_cuts if a - 1e-6 <= c.time_s < b - 1e-6)
        segments.append(
            AVSegment(
                index=len(segments),
                start_s=round(a, 3),
                end_s=round(b, 3),
                duration_s=round(b - a, 3),
                mean_rms_db=_mean_rms_db(curve, start, dur, a, b),
                motion_mean=_motion_mean(visual.motion_curve, a, b),
                hex_color=_segment_hex(visual.palettes, a, b),
                scene_cut_count=cut_count,
                is_highlight=_is_highlight(a, b, audio.highlights),
                is_silence=_is_silence(a, b, audio.silences),
            )
        )
    return AVTimelineReport(
        audio=audio, visual=visual, segments=segments,
        elapsed_s=round(time.perf_counter() - started, 3),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sixthsense_media.pipeline", description="SixthSense 音视频联合时间线")
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("analyze", help="联合分析音频与视频并生成时间线 JSON")
    cmd.add_argument("input")
    cmd.add_argument("--start", type=float, default=None)
    cmd.add_argument("--duration", type=float, default=None)
    cmd.add_argument("--scene-threshold", type=float, default=0.35)
    cmd.add_argument("--sheet-dir", default=None)
    cmd.add_argument("--noise-db", type=float, default=-35.0)
    cmd.add_argument("--min-silence", type=float, default=0.4)
    cmd.add_argument("--out", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = _build_parser().parse_args(argv)
    if args.command != "analyze":
        return 2
    try:
        report = analyze_media(
            args.input, start_s=args.start, duration_s=args.duration,
            scene_threshold=args.scene_threshold, sheet_dir=args.sheet_dir,
            noise_db=args.noise_db, min_silence_s=args.min_silence,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, FileNotFoundError) else 1
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2, allow_nan=False)
        out.write_text(payload + "\n", encoding="utf-8")
    print(
        f"音视频联合时间线摘要\n- 文件: {report.audio.meta.path}\n"
        f"- 切片时长: {report.visual.duration_s:.2f}s | 切点: {len(report.visual.scene_cuts)} | 分段: {len(report.segments)}\n"
        f"- 音频耗时: {report.audio.elapsed_s:.3f}s | 视觉耗时: {report.visual.elapsed_s:.3f}s | 总耗时: {report.elapsed_s:.3f}s\n"
        f"- 联系表: {report.visual.contact_sheet_path or '无'}"
    )
    if args.out:
        print(f"已写入: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())