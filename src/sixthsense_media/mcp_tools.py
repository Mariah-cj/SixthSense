"""Read-only and studio SixthSense media MCP tools."""

from __future__ import annotations

import asyncio
import math
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Iterator

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from sixthsense_media import analyze_audio, analyze_media, analyze_visual, transcribe_media

from .video_studio import run_video_studio

TOOL_NAMES = (
    "sixthsense_analyze_audio",
    "sixthsense_analyze_visual",
    "sixthsense_analyze_media",
    "sixthsense_transcribe_media",
    "sixthsense_video_studio",
)


def _number(value: object, name: str) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是数字；请传入有效的有限数值") from None
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数值；请传入有效的有限数值")
    return number


@contextmanager
def _state_guard(tool_name: str, task: str, state: str = "listening") -> Iterator[None]:
    """Optional state hook preserved as lightweight context manager."""
    _ = (tool_name, task, state)
    yield


def _validate_args(
    path: str,
    start_s: float | None = None,
    duration_s: float | None = None,
    *,
    noise_db: float = -35.0,
    min_silence_s: float = 0.4,
    scene_threshold: float = 0.35,
    sample_fps: float = 1.0,
    max_keyframes: int = 8,
    sheet_dir: str | None = None,
) -> Path:
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path 不能为空；请传入本地媒体文件路径（例如 clip.mp4）")
    raw = path.strip()
    if "://" in raw:
        raise ValueError("path 仅支持本地媒体文件，不支持 URL；请先下载到本地再传入文件路径")
    p = Path(raw).expanduser()
    if not p.exists():
        raise ValueError(f"path 不存在：{raw}；请检查路径拼写并传入存在的本地媒体文件")
    if not p.is_file():
        raise ValueError(f"path 必须是本地媒体文件（不是目录）：{raw}；请传入具体文件名")
    p = p.resolve()
    if start_s is not None and _number(start_s, "start_s") < 0:
        raise ValueError("start_s 必须 >= 0；请改为 0 或正数（例如 start_s=0）")
    if duration_s is not None and _number(duration_s, "duration_s") <= 0:
        raise ValueError("duration_s 必须 > 0；请传入正数秒数（例如 duration_s=10）或省略")
    _number(noise_db, "noise_db")
    if _number(min_silence_s, "min_silence_s") <= 0:
        raise ValueError("min_silence_s 必须 > 0；请传入正数秒数（例如 min_silence_s=0.4）")
    threshold = _number(scene_threshold, "scene_threshold")
    if not 0.0 < threshold <= 1.0:
        raise ValueError("scene_threshold 必须在 (0, 1] 范围内；请改为 0.35 等 (0, 1] 数值")
    if _number(sample_fps, "sample_fps") <= 0:
        raise ValueError("sample_fps 必须 > 0；请改为 1.0 等正数")
    if int(max_keyframes) < 0:
        raise ValueError("max_keyframes 不能为负数；请传入 0 或正整数")
    if sheet_dir is not None:
        if not isinstance(sheet_dir, str) or not sheet_dir.strip():
            raise ValueError("sheet_dir 不能为空；请传入独立输出目录或省略")
        out_dir = Path(sheet_dir.strip()).expanduser().resolve()
        if out_dir == p.parent:
            raise ValueError("sheet_dir 不能与输入媒体文件所在目录相同；请改用独立输出目录（防止写入只读媒体目录）")
        if out_dir.exists() and not out_dir.is_dir():
            raise ValueError(f"sheet_dir 必须是目录：{sheet_dir}；请传入目录路径或省略")
    return p


