"""Local auditory perception: ffmpeg/ffprobe + numpy, CPU only, no GPU models."""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from sixthsense_media.models import (
    AudioReport,
    BandEnergy,
    HighlightWindow,
    LoudnessMetrics,
    MediaMeta,
    PcmFeatures,
    SilenceInterval,
)

THREADS = 4  # keep ffmpeg threads <= 8 on this laptop
MAX_CURVE_POINTS = 120
MAX_ONSETS = 200
MAX_BEATS = 300
DB_FLOOR = -120.0
_BANDS = (
    ("sub_bass_ratio", 20.0, 120.0),
    ("low_mid_ratio", 120.0, 500.0),
    ("mid_ratio", 500.0, 2500.0),
    ("high_mid_ratio", 2500.0, 6000.0),
    ("air_ratio", 6000.0, 8000.0),
)


def _require_file(path: str | Path) -> Path:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"输入文件不存在: {p}")
    return p


def _validate_span(start_s: float | None, duration_s: float | None) -> tuple[float, float | None]:
    start = 0.0 if start_s is None else float(start_s)
    if not math.isfinite(start) or start < 0:
        raise ValueError("start_s 必须是非负有限数值")
    dur = None if duration_s is None else float(duration_s)
    if dur is not None and (not math.isfinite(dur) or dur <= 0):
        raise ValueError("duration_s 必须是大于 0 的有限数值")
    return start, dur


def _ensure_tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"未找到 {name}，请确认 ffmpeg 已安装并在 PATH 中")
    return found


def _span_args(start_s: float | None, duration_s: float | None) -> list[str]:
    args: list[str] = []
    if start_s is not None and start_s > 0:
        args += ["-ss", f"{start_s:.6f}"]
    if duration_s is not None:
        args += ["-t", f"{duration_s:.6f}"]
    return args


def _timeout_s(duration_s: float | None, minimum: float = 30.0, maximum: float = 300.0) -> float:
    if duration_s is None:
        return min(maximum, max(minimum, 120.0))
    return min(maximum, max(minimum, 20.0 + duration_s * 1.5))


def _run_bytes(cmd: list[str], timeout_s: float, what: str) -> subprocess.CompletedProcess[bytes]:
    _ensure_tool(cmd[0])
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError(f"无法启动 {cmd[0]}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{what} 超时（>{timeout_s:.0f}s）") from exc


def _run_text(cmd: list[str], timeout_s: float, what: str) -> tuple[int, str, str]:
    proc = _run_bytes(cmd, timeout_s, what)
    return (
        proc.returncode,
        proc.stdout.decode("utf-8", errors="replace"),
        proc.stderr.decode("utf-8", errors="replace"),
    )


def _looks_no_audio(stderr: str) -> bool:
    s = stderr.lower()
    return any(
        token in s
        for token in ("does not contain any stream", "matches no streams", "no audio", "audio: none")
    )


def _to_float(value: object) -> float | None:
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _round(value: float, digits: int = 3) -> float:
    return round(float(value), digits)


def _finite(value: float, fallback: float = 0.0) -> float:
    return float(value) if math.isfinite(value) else fallback


