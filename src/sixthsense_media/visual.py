"""Local video perception: ffmpeg/ffprobe + numpy + Pillow, CPU only."""

from __future__ import annotations

import argparse, json, math, os, re, shutil, subprocess, sys, time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from sixthsense_media.models import KeyframeItem, MotionPoint, SceneCut, SegmentPalette, VideoMeta, VisualReport

THREADS = 8
MAX_SCENE_CUTS = 200


def _require_file(path: str | Path) -> Path:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"输入文件不存在: {p}")
    return p


def _validate_span(start_s: float | None, duration_s: float | None) -> tuple[float, float | None]:
    start = 0.0 if start_s is None else float(start_s)
    if not math.isfinite(start) or start < 0: raise ValueError("start_s 必须是非负有限数值")
    dur = None if duration_s is None else float(duration_s)
    if dur is not None and (not math.isfinite(dur) or dur <= 0):
        raise ValueError("duration_s 必须是大于 0 的有限数值")
    return start, dur


def _span_args(start_s: float | None, duration_s: float | None) -> list[str]:
    return (["-ss", f"{start_s:.6f}"] if start_s is not None and start_s > 0 else []) + (["-t", f"{duration_s:.6f}"] if duration_s is not None else [])


def _tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        ff_dir = os.environ.get("SIXTHSENSE_FFMPEG_DIR", "").strip()
        if ff_dir:
            cand = Path(ff_dir) / (f"{name}.exe" if os.name == "nt" else name)
            if cand.is_file():
                found = str(cand)
    if not found:
        raise RuntimeError(f"未找到 {name}，请确认 ffmpeg 已安装并在 PATH 中（或设置 SIXTHSENSE_FFMPEG_DIR）")
    return found


