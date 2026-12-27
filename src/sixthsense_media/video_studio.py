"""Integrated Video Editing & DaVinci Resolve Studio Engine for SixthSense v2."""

from __future__ import annotations

import concurrent.futures
import http.client
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from sixthsense_desktop.safety import is_sensitive_file_path

DEFAULT_STUDIO_OUT = Path(
    os.environ.get("SIXTHSENSE_STUDIO_OUT", str(Path.home() / ".sixthsense" / "studio_out"))
)
_DVC_SCRIPT_ENV = os.environ.get("SIXTHSENSE_DVC_PROGRESS_SCRIPT", "").strip()
DVC_PROGRESS_SCRIPT: Path | None = Path(_DVC_SCRIPT_ENV).expanduser() if _DVC_SCRIPT_ENV else None
MAX_FFMPEG_THREADS = 8

_DVC_MOD_LOCK = threading.Lock()
_DVC_MOD: Any = None


class _KeepAliveResolveClient:
    """Thread-safe HTTP/1.1 Keep-Alive client to DaVinci Resolve CursorBridge (127.0.0.1:9876)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 9876, timeout: float = 15.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None

    def request(self, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        path = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        body_bytes: bytes | None = None
        headers: dict[str, str] = {"Connection": "keep-alive"}
        if method.upper() == "GET" and payload:
            qs = urllib.parse.urlencode({k: v for k, v in payload.items() if v is not None})
            if qs:
                path = f"{path}?{qs}"
        elif payload is not None:
            body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body_bytes))

        with self._lock:
            for attempt in range(2):
                if self._conn is None:
                    self._conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
                try:
                    self._conn.request(method.upper(), path, body=body_bytes, headers=headers)
                    resp = self._conn.getresponse()
                    raw = resp.read().decode("utf-8", errors="replace")
                    parsed = json.loads(raw) if raw.strip() else {}
                    return {"ok": 200 <= resp.status < 300, "status": resp.status, "data": parsed}
                except (OSError, http.client.HTTPException, ValueError) as exc:
                    try:
                        if self._conn is not None:
                            self._conn.close()
                    except Exception:
                        pass
                    self._conn = None
                    if attempt == 1:
                        return {
                            "ok": False,
                            "error": f"DaVinci Resolve CursorBridge (127.0.0.1:{self.port}) 未连接: {exc}",
                            "hint": "请在 DaVinci Resolve 顶部菜单点击 Workspace -> Scripts -> CursorBridge 启动本地桥。",
                        }
        return {"ok": False, "error": "unreachable"}


_RESOLVE_BRIDGE = _KeepAliveResolveClient()


def _find_ffbin(name: str) -> str:
    ff_dir = os.environ.get("SIXTHSENSE_FFMPEG_DIR", "").strip()
    if ff_dir:
        preferred = Path(ff_dir) / (f"{name}.exe" if os.name == "nt" else name)
        if preferred.is_file():
            return str(preferred)
    hit = shutil.which(name)
    if hit:
        return hit
    raise FileNotFoundError(f"未找到 {name}（请确认已安装 FFmpeg 并加入 PATH 或设置 SIXTHSENSE_FFMPEG_DIR）")


def _load_dvc_studio() -> Any:
    global _DVC_MOD
    with _DVC_MOD_LOCK:
        if _DVC_MOD is not None:
            return _DVC_MOD
        if DVC_PROGRESS_SCRIPT is None or not DVC_PROGRESS_SCRIPT.is_file():
            raise FileNotFoundError(
                "未配置或未找到进度条渲染脚本（请通过环境变量 SIXTHSENSE_DVC_PROGRESS_SCRIPT 指定路径）"
            )
        spec = importlib.util.spec_from_file_location("dvc_concert_progress_studio", DVC_PROGRESS_SCRIPT)
        if spec is None or spec.loader is None:
            raise RuntimeError("无法加载 concert_progress_studio 模块")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        _DVC_MOD = mod
        return mod


def _safe_out_dir(output_dir: str = "") -> Path:
    out = Path(output_dir).resolve() if output_dir.strip() else DEFAULT_STUDIO_OUT
    if is_sensitive_file_path(str(out)):
        raise PermissionError(f"拒绝写入敏感系统路径: {out}")
    out.mkdir(parents=True, exist_ok=True)
    return out


def _guard_media_path(path_str: str, *, must_exist: bool = True) -> Path:
    if not path_str or not path_str.strip():
        raise ValueError("缺少媒体文件路径参数")
    p = Path(path_str).resolve()
    if is_sensitive_file_path(str(p)):
        raise PermissionError(f"路径位于受保护敏感目录: {p}")
    if must_exist and not p.is_file():
        raise FileNotFoundError(f"媒体文件不存在: {p}")
    return p


def _parse_fps(rate_str: str) -> float:
    if not rate_str or rate_str == "0/0":
        return 0.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        d = float(den)
        return round(float(num) / d, 4) if d else 0.0
    return round(float(rate_str), 4)


def probe_media(input_path: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    src = _guard_media_path(input_path, must_exist=True)
    ffprobe = _find_ffbin("ffprobe")
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(src)],
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=True,
    )
    info = json.loads(proc.stdout or "{}")
    fmt = info.get("format") or {}
    streams = info.get("streams") or []
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})
    duration = float(fmt.get("duration") or v_stream.get("duration") or 0.0)
    fps = _parse_fps(str(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "0/0"))
    frames = int(v_stream.get("nb_frames") or round(duration * fps))
    est_14mbps_mb = round((14320.0 * duration) / 8.0 / 1024.0, 2) if duration > 0 else 0.0
    return {
        "ok": True,
        "action": "probe",
        "path": str(src),
        "size_mb": round(src.stat().st_size / (1024.0 * 1024.0), 3),
        "duration_sec": round(duration, 3),
        "width": int(v_stream.get("width") or 0),
        "height": int(v_stream.get("height") or 0),
        "fps": fps,
        "frame_count": frames,
        "video_codec": v_stream.get("codec_name"),
        "pix_fmt": v_stream.get("pix_fmt"),
        "audio_codec": a_stream.get("codec_name"),
        "sample_rate": int(a_stream.get("sample_rate") or 0),
        "channels": int(a_stream.get("channels") or 0),
        "est_dvc_1440p_h265_mb": est_14mbps_mb,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def trim_media(
    input_path: str,
    *,
    start_sec: float = 0.0,
    end_sec: float = 0.0,
    duration_sec: float = 0.0,
    output_path: str = "",
    stream_copy: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    src = _guard_media_path(input_path, must_exist=True)
    dur = duration_sec if duration_sec > 0 else (end_sec - start_sec if end_sec > start_sec else 0.0)
    if dur <= 0:
        raise ValueError("trim 需要指定正数 duration_sec 或 end_sec > start_sec")
    if output_path.strip():
        dst = _guard_media_path(output_path, must_exist=False)
        dst.parent.mkdir(parents=True, exist_ok=True)
    else:
        dst = _safe_out_dir() / f"{src.stem}_trim_{int(start_sec)}s_{int(dur)}s{src.suffix}"
    if dst.resolve() == src.resolve():
        raise ValueError("output_path 不能覆盖输入源文件")

    ffmpeg = _find_ffbin("ffmpeg")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    if stream_copy:
        cmd += ["-ss", f"{start_sec:.3f}", "-i", str(src), "-t", f"{dur:.3f}", "-c", "copy", str(dst)]
    else:
        cmd += [
            "-ss", f"{start_sec:.3f}", "-i", str(src), "-t", f"{dur:.3f}",
            "-threads", str(MAX_FFMPEG_THREADS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k", str(dst),
        ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8", timeout=600)
    return {
        "ok": True, "action": "trim", "output_path": str(dst), "stream_copy": stream_copy,
        "size_mb": round(dst.stat().st_size / (1024.0 * 1024.0), 3),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def concat_media(input_paths: list[str], *, output_path: str = "") -> dict[str, Any]:
    t0 = time.perf_counter()
    if len(input_paths) < 2:
        raise ValueError("concat 至少需要 2 个视频片段")
    srcs = [_guard_media_path(p, must_exist=True) for p in input_paths]
    out_dir = _safe_out_dir()
    dst = _guard_media_path(output_path, must_exist=False) if output_path.strip() else (out_dir / f"{srcs[0].stem}_concat_{len(srcs)}clips{srcs[0].suffix}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    list_file = out_dir / f".concat_{os.getpid()}_{int(time.time() * 1000)}.txt"
    try:
        esc_quote = "'\\''"
        lines = [f"file '{str(p).replace(chr(39), esc_quote)}'" for p in srcs]
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ffmpeg = _find_ffbin("ffmpeg")
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(dst)],
            check=True, capture_output=True, text=True, encoding="utf-8", timeout=600,
        )
    finally:
        list_file.unlink(missing_ok=True)
    return {
        "ok": True, "action": "concat", "clips_merged": len(srcs), "output_path": str(dst),
        "size_mb": round(dst.stat().st_size / (1024.0 * 1024.0), 3),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def audio_master(
    input_path: str,
    *,
    output_path: str = "",
    audio_only: bool = False,
    loudnorm_14lufs: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    src = _guard_media_path(input_path, must_exist=True)
    out_dir = _safe_out_dir()
    ext = ".m4a" if audio_only else src.suffix
    dst = _guard_media_path(output_path, must_exist=False) if output_path.strip() else (out_dir / f"{src.stem}_{'audio' if audio_only else 'loudnorm-14'}{ext}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _find_ffbin("ffmpeg")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-threads", str(MAX_FFMPEG_THREADS), "-i", str(src)]
    cmd += ["-vn"] if audio_only else ["-c:v", "copy"]
    if loudnorm_14lufs:
        cmd += ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"]
    cmd += ["-c:a", "aac", "-b:a", "320k", "-ar", "48000", str(dst)]
    subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8", timeout=900)
    return {
        "ok": True, "action": "audio_master", "output_path": str(dst),
        "loudnorm_14lufs": loudnorm_14lufs, "audio_only": audio_only,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def generate_dvc_progress_pack(
    *,
    chapters_text: str = "",
    chapters_path: str = "",
    duration_sec: float = 0.0,
    width: int = 2560,
    height: int = 1440,
    fps: float = 29.97,
    theme: str = "cyan_glass",
    output_dir: str = "",
) -> dict[str, Any]:
    t0 = time.perf_counter()
    cps = _load_dvc_studio()
    out_dir = _safe_out_dir(output_dir)
    raw_text = chapters_text.strip()
    if not raw_text and chapters_path.strip():
        raw_text = _guard_media_path(chapters_path, must_exist=True).read_text(encoding="utf-8")
    segments = cps.parse_chapters_text(raw_text, duration_sec=duration_sec if duration_sec > 0 else None) if raw_text else cps.default_segments()
    if not segments:
        raise ValueError("未能从章节文本解析出有效段落")
    warnings = cps.audit_segments(segments)
    global_out = max(1, int(round(duration_sec * fps)) - 1) if duration_sec > 0 else 166605
    png_path = out_dir / f"progress_overlay_{theme}.png"
    setting_path = out_dir / f"fusion_lite_{theme}.setting"
    preview_path = out_dir / f"preview_{theme}.html"
    cps.render_overlay_png(segments, png_path, width=width, height=height, theme_name=theme, supersample=2)
    setting_path.write_text(cps.build_fusion_lite_setting(png_path, global_out=global_out, width=width, height=height, theme_name=theme), encoding="utf-8")
    preview_path.write_text(cps.render_preview_html(segments, theme_name=theme), encoding="utf-8")
    return {
        "ok": True, "action": "progress_overlay", "theme": theme, "segment_count": len(segments),
        "audit_warnings": warnings, "overlay_png": str(png_path), "fusion_setting": str(setting_path),
        "preview_html": str(preview_path), "global_out_frame": global_out,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def burn_dvc_progress_video(
    input_path: str,
    *,
    chapters_text: str = "",
    chapters_path: str = "",
    theme: str = "cyan_glass",
    output_path: str = "",
) -> dict[str, Any]:
    t0 = time.perf_counter()
    meta = probe_media(input_path)
    src = Path(meta["path"])
    w = int(meta["width"]) or 1920
    h = int(meta["height"]) or 1080
    dur = max(0.1, float(meta["duration_sec"]))
    out_dir = _safe_out_dir()
    pack = generate_dvc_progress_pack(
        chapters_text=chapters_text, chapters_path=chapters_path, duration_sec=dur,
        width=w, height=h, fps=float(meta["fps"]) or 30.0, theme=theme, output_dir=str(out_dir),
    )
    dst = _guard_media_path(output_path, must_exist=False) if output_path.strip() else (out_dir / f"{src.stem}_with_{theme}_bar.mp4")
    dst.parent.mkdir(parents=True, exist_ok=True)
    cps = _load_dvc_studio()
    th_obj = cps.THEMES.get(theme, cps.THEMES["cyan_glass"])
    tr, tg, tb = th_obj.track_rgb
    fr, fg, fb = th_obj.fill_rgb
    bar_w = int(round(w * 0.98))
    bar_h = max(16, int(round(h * 0.028)))
    bar_x = (w - bar_w) // 2
    bar_y = max(0, int(round(h * (1.0 - 0.020) - bar_h * 0.5)))
    filter_complex = (
        f"[0:v]drawbox=x={bar_x}:y={bar_y}:w={bar_w}:h={bar_h}:color=0x{tr:02X}{tg:02X}{tb:02X}@{th_obj.track_alpha:.2f}:t=fill[bg];"
        f"color=c=0x{fr:02X}{fg:02X}{fb:02X}@0.95:s={bar_w}x{bar_h}[fillsrc];"
        f"[bg][fillsrc]overlay=x='{bar_x}-{bar_w}+({bar_w}*t/{dur:.4f})':y={bar_y}:shortest=1[prog];"
        f"[prog][1:v]overlay=0:0"
    )
    ffmpeg = _find_ffbin("ffmpeg")
    subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-threads", str(MAX_FFMPEG_THREADS),
            "-i", str(src), "-i", pack["overlay_png"], "-filter_complex", filter_complex,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "copy", str(dst),
        ],
        check=True, capture_output=True, text=True, encoding="utf-8", timeout=1800,
    )
    return {
        "ok": True, "action": "burn_overlay", "output_path": str(dst),
        "size_mb": round(dst.stat().st_size / (1024.0 * 1024.0), 3),
        "overlay_pack": pack, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def build_keyframes_sheet(
    input_path: str,
    *,
    count: int = 8,
    cols: int = 4,
    output_dir: str = "",
) -> dict[str, Any]:
    t0 = time.perf_counter()
    meta = probe_media(input_path)
    src = Path(meta["path"])
    dur = max(0.2, float(meta["duration_sec"]))
    n_frames = max(1, min(24, int(count)))
    out_dir = _safe_out_dir(output_dir) / f"{src.stem}_sheet"
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = _find_ffbin("ffmpeg")

    def _grab(idx: int) -> tuple[int, float, Path]:
        ts = round(dur * (idx + 0.5) / n_frames, 3)
        fp = out_dir / f"kf_{idx + 1:02d}.jpg"
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-ss", f"{ts:.3f}",
                "-threads", "2", "-i", str(src), "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "3", str(fp),
            ],
            check=True, capture_output=True, timeout=60,
        )
        return idx, ts, fp

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        grabbed = sorted(pool.map(_grab, range(n_frames)), key=lambda x: x[0])

    thumbs = [Image.open(fp).convert("RGB") for _, _, fp in grabbed if fp.is_file()]
    if not thumbs:
        raise RuntimeError("未能抽取到任何关键帧画面")
    tw, th = thumbs[0].size
    c = max(1, min(cols, len(thumbs)))
    r = (len(thumbs) + c - 1) // c
    sheet = Image.new("RGB", (c * tw, r * th), (12, 15, 22))
    draw = ImageDraw.Draw(sheet)
    for idx, im in enumerate(thumbs):
        gx, gy = (idx % c) * tw, (idx // c) * th
        sheet.paste(im, (gx, gy))
        ts = grabbed[idx][1]
        draw.rectangle([gx + 6, gy + 6, gx + 86, gy + 26], fill=(0, 0, 0))
        draw.text((gx + 12, gy + 10), f"{int(ts // 60):02d}:{ts % 60:04.1f}", fill=(56, 189, 248))
        im.close()
    sheet_path = out_dir / "contact_sheet.jpg"
    sheet.save(sheet_path, format="JPEG", quality=85)
    return {
        "ok": True, "action": "keyframes_sheet", "frame_count": len(thumbs),
        "contact_sheet": str(sheet_path), "frames_dir": str(out_dir),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def resolve_concert_master_preset(
    *,
    output_path: str = "",
    width: int = 2560,
    height: int = 1440,
    fps: str = "29.97",
    video_kbps: int = 14000,
) -> dict[str, Any]:
    dst = Path(output_path).resolve() if output_path.strip() else (_safe_out_dir() / "resolve_master.mp4")
    settings_payload = {
        "TargetDir": str(dst.parent), "CustomName": dst.stem,
        "FormatWidth": width, "FormatHeight": height, "FrameRate": fps,
        "VideoQuality": video_kbps, "AudioCodec": "aac", "AudioBitDepth": 16,
        "AudioSampleRate": 48000, "ExportVideo": True, "ExportAudio": True,
    }
    fmt_res = _RESOLVE_BRIDGE.request("POST", "/render/format-codec", {"format": "mp4", "codec": "H265"})
    set_res = _RESOLVE_BRIDGE.request("POST", "/render/settings", {"settings": settings_payload})
    return {
        "ok": bool(fmt_res.get("ok") and set_res.get("ok")),
        "action": "resolve_concert_master",
        "target_file": str(dst),
        "format_codec_response": fmt_res,
        "render_settings_response": set_res,
    }


def run_video_studio(
    action: str,
    *,
    input_path: str = "",
    input_paths: list[str] | None = None,
    output_path: str = "",
    output_dir: str = "",
    start_sec: float = 0.0,
    end_sec: float = 0.0,
    duration_sec: float = 0.0,
    stream_copy: bool = True,
    chapters_text: str = "",
    chapters_path: str = "",
    theme: str = "cyan_glass",
    width: int = 2560,
    height: int = 1440,
    fps: float = 29.97,
    count: int = 8,
    audio_only: bool = False,
    loudnorm_14lufs: bool = True,
    resolve_method: str = "GET",
    resolve_endpoint: str = "/status",
    resolve_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    act = (action or "").strip().lower()
    try:
        if act == "probe":
            return probe_media(input_path)
        if act == "trim":
            return trim_media(input_path, start_sec=start_sec, end_sec=end_sec, duration_sec=duration_sec, output_path=output_path, stream_copy=stream_copy)
        if act == "concat":
            return concat_media(list(input_paths or []), output_path=output_path)
        if act == "audio_master":
            return audio_master(input_path, output_path=output_path, audio_only=audio_only, loudnorm_14lufs=loudnorm_14lufs)
        if act == "progress_overlay":
            return generate_dvc_progress_pack(chapters_text=chapters_text, chapters_path=chapters_path, duration_sec=duration_sec, width=width, height=height, fps=fps, theme=theme, output_dir=output_dir)
        if act == "burn_overlay":
            return burn_dvc_progress_video(input_path, chapters_text=chapters_text, chapters_path=chapters_path, theme=theme, output_path=output_path)
        if act == "keyframes_sheet":
            return build_keyframes_sheet(input_path, count=count, output_dir=output_dir)
        if act == "resolve_status":
            return _RESOLVE_BRIDGE.request("GET", "/status")
        if act == "resolve_call":
            return _RESOLVE_BRIDGE.request(resolve_method, resolve_endpoint, resolve_payload)
        if act == "resolve_concert_master":
            return resolve_concert_master_preset(output_path=output_path, width=width, height=height, fps=f"{fps:g}")
        return {
            "ok": False,
            "error": f"不支持的 video_studio action: {action!r}（支持: probe, trim, concat, audio_master, progress_overlay, burn_overlay, keyframes_sheet, resolve_status, resolve_call, resolve_concert_master）",
        }
    except PermissionError as exc:
        return {"ok": False, "blocked_sensitive": True, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "action": act, "error": f"{type(exc).__name__}: {exc}"}