def probe_audio_meta(path: str | Path, start_s: float | None = None, duration_s: float | None = None) -> MediaMeta:
    """Read audio stream metadata with ffprobe; duration reflects the span."""
    p = _require_file(path)
    start, dur = _validate_span(start_s, duration_s)
    cmd = [
        _ensure_tool("ffprobe"),
        "-v", "error",
        "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,channels,bit_rate:format=duration,bit_rate",
        "-of", "json",
        str(p),
    ]
    rc, out, err = _run_text(cmd, 20.0, "ffprobe 音频探测")
    if rc != 0:
        if _looks_no_audio(err):
            raise ValueError(f"输入文件没有音频流: {p}")
        raise RuntimeError(f"ffprobe 失败（{p}）: {err.strip()[-400:]}")
    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe 输出不是合法 JSON: {exc}") from exc
    streams = data.get("streams") or []
    if not streams:
        raise ValueError(f"输入文件没有音频流: {p}")
    stream = streams[0]
    fmt = data.get("format") or {}
    full_duration = _to_float(fmt.get("duration")) or _to_float(stream.get("duration")) or 0.0
    if dur is not None:
        effective = dur if full_duration <= 0 else min(dur, max(0.0, full_duration - start))
    elif start_s is not None and full_duration > 0:
        effective = max(0.0, full_duration - start)
    else:
        effective = max(0.0, full_duration)
    bit_rate = int(_to_float(stream.get("bit_rate")) or _to_float(fmt.get("bit_rate")) or 0)
    return MediaMeta(
        path=str(p),
        duration_s=_round(effective, 3),
        sample_rate=int(_to_float(stream.get("sample_rate")) or 0),
        channels=int(_to_float(stream.get("channels")) or 0),
        codec=str(stream.get("codec_name") or "unknown"),
        bit_rate=max(0, bit_rate),
    )


def _measure_summary(text: str) -> tuple[float, float, float]:
    def last(pattern: str, what: str, inf_value: float, missing: float | None = None) -> float:
        matches = list(re.finditer(pattern, text, re.MULTILINE | re.IGNORECASE))
        if not matches:
            if missing is not None:
                return missing
            raise RuntimeError(f"无法解析 ffmpeg ebur128 摘要中的 {what}")
        token = matches[-1].group(1).strip()
        if "inf" in token.lower():
            return 120.0 if token.startswith("+") else inf_value
        val = _to_float(token)
        if val is None:
            raise RuntimeError(f"ffmpeg ebur128 返回了非法的 {what}")
        return val

    num = r"([-+]?(?:\d+(?:\.\d+)?|inf(?:inity)?))"
    integrated = last(rf"Integrated loudness:\s*\n\s*I:\s*{num}\s*LUFS", "integrated_lufs", DB_FLOOR)
    lra = last(rf"Loudness range:\s*\n\s*LRA:\s*{num}\s*LU", "LRA", 0.0, missing=0.0)
    true_peak = last(rf"True peak:\s*\n\s*Peak:\s*{num}\s*dBFS", "true_peak", DB_FLOOR)
    return integrated, true_peak, max(0.0, lra)


def _downsample_curve(values: list[float], max_points: int = MAX_CURVE_POINTS) -> list[float]:
    if len(values) <= max_points:
        return values
    step = math.ceil(len(values) / max_points)
    return [round(float(np.mean(values[i : i + step])), 2) for i in range(0, len(values), step)][:max_points]


def _curve_from_pcm(path: Path, start: float, dur: float | None) -> list[float]:
    try:
        pcm = decode_mono_pcm(path, sample_rate=8000, start_s=start, duration_s=dur)
    except (ValueError, RuntimeError):
        return []
    if pcm.size == 0:
        return []
    n = math.ceil(pcm.size / 8000)
    curve: list[float] = []
    for i in range(n):
        seg = pcm[i * 8000 : (i + 1) * 8000].astype(np.float64)
        rms = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0
        db = DB_FLOOR if rms <= 1e-6 else max(DB_FLOOR, 20.0 * math.log10(rms))
        curve.append(round(db, 2))
    return _downsample_curve(curve)