def _run(cmd: list[str], timeout_s: float, what: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError(f"无法启动 {cmd[0]}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{what} 超时（>{timeout_s:.0f}s）") from exc


def _timeout_s(duration_s: float | None, minimum: float = 30.0, maximum: float = 180.0) -> float:
    return maximum if duration_s is None else min(maximum, max(minimum, 20.0 + duration_s * 1.5))


def _no_video(stderr: str) -> bool:
    s = stderr.lower()
    return any(t in s for t in ("does not contain any stream", "matches no streams", "video: none", "stream map"))


def _parse_rate(value: object) -> float:
    text = str(value or "").strip()
    try:
        num, den = text.split("/", 1) if "/" in text else (text, "1")
        out = float(num) / float(den) if float(den) else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0
    return out if math.isfinite(out) and out > 0 else 0.0


def _finite(value: object, default: float = 0.0) -> float:
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def probe_video_meta(path: str | Path, start_s: float | None = None, duration_s: float | None = None) -> VideoMeta:
    """Read video stream metadata with ffprobe; duration reflects the slice."""
    p = _require_file(path)
    start, dur = _validate_span(start_s, duration_s)
    cmd = [_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-of", "json", str(p)]
    cmd[5:5] = ["-show_entries", "stream=codec_name,width,height,r_frame_rate,avg_frame_rate,bit_rate,duration:format=duration,bit_rate"]
    proc = _run(cmd, 20.0, "ffprobe 视频探测")
    out, err = proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        if _no_video(err):
            raise ValueError(f"输入文件没有视频流: {p}")
        raise RuntimeError(f"ffprobe 失败（{p}）: {err.strip()[-400:]}")
    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe 输出不是合法 JSON: {exc}") from exc
    streams = data.get("streams") or []
    if not streams:
        raise ValueError(f"输入文件没有视频流: {p}")
    stream, fmt = streams[0], data.get("format") or {}
    full_dur = _finite(fmt.get("duration")) or _finite(stream.get("duration"))
    if dur is not None:
        effective = dur if full_dur <= 0 else min(dur, max(0.0, full_dur - start))
    elif start_s is not None and full_dur > 0:
        effective = max(0.0, full_dur - start)
    else:
        effective = max(0.0, full_dur)
    fps = _parse_rate(stream.get("avg_frame_rate")) or _parse_rate(stream.get("r_frame_rate"))
    bit_rate = int(_finite(stream.get("bit_rate")) or _finite(fmt.get("bit_rate")))
    return VideoMeta(path=str(p), duration_s=round(effective, 3), width=int(stream.get("width") or 0),
                     height=int(stream.get("height") or 0), fps=round(fps, 6),
                     codec=str(stream.get("codec_name") or "unknown"), bit_rate=max(0, bit_rate))


def detect_scene_cuts(path: str | Path, threshold: float = 0.35, start_s: float | None = None,
                      duration_s: float | None = None) -> list[SceneCut]:
    """Detect scene cuts with ffmpeg select + scene score, in source coordinates."""
    p = _require_file(path)
    start, dur = _validate_span(start_s, duration_s)
    if not math.isfinite(threshold) or threshold < 0.0 or threshold > 1.0:
        raise ValueError("threshold 必须在 0..1 之间")
    meta = probe_video_meta(p, start_s=start_s, duration_s=dur)
    if meta.duration_s <= 0:
        return []
    valid_start = start if start_s is not None else None
    vf = f"scale=320:-2,format=gbrp,select='gt(scene,{threshold:g})',metadata=print,showinfo"
    cmd = [_tool("ffmpeg"), "-hide_banner", "-nostats", "-nostdin", "-threads", str(THREADS),
           *_span_args(valid_start, dur), "-i", str(p), "-an", "-sn", "-vf", vf, "-f", "null", "-"]
    proc = _run(cmd, _timeout_s(dur), "场景切点检测")
    err = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        if _no_video(err):
            raise ValueError(f"输入文件没有视频流: {p}")
        raise RuntimeError(f"ffmpeg 场景检测失败（{p}）: {err.strip()[-400:]}")
    text = err + "\n" + proc.stdout.decode("utf-8", errors="replace")
    raw: list[tuple[float, float]] = []
    cur_time: float | None = None
    for line in text.splitlines():
        if "Parsed_metadata" in line:
            m = re.search(r"pts_time:\s*(-?[0-9.]+)", line)
            if m:
                cur_time = float(m.group(1))
                continue
        m = re.search(r"lavfi\.scene_score=(-?[0-9.]+)", line)
        if m and cur_time is not None:
            raw.append((cur_time, float(m.group(1))))
            cur_time = None
    if not raw:
        raw = [(float(m.group(1)), 1.0) for line in text.splitlines()
               if "Parsed_showinfo" in line and (m := re.search(r"pts_time:\s*(-?[0-9.]+)", line))]
    cuts: list[SceneCut] = []
    for local_t, score in raw:
        if local_t < -0.05 or local_t > meta.duration_s + 0.05:
            continue
        global_t = start + max(0.0, min(local_t, meta.duration_s))
        scored = round(min(1.0, max(0.0, score)), 4)
        if cuts and abs(global_t - cuts[-1].time_s) < 0.04:
            if scored > cuts[-1].score:
                cuts[-1] = SceneCut(time_s=round(global_t, 3), score=scored)
            continue
        cuts.append(SceneCut(time_s=round(global_t, 3), score=scored))
    if len(cuts) > MAX_SCENE_CUTS:
        cuts = sorted(sorted(cuts, key=lambda c: -c.score)[:MAX_SCENE_CUTS], key=lambda c: c.time_s)
    return cuts


def _scaled_height(meta: VideoMeta, out_w: int) -> int:
    return 2 if meta.width <= 0 or meta.height <= 0 else max(2, int(round(meta.height * out_w / meta.width / 2.0)) * 2)


def _sample_frames(path: Path, meta: VideoMeta, fps: float, width: int, start: float | None, dur: float | None) -> np.ndarray:
    out_w, out_h = int(width), _scaled_height(meta, int(width))
    vf = f"fps={fps:g},scale={out_w}:{out_h},format=rgb24"
    cmd = [_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", str(THREADS),
           *_span_args(start, dur), "-i", str(path), "-an", "-sn", "-vf", vf, "-f", "rawvideo",
           "-pix_fmt", "rgb24", "pipe:1"]
    proc = _run(cmd, _timeout_s(dur), "ffmpeg 采样帧")
    err = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        if _no_video(err):
            raise ValueError(f"输入文件没有视频流: {path}")
        raise RuntimeError(f"ffmpeg 采样帧失败（{path}）: {err.strip()[-400:]}")
    frame_bytes = out_w * out_h * 3
    usable = (len(proc.stdout) // frame_bytes) * frame_bytes if frame_bytes > 0 else 0
    if usable <= 0:
        return np.zeros((0, out_h, out_w, 3), dtype=np.uint8)
    return np.frombuffer(proc.stdout[:usable], dtype=np.uint8).reshape(-1, out_h, out_w, 3).copy()


def sample_frames_rgb(path: str | Path, fps: float = 1.0, width: int = 160,
                      start_s: float | None = None, duration_s: float | None = None) -> np.ndarray:
    """Decode compact RGB24 frames through an ffmpeg pipe (zero temp images)."""
    p = _require_file(path)
    start, dur = _validate_span(start_s, duration_s)
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("fps 必须是大于 0 的有限数值")
    if int(width) <= 0:
        raise ValueError("width 必须是正整数")
    meta = probe_video_meta(p, start_s=start_s, duration_s=dur)
    return _sample_frames(p, meta, float(fps), int(width), start if start_s is not None else None, dur)


def compute_motion_curve(frames: np.ndarray, fps: float, start_offset_s: float = 0.0) -> list[MotionPoint]:
    """Mean absolute adjacent-frame pixel difference normalized to 0..1."""
    if not math.isfinite(fps) or fps <= 0: raise ValueError("fps 必须是大于 0 的有限数值")
    if not math.isfinite(start_offset_s) or start_offset_s < 0:
        raise ValueError("start_offset_s 必须是非负有限数值")
    arr = np.asarray(frames)
    if arr.ndim < 2: raise ValueError("frames 必须包含帧维度")
    if arr.shape[0] == 0: return []
    points = [MotionPoint(time_s=round(start_offset_s, 3), score=0.0)]
    work = arr.astype(np.float32, copy=False)
    for i in range(1, work.shape[0]):
        diff = float(np.abs(work[i] - work[i - 1]).mean(dtype=np.float64) / 255.0)
        points.append(MotionPoint(time_s=round(start_offset_s + i / fps, 3), score=round(min(1.0, max(0.0, diff)), 4)))
    return points


def _hex_color(rgb: list[int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def _palette_stats(arr: np.ndarray) -> tuple[str, list[int], float | None, float, float, bool]:
    if arr.size == 0:
        return "#000000", [0, 0, 0], None, 0.0, 0.0, True
    k, h, w, _ = arr.shape
    px = arr.reshape(-1, 3).astype(np.float32) / 255.0
    yy, xx = np.mgrid[0:h, 0:w]
    cx, cy, sigma = (w - 1) / 2.0, (h - 1) / 2.0, max(1.0, 0.35 * min(w, h))
    weights = np.tile((0.35 + 0.65 * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2.0 * sigma * sigma))).astype(np.float32).ravel(), k)
    maxc, minc = px.max(axis=1), px.min(axis=1)
    sat = np.where(maxc > 1e-6, (maxc - minc) / np.maximum(maxc, 1e-6), 0.0)
    valid = (maxc >= 0.10) & ~((maxc > 0.90) & (sat < 0.18))
    valid_ratio = round(float(valid.mean()), 4)
    if not valid.any():
        med = np.clip(np.rint(np.median(px, axis=0) * 255.0), 0, 255).astype(int).tolist()
        return _hex_color(med), med, None, 0.0, valid_ratio, True
    colorful = valid & (sat >= 0.18)
    valid_w, color_w = float(weights[valid].sum()), float(weights[colorful].sum())
    if valid_w <= 1e-9 or color_w / valid_w < 0.15:
        med = np.clip(np.rint(np.median(px[valid], axis=0) * 255.0), 0, 255).astype(int).tolist()
        return _hex_color(med), med, None, round(float(np.clip(np.median(sat[valid]), 0.0, 1.0)), 4), valid_ratio, True
    rgb_f, m, mn = px[colorful], maxc[colorful], minc[colorful]
    delta = np.maximum(m - mn, 1e-6)
    r, g, b = rgb_f[:, 0], rgb_f[:, 1], rgb_f[:, 2]
    hue6, rm = np.zeros_like(m), m == r
    gm, bm = (m == g) & ~rm, ~rm & (m != g)
    hue6[rm] = ((g[rm] - b[rm]) / delta[rm]) % 6.0
    hue6[gm] = (b[gm] - r[gm]) / delta[gm] + 2.0
    hue6[bm] = (r[bm] - g[bm]) / delta[bm] + 4.0
    hue = (hue6 * 60.0) % 360.0
    hist = np.bincount((hue / 10.0).astype(int) % 36, weights=weights[colorful], minlength=36).astype(np.float64)
    smooth = np.convolve(np.concatenate([hist[-2:], hist, hist[:2]]), [1.0, 2.0, 3.0, 2.0, 1.0], mode="valid") / 9.0
    center = int(np.argmax(smooth)) * 10.0 + 5.0
    diff = ((hue - center + 180.0) % 360.0) - 180.0
    dom = np.abs(diff) <= 15.0
    if not dom.any():
        dom = np.ones_like(diff, dtype=bool)
    wsel = weights[colorful][dom]
    rgb = np.clip(np.rint(np.average(rgb_f[dom], axis=0, weights=wsel) * 255.0), 0, 255).astype(int).tolist()
    dom_hue = round(float((center + np.average(diff[dom], weights=wsel)) % 360.0), 2)
    sat_m = round(float(np.clip(np.average(sat[colorful][dom], weights=wsel), 0.0, 1.0)), 4)
    return _hex_color(rgb), rgb, dom_hue, sat_m, valid_ratio, False


def _segment_bounds(segments: object, start_offset_s: float, local_dur: float) -> list[tuple[float, float]]:
    raw: list[tuple[float, float]] = []
    for seg in segments:  # type: ignore[union-attr]
        if isinstance(seg, (tuple, list)) and len(seg) >= 2:
            a, b = float(seg[0]), float(seg[1])
        else:
            a, b = float(getattr(seg, "start_s")), float(getattr(seg, "end_s"))
        raw.append((a, b))
    if start_offset_s > 0 and raw:
        all_local = all(-1e-6 <= a < b <= local_dur + 0.5 for a, b in raw)
        all_global = all(a >= start_offset_s - 1e-6 and b <= start_offset_s + local_dur + 0.5 for a, b in raw)
        if all_local and not all_global:
            raw = [(a + start_offset_s, b + start_offset_s) for a, b in raw]
    return raw


def extract_segment_palettes(frames: np.ndarray, fps: float, segments: object,
                             start_offset_s: float = 0.0) -> list[SegmentPalette]:
    """Extract center-weighted dominant colors for each time segment."""
    if not (math.isfinite(fps) and fps > 0): raise ValueError("fps 必须是大于 0 的有限数值")
    if not (math.isfinite(start_offset_s) and start_offset_s >= 0):
        raise ValueError("start_offset_s 必须是非负有限数值")
    arr = np.asarray(frames)
    n = arr.shape[0] if arr.ndim >= 1 else 0
    bounds = _segment_bounds(segments, start_offset_s, n / fps)
    times = start_offset_s + np.arange(n, dtype=np.float64) / fps
    out: list[SegmentPalette] = []
    for a, b in bounds:
        a_r, b_r = round(a, 3), round(b, 3)
        if b <= a or n == 0:
            out.append(SegmentPalette(start_s=a_r, end_s=b_r, hex_color="#000000", rgb=[0, 0, 0],
                                      hue_deg=None, saturation=0.0, valid_ratio=0.0, is_monochrome=True))
            continue
        idx = np.where((times >= a - 1e-6) & (times < b - 1e-6))[0]
        if idx.size == 0:
            idx = np.array([int(np.argmin(np.abs(times - (a + b) / 2.0)))])
        hex_color, rgb, hue, sat, valid_ratio, mono = _palette_stats(arr[idx])
        out.append(SegmentPalette(start_s=a_r, end_s=b_r, hex_color=hex_color, rgb=rgb, hue_deg=hue,
                                  saturation=sat, valid_ratio=valid_ratio, is_monochrome=mono))
    return out


def save_contact_sheet(path: str | Path, times_s: list[float], out_dir: str | Path,
                       cols: int = 4, tile_w: int = 480) -> tuple[list[KeyframeItem], str]:
    """Extract keyframes to out_dir and stitch a labeled contact_sheet.png."""
    p, out = _require_file(path), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if cols <= 0 or tile_w <= 0:
        raise ValueError("cols 和 tile_w 必须是正整数")
    items: list[KeyframeItem] = []
    loaded: list[tuple[float, Image.Image]] = []
    for i, raw_t in enumerate(times_s):
        t = float(raw_t)
        if not math.isfinite(t) or t < 0:
            raise ValueError("times_s 必须是非负有限数值")
        target = out / f"keyframe_{i:02d}_{t:.3f}s.jpg"
        cmd = [_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", str(THREADS),
               "-ss", f"{t:.3f}", "-i", str(p), "-frames:v", "1", "-vf", f"scale={int(tile_w)}:-2",
               "-q:v", "2", "-y", str(target)]
        proc = _run(cmd, 30.0, "关键帧抽取")
        if proc.returncode == 0 and target.is_file() and target.stat().st_size > 0:
            items.append(KeyframeItem(time_s=round(t, 3), path=str(target.resolve())))
            loaded.append((round(t, 3), Image.open(target).convert("RGB")))
    sheet = out / "contact_sheet.png"
    if not loaded:
        Image.new("RGB", (int(tile_w), max(2, int(tile_w) * 9 // 16)), (16, 16, 16)).save(sheet, "PNG")
        return [], str(sheet.resolve())
    tile_h, label_h, pad = max(im.height for _, im in loaded), 24, 8
    rows = math.ceil(len(loaded) / cols)
    canvas = Image.new("RGB", (cols * tile_w + (cols + 1) * pad, rows * (tile_h + label_h) + (rows + 1) * pad), (20, 20, 20))
    draw, font = ImageDraw.Draw(canvas), ImageFont.load_default()
    for i, (t, im) in enumerate(loaded):
        row, col = divmod(i, cols)
        x, y = pad + col * (tile_w + pad), pad + row * (tile_h + label_h + pad)
        canvas.paste(im if im.size == (tile_w, tile_h) else im.resize((tile_w, tile_h)), (x, y))
        draw.text((x + 6, y + tile_h + 5), f"{t:.2f}s", fill=(235, 235, 235), font=font)
    canvas.save(sheet, "PNG")
    for _, im in loaded:
        im.close()
    return items, str(sheet.resolve())


def _visual_segments(start: float, dur: float, cuts: list[SceneCut]) -> list[tuple[float, float]]:
    internal = [c.time_s for c in cuts if start + 0.05 < c.time_s < start + dur - 0.05]
    grid = [start + 15.0 * i for i in range(1, int(dur // 15.0) + 1)]
    if len(internal) < len(grid):
        internal = sorted(set(internal + [g for g in grid if start + 0.05 < g < start + dur - 0.05]))
    bounds = [start]
    for t in sorted(internal):
        if t - bounds[-1] >= 0.2:
            bounds.append(t)
    bounds = bounds[:-1] + [start + dur] if start + dur - bounds[-1] < 0.2 and len(bounds) > 1 else bounds + [start + dur]
    return list(zip(bounds[:-1], bounds[1:]))


def _keyframe_times(start: float, dur: float, cuts: list[SceneCut], max_k: int) -> list[float]:
    if max_k <= 0 or dur <= 0:
        return []
    selected: list[float] = []
    for c in cuts:
        if len(selected) < max(1, max_k // 2) and start + 0.1 < c.time_s < start + dur - 0.1:
            selected.append(c.time_s)
    uniform = [start + dur * (i + 1) / (max_k + 1) for i in range(max_k)]
    for gap in (0.25, 1e-3):
        for u in uniform:
            if len(selected) >= max_k:
                break
            if all(abs(u - s) >= gap for s in selected):
                selected.append(u)
    return sorted(round(t, 3) for t in selected[:max_k])


def analyze_visual(path: str | Path, start_s: float | None = None, duration_s: float | None = None,
                   scene_threshold: float = 0.35, sample_fps: float = 1.0, sample_width: int = 160,
                   max_keyframes: int = 8, sheet_dir: str | Path | None = None,
                   segment_ranges: object | None = None) -> VisualReport:
    """Run the full local visual perception report for a file or slice."""
    started = time.perf_counter()
    p, (start, dur) = _require_file(path), _validate_span(start_s, duration_s)
    if not math.isfinite(sample_fps) or sample_fps <= 0: raise ValueError("sample_fps 必须是大于 0 的有限数值")
    if int(sample_width) <= 0: raise ValueError("sample_width 必须是正整数")
    meta = probe_video_meta(p, start_s=start_s, duration_s=dur)
    cuts = detect_scene_cuts(p, threshold=scene_threshold, start_s=start_s, duration_s=dur)
    frames = _sample_frames(p, meta, float(sample_fps), int(sample_width), start if start_s is not None else None, dur)
    motion = compute_motion_curve(frames, float(sample_fps), start_offset_s=start)
    if segment_ranges is not None:
        ranges = _segment_bounds(segment_ranges, start, meta.duration_s)
        clipped = [(max(start, a), min(start + meta.duration_s, b)) for a, b in ranges if b > a]
        palettes = extract_segment_palettes(frames, float(sample_fps), clipped, start_offset_s=start)
    else:
        palettes = extract_segment_palettes(
            frames, float(sample_fps), _visual_segments(start, meta.duration_s, cuts), start_offset_s=start
        )
    keyframes: list[KeyframeItem] = []
    sheet_path: str | None = None
    if sheet_dir is not None and meta.duration_s > 0 and max_keyframes > 0:
        keyframes, sheet_path = save_contact_sheet(p, _keyframe_times(start, meta.duration_s, cuts, int(max_keyframes)), sheet_dir)
    return VisualReport(path=str(p), start_s=round(start, 3), duration_s=meta.duration_s,
                        width=meta.width, height=meta.height, fps=meta.fps, codec=meta.codec,
                        scene_cuts=cuts, motion_curve=motion, palettes=palettes, keyframes=keyframes,
                        contact_sheet_path=sheet_path, elapsed_s=round(time.perf_counter() - started, 3))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sixthsense_media.visual", description="SixthSense 本地视觉感知")
    cmd = parser.add_subparsers(dest="command", required=True).add_parser("analyze", help="分析视频切点、运动、主色与关键帧")
    cmd.add_argument("input")
    for flag, typ, default in (("--start", float, None), ("--duration", float, None),
                               ("--scene-threshold", float, 0.35), ("--sheet-dir", str, None), ("--out", str, None)):
        cmd.add_argument(flag, type=typ, default=default)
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
        report = analyze_visual(args.input, start_s=args.start, duration_s=args.duration,
                                scene_threshold=args.scene_threshold, sheet_dir=args.sheet_dir)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, FileNotFoundError) else 1
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"视觉感知摘要\n- 文件: {report.path}\n- 画面: {report.width}x{report.height} @ {report.fps:.3f} fps | 编码: {report.codec}\n"
          f"- 时长: {report.duration_s:.2f}s | 切点: {len(report.scene_cuts)} | 运动采样: {len(report.motion_curve)}\n"
          f"- 主色段: {len(report.palettes)} | 关键帧: {len(report.keyframes)} | 联系表: {report.contact_sheet_path or '无'}\n"
          f"- 分析耗时: {report.elapsed_s:.3f}s")
    if args.out:
        print(f"已写入: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())