def register_media_tools(server: FastMCP) -> list[str]:
    """Register SixthSense audio/visual perception, planning, rendering & video studio tools."""
    ro = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    rw = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)

    @server.tool(annotations=ro)
    async def sixthsense_analyze_audio(
        path: Annotated[str, Field(description="Local audio or video file path to inspect.")],
        start_s: Annotated[float | None, Field(description="Optional start offset in seconds (>= 0).")] = None,
        duration_s: Annotated[float | None, Field(description="Optional duration window in seconds (> 0).")] = None,
        noise_db: Annotated[float, Field(description="Silence detection threshold in dB (default -35.0).")] = -35.0,
        min_silence_s: Annotated[float, Field(description="Minimum silence segment duration in seconds (default 0.4).")] = 0.4,
    ) -> dict[str, Any]:
        """Read-only: analyze loudness, silences, rhythm, highlights and band energy of a local media file."""
        p = _validate_args(path, start_s, duration_s, noise_db=noise_db, min_silence_s=min_silence_s)
        report = await asyncio.to_thread(
            analyze_audio, p, start_s=start_s, duration_s=duration_s,
            noise_db=noise_db, min_silence_s=min_silence_s,
        )
        return report.model_dump(mode="json")

    @server.tool(annotations=ro)
    async def sixthsense_analyze_visual(
        path: Annotated[str, Field(description="Local video file path to inspect.")],
        start_s: Annotated[float | None, Field(description="Optional start offset in seconds (>= 0).")] = None,
        duration_s: Annotated[float | None, Field(description="Optional duration window in seconds (> 0).")] = None,
        scene_threshold: Annotated[float, Field(description="Scene-cut detection threshold in (0, 1] (default 0.35).")] = 0.35,
        sample_fps: Annotated[float, Field(description="Frame sampling rate in FPS (default 1.0).")] = 1.0,
        max_keyframes: Annotated[int, Field(description="Maximum number of keyframes to extract (default 8).")] = 8,
        sheet_dir: Annotated[str | None, Field(description="Optional separate output directory for keyframe contact sheets.")] = None,
    ) -> dict[str, Any]:
        """Read-only: analyze scene cuts, motion, palettes and keyframes of a local video file."""
        p = _validate_args(
            path, start_s, duration_s, scene_threshold=scene_threshold,
            sample_fps=sample_fps, max_keyframes=max_keyframes, sheet_dir=sheet_dir,
        )
        report = await asyncio.to_thread(
            analyze_visual, p, start_s=start_s, duration_s=duration_s,
            scene_threshold=scene_threshold, sample_fps=sample_fps,
            max_keyframes=max_keyframes, sheet_dir=sheet_dir,
        )
        return report.model_dump(mode="json")

    @server.tool(annotations=ro)
    async def sixthsense_analyze_media(
        path: Annotated[str, Field(description="Local audio/video file path to analyze.")],
        start_s: Annotated[float | None, Field(description="Optional start offset in seconds (>= 0).")] = None,
        duration_s: Annotated[float | None, Field(description="Optional duration window in seconds (> 0).")] = None,
        scene_threshold: Annotated[float, Field(description="Scene-cut threshold in (0, 1] (default 0.35).")] = 0.35,
        sheet_dir: Annotated[str | None, Field(description="Optional separate directory for visual keyframe sheets.")] = None,
        noise_db: Annotated[float, Field(description="Silence detection threshold in dB (default -35.0).")] = -35.0,
        min_silence_s: Annotated[float, Field(description="Minimum silence segment duration in seconds (default 0.4).")] = 0.4,
    ) -> dict[str, Any]:
        """Read-only: analyze a local audio/video file and return a synchronized AV timeline JSON report."""
        p = _validate_args(
            path, start_s, duration_s, noise_db=noise_db, min_silence_s=min_silence_s,
            scene_threshold=scene_threshold, sheet_dir=sheet_dir,
        )
        report = await asyncio.to_thread(
            analyze_media, p, start_s=start_s, duration_s=duration_s,
            scene_threshold=scene_threshold, sheet_dir=sheet_dir,
            noise_db=noise_db, min_silence_s=min_silence_s,
        )
        return report.model_dump(mode="json")

    @server.tool(annotations=ro)
    async def sixthsense_transcribe_media(
        path: Annotated[str, Field(description="Local audio or video file path to transcribe.")],
        start_s: Annotated[float | None, Field(description="Optional start offset in seconds (>= 0).")] = None,
        duration_s: Annotated[float | None, Field(description="Optional duration window in seconds (> 0).")] = None,
        model: Annotated[str, Field(description="faster-whisper model name (default 'small'; supports 'tiny', 'base', 'medium').")] = "small",
        language: Annotated[str | None, Field(description="Optional ISO language code (e.g. 'zh', 'en'); auto-detected when omitted.")] = None,
        device: Annotated[str, Field(description="Execution device: 'auto', 'cuda', or 'cpu'.")] = "auto",
        compute_type: Annotated[str, Field(description="Quantization compute type: 'auto', 'float16', or 'int8'.")] = "auto",
        word_timestamps: Annotated[bool, Field(description="If true, include per-word start/end timestamps.")] = False,
        vad_filter: Annotated[bool, Field(description="If true (default), filter non-speech intervals via VAD.")] = True,
        initial_prompt: Annotated[str, Field(description="Optional prompt hinting proper nouns, lyrics, or language script.")] = "",
        keyword: Annotated[str, Field(description="Optional keyword to flag matching cue timestamps in the transcript.")] = "",
        min_breath_gap_s: Annotated[float, Field(description="Minimum inter-phrase gap in seconds to tag as a breath_gap cue (default 0.8).")] = 0.8,
        release_after: Annotated[bool, Field(description="If true, unload the Whisper model from memory immediately after transcription.")] = False,
    ) -> dict[str, Any]:
        """Read-only: local faster-whisper speech & lyric transcription with timestamps, breath gaps, chorus hooks & keyword hits."""
        p = _validate_args(path, start_s, duration_s)
        if _number(min_breath_gap_s, "min_breath_gap_s") <= 0:
            raise ValueError("min_breath_gap_s 必须 > 0；请传入正数秒数（例如 0.8）")
        report = await asyncio.to_thread(
            transcribe_media,
            p,
            start_s=start_s,
            duration_s=duration_s,
            model=model,
            language=language,
            device=device,
            compute_type=compute_type,
            word_timestamps=word_timestamps,
            vad_filter=vad_filter,
            initial_prompt=initial_prompt,
            keyword=keyword,
            min_breath_gap_s=min_breath_gap_s,
            release_after=release_after,
        )
        return report.model_dump(mode="json")

    @server.tool(annotations=rw)
    async def sixthsense_video_studio(
        action: Annotated[str, Field(description="Studio command: 'probe', 'trim', 'concat', 'audio_master', 'keyframes_sheet', 'progress_overlay', 'burn_overlay', 'resolve_status', 'resolve_call', or 'resolve_concert_master'.")],
        input_path: Annotated[str, Field(description="Primary input media file path.")] = "",
        input_paths: Annotated[list[str] | None, Field(description="Ordered list of input media file paths for concat.")] = None,
        output_path: Annotated[str, Field(description="Destination output file path.")] = "",
        output_dir: Annotated[str, Field(description="Destination output directory for sheets or multi-file outputs.")] = "",
        start_sec: Annotated[float, Field(description="Trim start time in seconds.")] = 0.0,
        end_sec: Annotated[float, Field(description="Trim end time in seconds (0 means use duration_sec or EOF).")] = 0.0,
        duration_sec: Annotated[float, Field(description="Trim duration in seconds when end_sec is 0.")] = 0.0,
        stream_copy: Annotated[bool, Field(description="If true (default), copy streams without re-encoding for lossless fast trim/concat.")] = True,
        chapters_text: Annotated[str, Field(description="Inline chapter timestamp list for concert progress bar generation.")] = "",
        chapters_path: Annotated[str, Field(description="File path containing chapter timestamps for progress bar generation.")] = "",
        theme: Annotated[str, Field(description="Visual theme name for progress bar overlay (default 'cyan_glass').")] = "cyan_glass",
        width: Annotated[int, Field(description="Overlay video width in pixels (default 2560).")] = 2560,
        height: Annotated[int, Field(description="Overlay video height in pixels (default 1440).")] = 1440,
        fps: Annotated[float, Field(description="Overlay frame rate in FPS (default 29.97).")] = 29.97,
        count: Annotated[int, Field(description="Number of keyframes to extract for keyframes_sheet (default 8).")] = 8,
        audio_only: Annotated[bool, Field(description="If true, process audio track only.")] = False,
        loudnorm_14lufs: Annotated[bool, Field(description="If true (default), normalize audio to -14 LUFS.")] = True,
        resolve_method: Annotated[str, Field(description="HTTP method for DaVinci Resolve CursorBridge ('GET' or 'POST').")] = "GET",
        resolve_endpoint: Annotated[str, Field(description="CursorBridge API path (e.g. '/status', '/timeline/info').")] = "/status",
        resolve_payload: Annotated[dict[str, Any] | None, Field(description="Optional JSON payload sent to DaVinci Resolve CursorBridge.")] = None,
    ) -> dict[str, Any]:
        """Headless FFmpeg NLE (probe, trim, concat, audio_master, keyframes_sheet), DVC concert progress overlays
        (progress_overlay, burn_overlay) and native DaVinci Resolve CursorBridge (resolve_status, resolve_call,
        resolve_concert_master)."""
        return await asyncio.to_thread(
            run_video_studio,
            action,
            input_path=input_path,
            input_paths=input_paths,
            output_path=output_path,
            output_dir=output_dir,
            start_sec=start_sec,
            end_sec=end_sec,
            duration_sec=duration_sec,
            stream_copy=stream_copy,
            chapters_text=chapters_text,
            chapters_path=chapters_path,
            theme=theme,
            width=width,
            height=height,
            fps=fps,
            count=count,
            audio_only=audio_only,
            loudnorm_14lufs=loudnorm_14lufs,
            resolve_method=resolve_method,
            resolve_endpoint=resolve_endpoint,
            resolve_payload=resolve_payload,
        )

    from .edit_tools import register_edit_tools

    return [
        "sixthsense_analyze_audio",
        "sixthsense_analyze_visual",
        "sixthsense_analyze_media",
        "sixthsense_transcribe_media",
        *register_edit_tools(server),
        "sixthsense_video_studio",
    ]