def measure_loudness(
    path: str | Path, start_s: float | None = None, duration_s: float | None = None
) -> LoudnessMetrics:
    """Measure EBU R128 loudness / true peak / LRA with ffmpeg ebur128."""
    p = _require_file(path)
    start, dur = _validate_span(start_s, duration_s)
    valid_start = start if start_s is not None else None
    cmd = [
        _ensure_tool("ffmpeg"), "-hide_banner", "-nostats", "-nostdin",
        "-threads", str(THREADS), *_span_args(valid_start, dur),
        "-i", str(p), "-vn", "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-",
    ]
    rc, out, err = _run_text(cmd, _timeout_s(dur), "ffmpeg 响度测量")
    if rc != 0:
        if _looks_no_audio(err):
            raise ValueError(f"输入文件没有音频流: {p}")
        raise RuntimeError(f"ffmpeg 响度测量失败（{p}）: {err.strip()[-400:]}")
    integrated, true_peak, lra = _measure_summary(out + "\n" + err)
    # ffmpeg 9.x may print only the summary; fall back to a per-second RMS curve.
    pairs = re.findall(r"\bt:\s*[0-9.]+.*?\bS:\s*([-+]?\d+(?:\.\d+)?)\s*LUFS", out + "\n" + err)
    if len(pairs) >= 2:
        curve = _downsample_curve([round(float(v), 2) for v in pairs])
    else:
        curve = _curve_from_pcm(p, valid_start or 0.0, dur)
    return LoudnessMetrics(
        integrated_lufs=_round(integrated, 2),
        true_peak_dbtp=_round(true_peak, 2),
        lra_lu=_round(lra, 2),
        short_term_curve=curve,
    )


def detect_silences(
    path: str | Path,
    noise_db: float = -35.0,
    min_duration_s: float = 0.4,
    start_s: float | None = None,
    duration_s: float | None = None,
) -> list[SilenceInterval]:
    """Detect silencedetect intervals, returned in source-file coordinates."""
    p = _require_file(path)
    start, dur = _validate_span(start_s, duration_s)
    if not math.isfinite(noise_db) or not math.isfinite(min_duration_s) or min_duration_s <= 0:
        raise ValueError("noise_db 必须是有限数值，min_duration_s 必须大于 0")
    meta = probe_audio_meta(p, start_s=start_s, duration_s=dur)
    slice_dur = meta.duration_s
    if slice_dur <= 0:
        return []
    valid_start = start if start_s is not None else None
    filt = f"silencedetect=noise={noise_db:g}dB:d={min_duration_s:g}"
    cmd = [
        _ensure_tool("ffmpeg"), "-hide_banner", "-nostats", "-nostdin",
        "-threads", str(THREADS), *_span_args(valid_start, dur),
        "-i", str(p), "-vn", "-af", filt, "-f", "null", "-",
    ]
    rc, out, err = _run_text(cmd, _timeout_s(dur), "ffmpeg 静音检测")
    if rc != 0:
        if _looks_no_audio(err):
            raise ValueError(f"输入文件没有音频流: {p}")
        raise RuntimeError(f"ffmpeg 静音检测失败（{p}）: {err.strip()[-400:]}")
    raw = [(m.group(1), float(m.group(2))) for m in re.finditer(r"silence_(start|end):\s*(-?[0-9.]+)", out + "\n" + err)]
    spans: list[tuple[float, float]] = []
    current: float | None = None
    for kind, val in raw:
        if kind == "start":
            if current is None:
                current = val
        elif current is not None:
            spans.append((current, val))
            current = None
    if current is not None:
        spans.append((current, slice_dur))
    result: list[SilenceInterval] = []
    for a, b in spans:
        a = max(0.0, min(a, slice_dur))
        b = max(a, min(b, slice_dur))
        if b - a + 1e-3 < min_duration_s or b <= a:
            continue
        result.append(
            SilenceInterval(
                start_s=_round(start + a),
                end_s=_round(start + b),
                duration_s=_round(b - a),
            )
        )
    return result


