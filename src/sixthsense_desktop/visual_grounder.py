"""Dual-backend Visual Coordinate Grounder for SixthSense v2.5 (Local Ollama + OpenAI-compatible Cloud VLM + Two-Stage Crop-Zoom)."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import win32gui
from PIL import Image, ImageDraw

from .win32_input import (
    CaptureMeta,
    capture_screen,
    capture_window_background,
    encode_jpeg_b64,
)

DEFAULT_VISUAL_MODEL = os.environ.get("SIXTHSENSE_VISUAL_MODEL", "qwen3-vl:4b-instruct")
DEFAULT_OLLAMA_URL = os.environ.get("SIXTHSENSE_OLLAMA_URL", "http://127.0.0.1:11434")
DEFAULT_VISUAL_MAX_EDGE = int(os.environ.get("SIXTHSENSE_VISUAL_MAX_EDGE", "1024"))

_GROUND_SYSTEM_PROMPT = (
    "You are a precise Windows GUI visual grounder. Given a screenshot and a target description, "
    "locate the single best matching UI element center.\n"
    'Reply with ONLY one-line JSON: {"found": true, "x": <0..1000>, "y": <0..1000>, '
    '"bbox": [x1, y1, x2, y2], "label": "<short match>"}\n'
    "All coordinates use a normalized 0..1000 grid (top-left is 0,0; bottom-right is 1000,1000).\n"
    'If the target is not visible in the screenshot, reply ONLY: {"found": false, "label": "not found"}'
)

_CLIENT_LOCK = threading.Lock()
_HTTP_CLIENT: httpx.Client | None = None
_CLOUD_HTTP_CLIENT: httpx.Client | None = None
_WARMED_KEYS: set[tuple[str, str]] = set()


def _get_http_client() -> httpx.Client:
    global _HTTP_CLIENT
    with _CLIENT_LOCK:
        if _HTTP_CLIENT is None:
            _HTTP_CLIENT = httpx.Client(
                timeout=httpx.Timeout(45.0, connect=3.0),
                trust_env=False,
            )
        return _HTTP_CLIENT


def _get_cloud_http_client() -> httpx.Client:
    global _CLOUD_HTTP_CLIENT
    with _CLIENT_LOCK:
        if _CLOUD_HTTP_CLIENT is None:
            _CLOUD_HTTP_CLIENT = httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0))
        return _CLOUD_HTTP_CLIENT


def _tcp_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _find_ollama_exe() -> str | None:
    which = shutil.which("ollama")
    if which:
        return which
    cand = Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"))
    return str(cand) if cand.is_file() else None


def _tiny_warmup_png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (256, 144), (24, 28, 36)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _hidden_win32_kwargs() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return {
        "startupinfo": si,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }


def _cloud_config() -> tuple[str, str, str]:
    api_base = (os.environ.get("SIXTHSENSE_VISUAL_API_BASE") or "").strip().rstrip("/")
    api_key = (os.environ.get("SIXTHSENSE_VISUAL_API_KEY") or "").strip()
    cloud_model = (os.environ.get("SIXTHSENSE_VISUAL_CLOUD_MODEL") or "gpt-4o-mini").strip()
    return api_base, api_key, cloud_model


def resolve_visual_provider(
    provider: str = "",
    *,
    ollama_url: str = DEFAULT_OLLAMA_URL,
) -> str:
    """Resolve active VLM backend: 'ollama' or 'openai_compat'."""
    req = (provider or os.environ.get("SIXTHSENSE_VISUAL_PROVIDER") or "auto").strip().lower()
    if req in ("openai", "openai_compat", "cloud"):
        return "openai_compat"
    if req == "ollama":
        return "ollama"

    # auto: prefer local Ollama when reachable or installed, otherwise fall back to configured Cloud VLM
    parsed = urlparse(ollama_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 11434
    if _tcp_open(host, port) or _find_ollama_exe():
        return "ollama"
    api_base, api_key, _ = _cloud_config()
    if api_base and api_key:
        return "openai_compat"
    return "ollama"


def ensure_ollama_ready(
    *,
    base_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_VISUAL_MODEL,
    warmup: bool = True,
) -> dict[str, Any]:
    """Ensure local Ollama is serving with FlashAttention + q8_0 KV cache (zero console flash)."""
    t0 = time.perf_counter()
    parsed = urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 11434
    is_loopback = host in ("127.0.0.1", "localhost", "::1")
    clean_url = base_url.rstrip("/")
    client = _get_http_client()

    started_server = False
    if not _tcp_open(host, port):
        if not is_loopback:
            raise RuntimeError(f"Ollama 远程服务不可达: {base_url}")
        exe = _find_ollama_exe()
        if not exe:
            raise RuntimeError(
                "未找到本地 Ollama，且未配置云端 VLM（可安装 Ollama 并拉取 qwen3-vl:4b-instruct，"
                "或设置 SIXTHSENSE_VISUAL_PROVIDER=openai_compat + SIXTHSENSE_VISUAL_API_BASE / API_KEY）。"
            )
        env = os.environ.copy()
        env["OLLAMA_FLASH_ATTENTION"] = "1"
        env["OLLAMA_KV_CACHE_TYPE"] = "q8_0"
        env["OLLAMA_KEEP_ALIVE"] = "15m"
        subprocess.Popen(
            [exe, "serve"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            **_hidden_win32_kwargs(),
        )
        started_server = True
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                if client.get(f"{clean_url}/api/tags", timeout=1.5).status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        if not _tcp_open(host, port):
            raise RuntimeError(f"启动 ollama serve 后在 20s 内未监听 {host}:{port}")

    warmed_now = False
    cache_key = (clean_url, model)
    if warmup and cache_key not in _WARMED_KEYS:
        with _CLIENT_LOCK:
            if cache_key not in _WARMED_KEYS:
                resp = client.post(
                    f"{clean_url}/api/chat",
                    json={
                        "model": model,
                        "stream": False,
                        "keep_alive": "15m",
                        "think": False,
                        "options": {"num_predict": 1, "temperature": 0.0},
                        "messages": [{"role": "user", "content": "ok", "images": [_tiny_warmup_png_b64()]}],
                    },
                )
                if resp.status_code >= 400:
                    raise RuntimeError(f"Ollama 预热失败 HTTP {resp.status_code}: {resp.text[:240]}")
                _WARMED_KEYS.add(cache_key)
                warmed_now = True

    return {
        "ok": True,
        "base_url": clean_url,
        "model": model,
        "started_server": started_server,
        "warmed_now": warmed_now,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _clamp1000(val: float) -> int:
    return max(0, min(1000, int(round(float(val)))))


def parse_grounding_response(raw_text: str) -> dict[str, Any]:
    """Parse normalized 0..1000 coordinates from VLM output (pure & deterministic)."""
    text = (raw_text or "").strip()
    if not text:
        return {"found": False, "error": "empty model response", "raw": text}

    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    candidates = [cleaned]
    brace_m = re.search(r"\{[^{}]*\}", cleaned, flags=re.DOTALL)
    if brace_m:
        candidates.insert(0, brace_m.group(0))

    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("found") is False:
            return {"found": False, "label": str(obj.get("label") or "not found"), "raw": text}

        bbox = obj.get("bbox")
        norm_bbox: list[int] | None = None
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            try:
                bx1, by1, bx2, by2 = [_clamp1000(v) for v in bbox]
                norm_bbox = [min(bx1, bx2), min(by1, by2), max(bx1, bx2), max(by1, by2)]
            except (TypeError, ValueError):
                norm_bbox = None

        x_val = obj.get("x")
        y_val = obj.get("y")
        if (x_val is None or y_val is None) and isinstance(obj.get("point"), (list, tuple)) and len(obj["point"]) >= 2:
            x_val, y_val = obj["point"][0], obj["point"][1]
        if (x_val is None or y_val is None) and norm_bbox is not None:
            x_val = (norm_bbox[0] + norm_bbox[2]) / 2.0
            y_val = (norm_bbox[1] + norm_bbox[3]) / 2.0

        if x_val is not None and y_val is not None:
            try:
                nx, ny = _clamp1000(x_val), _clamp1000(y_val)
                return {
                    "found": True,
                    "x": nx,
                    "y": ny,
                    "bbox": norm_bbox,
                    "label": str(obj.get("label") or ""),
                    "raw": text,
                }
            except (TypeError, ValueError):
                pass

    click_m = re.search(r"(?:click|point|at)?\s*\(?\s*(\d{1,4})\s*[,\s]\s*(\d{1,4})\s*\)?", text, re.IGNORECASE)
    if click_m and "not found" not in text.lower():
        nx, ny = _clamp1000(click_m.group(1)), _clamp1000(click_m.group(2))
        return {"found": True, "x": nx, "y": ny, "bbox": None, "label": "regex_coord", "raw": text}

    return {"found": False, "error": "unparseable grounding output", "raw": text[:200]}


def _query_ollama_vlm(
    *,
    base_url: str,
    model: str,
    query: str,
    jpg_bytes: bytes,
) -> str:
    client = _get_http_client()
    resp = client.post(
        f"{base_url.rstrip('/')}/api/chat",
        json={
            "model": model,
            "stream": False,
            "keep_alive": "15m",
            "think": False,
            "options": {"temperature": 0.0, "num_predict": 96},
            "messages": [
                {"role": "system", "content": _GROUND_SYSTEM_PROMPT},
                {"role": "user", "content": f"Locate target center: {query}", "images": [encode_jpeg_b64(jpg_bytes)]},
            ],
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Ollama VLM 推理失败 HTTP {resp.status_code}: {resp.text[:240]}")
    data = resp.json()
    return str(((data.get("message") or {}).get("content")) or "")


def _extract_openai_text(data: dict[str, Any]) -> str:
    # Chat Completions format
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [str(p.get("text") or "") for p in content if isinstance(p, dict)]
            return "\n".join(p for p in parts if p)
    # Responses API format
    if isinstance(data.get("output_text"), str) and data["output_text"]:
        return data["output_text"]
    output = data.get("output")
    if isinstance(output, list):
        parts: list[str] = []
        for item in output:
            if not isinstance(item, dict):
                continue
            for c in item.get("content") or []:
                if isinstance(c, dict) and c.get("text"):
                    parts.append(str(c["text"]))
        if parts:
            return "\n".join(parts)
    return ""


def _query_openai_compat_vlm(
    *,
    api_base: str,
    api_key: str,
    model: str,
    query: str,
    jpg_bytes: bytes,
) -> str:
    if not api_base or not api_key:
        raise RuntimeError(
            "云端 VLM 后端需要设置 SIXTHSENSE_VISUAL_API_BASE 与 SIXTHSENSE_VISUAL_API_KEY 环境变量。"
        )
    data_uri = f"data:image/jpeg;base64,{encode_jpeg_b64(jpg_bytes)}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    clean_base = api_base.rstrip("/")
    chat_url = clean_base if clean_base.endswith("/chat/completions") else f"{clean_base}/chat/completions"
    client = _get_cloud_http_client()

    resp = client.post(
        chat_url,
        headers=headers,
        json={
            "model": model,
            "temperature": 0.0,
            "max_tokens": 128,
            "messages": [
                {"role": "system", "content": _GROUND_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Locate target center: {query}"},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                },
            ],
        },
    )
    if resp.status_code in (400, 404, 405) and not clean_base.endswith("/chat/completions"):
        # Fallback for relays that expose OpenAI Responses API (/responses) only
        resp_url = clean_base if clean_base.endswith("/responses") else f"{clean_base}/responses"
        resp2 = client.post(
            resp_url,
            headers=headers,
            json={
                "model": model,
                "instructions": _GROUND_SYSTEM_PROMPT,
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": f"Locate target center: {query}"},
                            {"type": "input_image", "image_url": data_uri},
                        ],
                    }
                ],
            },
        )
        if resp2.status_code < 400:
            return _extract_openai_text(resp2.json())
        raise RuntimeError(f"云端 VLM 推理失败 HTTP {resp2.status_code}: {resp2.text[:240]}")

    if resp.status_code >= 400:
        raise RuntimeError(f"云端 VLM 推理失败 HTTP {resp.status_code}: {resp.text[:240]}")
    return _extract_openai_text(resp.json())


def _prepare_grounding_image(
    *,
    hwnd: int = 0,
    region: tuple[int, int, int, int] | None = None,
    display_index: int = 1,
    window_only: bool = True,
    max_edge: int = DEFAULT_VISUAL_MAX_EDGE,
) -> tuple[bytes, CaptureMeta, Image.Image, str]:
    if region is not None:
        jpg, meta, pil_img = capture_screen(region=region, max_width=max_edge, jpeg_quality=82)
        return jpg, meta, pil_img, "region"
    if hwnd and win32gui.IsWindow(hwnd) and not win32gui.IsIconic(hwnd):
        if window_only or win32gui.GetForegroundWindow() != hwnd:
            jpg, meta, pil_img, method = capture_window_background(hwnd, max_width=max_edge, jpeg_quality=82)
            if method != "printwindow_blank":
                return jpg, meta, pil_img, method
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        jpg, meta, pil_img = capture_screen(
            region=(l, t, max(1, r - l), max(1, b - t)),
            max_width=max_edge,
            jpeg_quality=82,
        )
        return jpg, meta, pil_img, "window_screen_region"
    jpg, meta, pil_img = capture_screen(display_index=display_index, max_width=max_edge, jpeg_quality=82)
    return jpg, meta, pil_img, "screen"


def _compute_refine_crop_rect(meta: CaptureMeta, sx: int, sy: int) -> tuple[int, int, int, int]:
    """Compute a clamped native-pixel sub-region around coarse (sx, sy) for Stage-2 zoom."""
    crop_w = min(640, max(280, meta.phys_width // 3))
    crop_h = min(420, max(220, meta.phys_height // 3))
    x1 = max(meta.origin_x, min(sx - crop_w // 2, meta.origin_x + meta.phys_width - crop_w))
    y1 = max(meta.origin_y, min(sy - crop_h // 2, meta.origin_y + meta.phys_height - crop_h))
    w = min(crop_w, meta.origin_x + meta.phys_width - x1)
    h = min(crop_h, meta.origin_y + meta.phys_height - y1)
    return int(x1), int(y1), max(64, int(w)), max(64, int(h))


def _draw_grounding_marker(
    pil_img: Image.Image,
    ix: int,
    iy: int,
    img_bbox: list[int] | None,
    label: str,
) -> bytes:
    marked = pil_img.copy()
    draw = ImageDraw.Draw(marked)
    w, h = marked.size
    if img_bbox:
        x1, y1, x2, y2 = img_bbox
        draw.rectangle([max(0, x1), max(0, y1), min(w - 1, x2), min(h - 1, y2)], outline=(0, 229, 255), width=2)
    r = 10
    draw.ellipse([ix - r, iy - r, ix + r, iy + r], outline=(255, 115, 24), width=3)
    draw.line([(ix - 16, iy), (ix + 16, iy)], fill=(0, 229, 255), width=2)
    draw.line([(ix, iy - 16), (ix, iy + 16)], fill=(0, 229, 255), width=2)
    if label:
        draw.rectangle([max(0, ix + 12), max(0, iy - 22), min(w - 1, ix + 12 + len(label) * 7 + 8), max(4, iy - 4)], fill=(18, 22, 30))
        draw.text((max(2, ix + 15), max(0, iy - 20)), label[:28], fill=(0, 229, 255))
    buf = io.BytesIO()
    marked.save(buf, format="JPEG", quality=82)
    return buf.getvalue()


def locate_visual_target(
    target_desc: str,
    *,
    hwnd: int = 0,
    region: tuple[int, int, int, int] | None = None,
    display_index: int = 1,
    window_only: bool = True,
    max_edge: int = DEFAULT_VISUAL_MAX_EDGE,
    model: str = "",
    base_url: str = DEFAULT_OLLAMA_URL,
    provider: str = "",
    refine_crop: bool = False,
    draw_marker: bool = False,
) -> dict[str, Any]:
    """Locate any visual UI element using local Ollama or OpenAI-compatible Cloud VLM, with optional 2-stage crop zoom."""
    query = (target_desc or "").strip()
    if not query:
        raise ValueError("target_desc 不能为空，请描述要定位的图标、按钮或界面元素。")

    t0 = time.perf_counter()
    active_provider = resolve_visual_provider(provider, ollama_url=base_url)
    warmed_now = False

    if active_provider == "openai_compat":
        api_base, api_key, cloud_model = _cloud_config()
        active_model = model or cloud_model
    else:
        active_model = model or DEFAULT_VISUAL_MODEL
        ready = ensure_ollama_ready(base_url=base_url, model=active_model, warmup=True)
        warmed_now = bool(ready["warmed_now"])

    jpg, meta, pil_img, cap_method = _prepare_grounding_image(
        hwnd=hwnd,
        region=region,
        display_index=display_index,
        window_only=window_only,
        max_edge=max_edge,
    )
    cap_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    def _infer(img_bytes: bytes) -> tuple[dict[str, Any], float]:
        t_v = time.perf_counter()
        if active_provider == "openai_compat":
            raw = _query_openai_compat_vlm(
                api_base=api_base,
                api_key=api_key,
                model=active_model,
                query=query,
                jpg_bytes=img_bytes,
            )
        else:
            raw = _query_ollama_vlm(
                base_url=base_url,
                model=active_model,
                query=query,
                jpg_bytes=img_bytes,
            )
        return parse_grounding_response(raw), round((time.perf_counter() - t_v) * 1000.0, 1)

    parsed, vlm_ms = _infer(jpg)

    out: dict[str, Any] = {
        "ok": bool(parsed.get("found")),
        "found": bool(parsed.get("found")),
        "query": query,
        "provider": active_provider,
        "model": active_model,
        "capture_method": cap_method,
        "capture": meta.to_dict(),
        "capture_and_warmup_ms": cap_ms,
        "vlm_ms": vlm_ms,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "warmed_now": warmed_now,
        "label": parsed.get("label", ""),
        "refined": False,
    }

    if not parsed.get("found"):
        out["error"] = parsed.get("error") or f"画面中未定位到目标视觉元素: {query!r}"
        out["raw"] = parsed.get("raw", "")
        if draw_marker:
            out["preview_jpeg"] = jpg
        return out

    nx, ny = int(parsed["x"]), int(parsed["y"])
    sx, sy = meta.norm1000_to_screen(nx, ny)
    ix, iy = meta.norm1000_to_image(nx, ny)
    active_meta = meta
    active_parsed = parsed

    # Optional Stage-2 Crop-Zoom refinement for small icons on large captures
    if refine_crop and meta.phys_width >= 900 and cap_method in ("screen", "window_screen_region"):
        crop_rect = _compute_refine_crop_rect(meta, sx, sy)
        try:
            crop_jpg, crop_meta, _, _ = _prepare_grounding_image(
                region=crop_rect,
                max_edge=min(max_edge, max(crop_rect[2], crop_rect[3])),
            )
            parsed2, vlm_ms2 = _infer(crop_jpg)
            out["vlm_ms"] = round(vlm_ms + vlm_ms2, 1)
            if parsed2.get("found"):
                out["coarse_screen_point"] = [sx, sy]
                out["refine_crop_rect"] = list(crop_rect)
                out["refined"] = True
                nx, ny = int(parsed2["x"]), int(parsed2["y"])
                sx, sy = crop_meta.norm1000_to_screen(nx, ny)
                # Map refined physical point back into stage-1 preview image coordinates
                if meta.phys_width > 0 and meta.phys_height > 0:
                    ix = int(round((sx - meta.origin_x) * meta.img_width / meta.phys_width))
                    iy = int(round((sy - meta.origin_y) * meta.img_height / meta.phys_height))
                active_meta = crop_meta
                active_parsed = parsed2
                if parsed2.get("label"):
                    out["label"] = parsed2["label"]
        except Exception:
            pass

    out["norm1000"] = [nx, ny]
    out["screen_point"] = [sx, sy]
    out["image_point"] = [ix, iy]
    out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)

    img_bbox: list[int] | None = None
    if active_parsed.get("bbox"):
        bx1, by1, bx2, by2 = active_parsed["bbox"]
        sb1 = active_meta.norm1000_to_screen(bx1, by1)
        sb2 = active_meta.norm1000_to_screen(bx2, by2)
        out["bbox_screen"] = [sb1[0], sb1[1], sb2[0], sb2[1]]
        if active_meta is meta:
            ib1 = meta.norm1000_to_image(bx1, by1)
            ib2 = meta.norm1000_to_image(bx2, by2)
            img_bbox = [ib1[0], ib1[1], ib2[0], ib2[1]]
        elif meta.phys_width > 0 and meta.phys_height > 0:
            img_bbox = [
                int(round((sb1[0] - meta.origin_x) * meta.img_width / meta.phys_width)),
                int(round((sb1[1] - meta.origin_y) * meta.img_height / meta.phys_height)),
                int(round((sb2[0] - meta.origin_x) * meta.img_width / meta.phys_width)),
                int(round((sb2[1] - meta.origin_y) * meta.img_height / meta.phys_height)),
            ]
        if img_bbox is not None:
            out["bbox_image"] = img_bbox

    if draw_marker:
        out["preview_jpeg"] = _draw_grounding_marker(pil_img, ix, iy, img_bbox, out["label"] or query)
    return out