def decode_mono_pcm(
    path: str | Path,
    sample_rate: int = 16000,
    start_s: float | None = None,
    duration_s: float | None = None,
) -> np.ndarray:
    """Decode a (sliced) audio stream to mono float32 PCM through an ffmpeg pipe."""
    p = _require_file(path)
    if not isinstance(sample_rate, int) or sample_rate <= 0:
        raise ValueError("sample_rate 必须是正整数")
    start, dur = _validate_span(start_s, duration_s)
    valid_start = start if start_s is not None else None
    cmd = [
        _ensure_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-threads", str(THREADS), *_span_args(valid_start, dur),
        "-i", str(p), "-vn", "-ac", "1", "-ar", str(sample_rate),
        "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
    ]
    proc = _run_bytes(cmd, _timeout_s(dur), "ffmpeg PCM 解码")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")
        if _looks_no_audio(err):
            raise ValueError(f"输入文件没有音频流: {p}")
        raise RuntimeError(f"ffmpeg PCM 解码失败（{p}）: {err.strip()[-400:]}")
    raw = proc.stdout
    usable = (len(raw) // 4) * 4
    if usable == 0:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(raw[:usable], dtype="<f4").astype(np.float32, copy=True)


def _rms_windows(x: np.ndarray, win: int, hop: int) -> np.ndarray:
    if x.size == 0 or win <= 0:
        return np.zeros(0, dtype=np.float64)
    if x.size < win:
        x = np.pad(x, (0, win - x.size))
    sq = np.concatenate(([0.0], np.cumsum(x.astype(np.float64) ** 2)))
    starts = np.arange(0, x.size - win + 1, max(1, hop))
    return np.sqrt(np.maximum((sq[starts + win] - sq[starts]) / win, 0.0))


def _estimate_noise_floor(x: np.ndarray, sr: int) -> float:
    win = max(1, int(round(sr * 0.1)))
    rms = _rms_windows(x, win, max(1, win // 2))
    if rms.size == 0:
        return DB_FLOOR
    p10 = float(np.percentile(rms, 10))
    if p10 <= 1e-6:
        return DB_FLOOR
    return _round(max(DB_FLOOR, 20.0 * math.log10(p10)), 2)


def _band_hint(ratios: list[float], total: float) -> str:
    if total <= 1e-12:
        return "无明显音频能量"
    sub, low, mid, high_mid, air = ratios
    if sub >= 0.45:
        return "低频偏重（sub-bass 突出）"
    if high_mid + air >= 0.55 and high_mid >= 0.3:
        return "高频偏亮（high-mid/air 突出）"
    if low + mid >= 0.65:
        return "中频偏重（人声/主体突出）"
    if abs(sub + low - (high_mid + air)) <= 0.25 and max(ratios) < 0.55:
        return "频段较平衡"
    return "中高频偏亮"


def _band_energy(x: np.ndarray, sr: int) -> tuple[BandEnergy, np.ndarray]:
    n_fft = 1 << max(9, min(12, int(round(math.log2(max(1024, sr * 0.128))))))
    hop = n_fft // 2
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    power = np.zeros(freqs.size, dtype=np.float64)
    if x.size > 0:
        if x.size < n_fft:
            x = np.pad(x, (0, n_fft - x.size))
        frames = np.lib.stride_tricks.sliding_window_view(x, n_fft)[::hop]
        window = np.hanning(n_fft).astype(np.float64)
        for start in range(0, frames.shape[0], 256):
            block = frames[start : start + 256].astype(np.float64) * window
            spec = np.abs(np.fft.rfft(block, axis=1)) ** 2
            power += spec.sum(axis=0)
    band_power: list[float] = []
    for _, lo, hi in _BANDS:
        mask = (freqs >= lo) & (freqs <= hi if hi >= 8000 else freqs < hi)
        band_power.append(float(power[mask].sum()))
    total = sum(band_power)
    if total <= 1e-12:
        ratios = [0.0, 0.0, 0.0, 0.0, 0.0]
    else:
        ratios = [round(min(1.0, max(0.0, v / total)), 4) for v in band_power]
    band = BandEnergy(
        sub_bass_ratio=ratios[0],
        low_mid_ratio=ratios[1],
        mid_ratio=ratios[2],
        high_mid_ratio=ratios[3],
        air_ratio=ratios[4],
        summary_hint=_band_hint(ratios, total),
    )
    return band, power


def _spectral_flux(x: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, float]:
    if x.size == 0:
        return np.zeros(0), np.zeros(0), 1.0
    n_fft = 1 << max(9, min(11, int(round(math.log2(max(512, sr * 0.064))))))
    hop = max(1, n_fft // 4)
    if x.size < n_fft:
        x = np.pad(x, (0, n_fft - x.size))
    frames = np.lib.stride_tricks.sliding_window_view(x, n_fft)[::hop]
    window = np.hanning(n_fft).astype(np.float64)
    prev: np.ndarray | None = None
    flux = np.zeros(frames.shape[0], dtype=np.float64)
    for start in range(0, frames.shape[0], 256):
        block = frames[start : start + 256].astype(np.float64) * window
        spec = np.log1p(10.0 * np.abs(np.fft.rfft(block, axis=1)))
        if prev is not None:
            spec = np.vstack([prev, spec])
        diffs = np.maximum(0.0, np.diff(spec, axis=0)).sum(axis=1)
        base = start if prev is not None else start + 1
        count = min(diffs.size, flux.size - base)
        if count > 0:
            flux[base : base + count] = diffs[:count]
        prev = spec[-1:]
    times = np.arange(flux.size, dtype=np.float64) * (hop / sr)
    return flux, times, sr / hop


def _normalize(v: np.ndarray) -> np.ndarray:
    if v.size == 0:
        return v
    hi = float(v.max())
    return v / hi if hi > 1e-12 else np.zeros_like(v)


def _comb_score(norm: np.ndarray, times: np.ndarray, period: float, phases: int = 24) -> float:
    duration = float(times[-1]) if times.size else 0.0
    if duration <= 0 or period <= 0:
        return 0.0
    count = max(1, int(duration / period) + 1)
    grid = np.arange(count, dtype=np.float64)[:, None] * period
    grid = grid + np.linspace(0.0, period, phases, endpoint=False)[None, :]
    vals = np.interp(grid.ravel(), times, norm, left=0.0, right=0.0).reshape(grid.shape)
    return float(vals.mean(axis=0).max())


def _estimate_bpm(flux: np.ndarray, times: np.ndarray) -> tuple[float, float]:
    if flux.size < 8 or times.size != flux.size or float(flux.max()) <= 1e-12:
        return 0.0, 0.0
    scale = float(np.percentile(flux, 95))
    if scale <= 1e-12:
        return 0.0, 0.0
    # Clip isolated boundary spikes so one transient cannot win the comb score.
    norm = np.clip(flux / scale, 0.0, 1.5)
    baseline = float(np.median(norm))

    def evaluate(bpms: np.ndarray) -> np.ndarray:
        return np.array([_comb_score(norm, times, 60.0 / float(b)) for b in bpms], dtype=np.float64)

    coarse = np.arange(60.0, 180.0001, 0.5)
    scores = evaluate(coarse)
    best_idx = int(np.argmax(scores))
    best = float(scores[best_idx])
    if best <= max(0.02, baseline + 0.03):
        return 0.0, 0.0
    candidate = float(coarse[best_idx])
    # Prefer the 2x harmonic when a sparser 60/90 BPM comb ties with it
    # (60 BPM grids can skip every other pulse of a 120 BPM pattern).
    if candidate <= 90.0:
        double_score = _comb_score(norm, times, 60.0 / (candidate * 2.0))
        if double_score >= 0.90 * best:
            candidate *= 2.0
    fine = np.arange(max(60.0, candidate - 0.75), min(180.0, candidate + 0.75) + 0.001, 0.05)
    fine_scores = evaluate(fine)
    best_fine = float(fine_scores.max())
    bpm = float(fine[int(np.argmax(fine_scores))])
    confidence = float(np.clip((best_fine - baseline) / max(1e-6, 1.0 - baseline), 0.0, 1.0))
    return _round(bpm, 2), round(confidence, 4)


def _pick_onsets(flux: np.ndarray, times: np.ndarray, offset: float, duration: float) -> list[float]:
    if flux.size < 3 or float(flux.max()) <= 1e-12:
        return []
    hi = float(np.percentile(flux, 99))
    med = float(np.median(flux))
    threshold = max(med + 0.15 * (hi - med), 0.08 * float(flux.max()))
    candidates: list[tuple[float, float]] = []
    for i in range(1, flux.size - 1):
        if flux[i] > threshold and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]:
            candidates.append((float(flux[i]), float(times[i])))
    chosen: list[float] = []
    for _, t in sorted(candidates, key=lambda item: -item[0]):
        if all(abs(t - prev) >= 0.08 for prev in chosen):
            chosen.append(t)
    if len(chosen) > MAX_ONSETS:
        chosen = sorted(chosen)[:: max(1, len(chosen) // MAX_ONSETS)][:MAX_ONSETS]
    out = sorted(_round(offset + min(max(t, 0.0), duration)) for t in chosen)
    return [min(offset + duration, max(offset, t)) for t in out]


def _beat_grid(flux: np.ndarray, times: np.ndarray, frame_rate: float, bpm: float, offset: float, duration: float) -> list[float]:
    if bpm <= 0 or flux.size < 2 or frame_rate <= 0 or duration <= 0:
        return []
    period = 60.0 / bpm
    norm = _normalize(flux)
    best_phase, best_score = 0.0, -1.0
    for phase in np.linspace(0.0, period, 64, endpoint=False):
        grid = np.arange(phase, duration, period)
        if grid.size == 0:
            continue
        score = float(np.interp(grid, times, norm, left=0.0, right=0.0).sum())
        if score > best_score:
            best_phase, best_score = float(phase), score
    beats = np.arange(best_phase, duration + 1e-9, period)
    if beats.size > MAX_BEATS:
        idx = np.linspace(0, beats.size - 1, MAX_BEATS).round().astype(int)
        beats = beats[idx]
    result = sorted({_round(offset + float(t)) for t in beats if 0.0 <= t <= duration})
    return [min(offset + duration, max(offset, t)) for t in result]


def _highlights(
    x: np.ndarray, sr: int, flux: np.ndarray, flux_times: np.ndarray, offset: float, duration: float, top_n: int
) -> list[HighlightWindow]:
    if top_n <= 0 or x.size == 0 or duration <= 0:
        return []
    hop_s = 0.1
    win = max(1, int(round(sr * 0.2)))
    hop = max(1, int(round(sr * hop_s)))
    rms = _rms_windows(x, win, hop)
    if rms.size == 0:
        return []
    rms_times = np.arange(rms.size, dtype=np.float64) * (hop / sr)
    f = np.interp(rms_times, flux_times, _normalize(flux), left=0.0, right=0.0)
    kernel = max(1, int(round(0.5 / hop_s)))
    f_smooth = np.convolve(f, np.ones(kernel) / kernel, mode="same")
    rms_db = 20.0 * np.log10(np.maximum(rms, 1e-7))
    p10, p95 = float(np.percentile(rms_db, 10)), float(np.percentile(rms_db, 95))
    rms_norm = np.clip((rms_db - p10) / (p95 - p10), 1e-9, 1.0) if p95 - p10 > 1e-6 else np.zeros_like(rms_db)
    fp10, fp95 = float(np.percentile(f_smooth, 10)), float(np.percentile(f_smooth, 95))
    f_norm = np.clip((f_smooth - fp10) / (fp95 - fp10), 0.0, 1.0) if fp95 - fp10 > 1e-6 else np.zeros_like(f_smooth)
    combined = 0.75 * rms_norm + 0.25 * f_norm
    min_w = min(5.0, duration)
    max_w = min(15.0, duration)
    window_s = min(max_w, max(min_w, duration * 0.12))
    window_frames = max(1, min(rms.size, int(round(window_s / hop_s))))
    last_start = max(0, rms.size - window_frames)
    step = max(1, int(round(0.25 / hop_s)))
    starts = list(range(0, last_start + 1, step))
    if starts[-1] != last_start:
        starts.append(last_start)
    csum = np.concatenate(([0.0], np.cumsum(combined)))
    scored = [(float((csum[s + window_frames] - csum[s]) / window_frames), s) for s in starts]
    windows: list[tuple[float, int, int]] = []
    for score, s in sorted(scored, key=lambda item: -item[0]):
        e = s + window_frames
        if any(not (e <= a or s >= b) for _, a, b in windows):
            continue
        windows.append((score, s, e))
        if len(windows) >= top_n:
            break
    out: list[HighlightWindow] = []
    for score, s, e in windows:
        start_local = s * hop_s
        end_local = min(duration, start_local + window_frames * hop_s)
        seg = x[int(start_local * sr) : int(end_local * sr)].astype(np.float64)
        mean_db = DB_FLOOR if seg.size == 0 else max(DB_FLOOR, 20.0 * math.log10(max(1e-7, float(np.sqrt(np.mean(seg * seg))))))
        peak = float(np.clip(np.max(combined[s:e]), 0.0, 1.0))
        out.append(
            HighlightWindow(
                start_s=_round(offset + start_local),
                end_s=_round(offset + end_local),
                mean_rms_db=_round(mean_db, 2),
                peak_score=_round(peak, 4),
            )
        )
    return out


def analyze_pcm(samples: np.ndarray, sample_rate: int, start_offset_s: float = 0.0) -> PcmFeatures:
    """Extract noise floor, band energy, onsets, BPM, beats and highlights from PCM."""
    if not isinstance(sample_rate, int) or sample_rate <= 0:
        raise ValueError("sample_rate 必须是正整数")
    if not math.isfinite(start_offset_s) or start_offset_s < 0:
        raise ValueError("start_offset_s 必须是非负有限数值")
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size == 0:
        return PcmFeatures(
            noise_floor_dbfs=DB_FLOOR,
            band_energy=BandEnergy(
                sub_bass_ratio=0.0, low_mid_ratio=0.0, mid_ratio=0.0,
                high_mid_ratio=0.0, air_ratio=0.0, summary_hint="无明显音频能量",
            ),
            bpm=0.0, bpm_confidence=0.0, beat_times_s=[], onsets_s=[], highlights=[],
        )
    x = np.nan_to_num(x, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)
    duration = x.size / sample_rate
    noise_floor = _estimate_noise_floor(x, sample_rate)
    band, _ = _band_energy(x, sample_rate)
    flux, flux_times, frame_rate = _spectral_flux(x, sample_rate)
    bpm, confidence = _estimate_bpm(flux, flux_times)
    onsets = _pick_onsets(flux, flux_times, float(start_offset_s), duration)
    beats = _beat_grid(flux, flux_times, frame_rate, bpm, float(start_offset_s), duration)
    highlights = _highlights(x, sample_rate, flux, flux_times, float(start_offset_s), duration, 3)
    return PcmFeatures(
        noise_floor_dbfs=noise_floor,
        band_energy=band,
        bpm=bpm,
        bpm_confidence=confidence,
        beat_times_s=beats,
        onsets_s=onsets,
        highlights=highlights,
    )


def analyze_audio(
    path: str | Path,
    start_s: float | None = None,
    duration_s: float | None = None,
    noise_db: float = -35.0,
    min_silence_s: float = 0.4,
    max_highlights: int = 3,
) -> AudioReport:
    """Run the full local auditory report for a file or slice."""
    started = time.perf_counter()
    p = _require_file(path)
    start, dur = _validate_span(start_s, duration_s)
    if max_highlights < 0:
        raise ValueError("max_highlights 不能为负数")
    meta = probe_audio_meta(p, start_s=start_s, duration_s=dur)
    loudness = measure_loudness(p, start_s=start_s, duration_s=dur)
    silences = detect_silences(p, noise_db=noise_db, min_duration_s=min_silence_s, start_s=start_s, duration_s=dur)
    pcm = decode_mono_pcm(p, sample_rate=16000, start_s=start_s, duration_s=dur)
    features = analyze_pcm(pcm, 16000, start_offset_s=start)
    highlights = features.highlights[:max_highlights]
    return AudioReport(
        schema_version="1.0",
        meta=meta,
        loudness=loudness,
        noise_floor_dbfs=features.noise_floor_dbfs,
        silences=silences,
        band_energy=features.band_energy,
        bpm=features.bpm,
        bpm_confidence=features.bpm_confidence,
        beat_times_s=features.beat_times_s,
        onsets_s=features.onsets_s,
        highlights=highlights,
        elapsed_s=_round(time.perf_counter() - started, 3),
    )


def format_summary(report: AudioReport) -> str:
    """Human-readable Chinese summary of an AudioReport."""
    m, l, b = report.meta, report.loudness, report.band_energy
    beats = f"{report.bpm:.2f} BPM (置信度 {report.bpm_confidence:.2f})"
    highlights = "; ".join(
        f"{h.start_s:.1f}-{h.end_s:.1f}s ({h.mean_rms_db:.1f} dBFS)"
        for h in report.highlights
    ) or "无"
    return (
        f"媒体听觉感知摘要\n"
        f"- 文件: {m.path}\n"
        f"- 时长: {m.duration_s:.2f}s | 采样率: {m.sample_rate} Hz | 声道: {m.channels} | 编码: {m.codec}\n"
        f"- 响度: I {l.integrated_lufs:.2f} LUFS | TP {l.true_peak_dbtp:.2f} dBTP | LRA {l.lra_lu:.2f} LU\n"
        f"- 底噪: {report.noise_floor_dbfs:.2f} dBFS | 静音段: {len(report.silences)} 个\n"
        f"- 节拍: {beats} | 节拍点: {len(report.beat_times_s)} | 强起音: {len(report.onsets_s)}\n"
        f"- 频段: 低频 {b.sub_bass_ratio + b.low_mid_ratio:.1%} / 中频 {b.mid_ratio:.1%} / 高频 {b.high_mid_ratio + b.air_ratio:.1%} | {b.summary_hint}\n"
        f"- 高光片段: {highlights}\n"
        f"- 分析耗时: {report.elapsed_s:.3f}s"
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sixthsense_media.audio", description="SixthSense 本地听觉感知")
    sub = parser.add_subparsers(dest="command", required=True)
    analyze = sub.add_parser("analyze", help="分析音频/视频的听觉特征")
    analyze.add_argument("input")
    analyze.add_argument("--start", type=float, default=None, help="起始秒")
    analyze.add_argument("--duration", type=float, default=None, help="持续秒数")
    analyze.add_argument("--out", default=None, help="输出 JSON 路径")
    analyze.add_argument("--noise-db", type=float, default=-35.0, help="静音阈值 dB")
    analyze.add_argument("--min-silence", type=float, default=0.4, help="最短静音秒数")
    analyze.add_argument("--max-highlights", type=int, default=3)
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
        report = analyze_audio(
            args.input,
            start_s=args.start,
            duration_s=args.duration,
            noise_db=args.noise_db,
            min_silence_s=args.min_silence,
            max_highlights=args.max_highlights,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, FileNotFoundError) else 1
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2, allow_nan=False)
        out.write_text(payload + "\n", encoding="utf-8")
        print(format_summary(report))
        print(f"已写入: {out}")
    else:
        print(format_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())