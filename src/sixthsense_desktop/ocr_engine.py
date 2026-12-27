"""Lightweight built-in Windows WinRT OCR worker (zero VRAM, CJK-normalized)."""

from __future__ import annotations

import atexit
import json
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from typing import Any

from PIL import Image

_CJK_SPACE_RE = re.compile(
    r"(?<=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])\s+(?=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])"
)

_PS_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]

$script:AsTaskGeneric = (
  [System.WindowsRuntimeSystemExtensions].GetMethods() |
  Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 }
)[0]

function Await-WinRt($WinRtTask, $ResultType) {
  $netTask = $script:AsTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
  $netTask.Wait(-1) | Out-Null
  return $netTask.Result
}

$script:OcrEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $script:OcrEngine) {
  $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
  if ($langs.Count -gt 0) {
    $script:OcrEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langs[0])
  }
}

[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

while ($null -ne ($line = [Console]::In.ReadLine())) {
  if ([string]::IsNullOrWhiteSpace($line)) { continue }
  try {
    $req = $line | ConvertFrom-Json
    if (-not $script:OcrEngine) {
      @{ ok = $false; error = 'No Windows OCR language pack available' } | ConvertTo-Json -Compress
      continue
    }
    $file = Await-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync([string]$req.path)) ([Windows.Storage.StorageFile])
    $stream = Await-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
      $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
      $bmp = Await-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
      try {
        $res = Await-WinRt ($script:OcrEngine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $outLines = foreach ($ln in $res.Lines) {
          $words = foreach ($w in $ln.Words) {
            $r = $w.BoundingRect
            @{ text = [string]$w.Text; x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height }
          }
          @{ text = [string]$ln.Text; words = @($words) }
        }
        @{ ok = $true; text = [string]$res.Text; lines = @($outLines) } | ConvertTo-Json -Depth 6 -Compress
      } finally {
        $bmp.Dispose()
      }
    } finally {
      $stream.Dispose()
    }
  } catch {
    @{ ok = $false; error = [string]$_.Exception.Message } | ConvertTo-Json -Compress
  }
}
"""


def normalize_ocr_text(text: str) -> str:
    """Remove WinRT inter-character spacing between CJK glyphs while keeping Latin word spaces."""
    return _CJK_SPACE_RE.sub("", (text or "").strip())


class _PersistentOcrWorker:
    """Lazy persistent PowerShell WinRT OCR subprocess for sub-150ms repeated OCR."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        extra: dict[str, Any] = {}
        if os.name == "nt":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            extra["startupinfo"] = si
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-Command", _PS_WORKER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=creation_flags,
            **extra,
        )
        return self._proc

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def recognize_file(self, image_path: str) -> dict[str, Any]:
        req = json.dumps({"path": image_path}, ensure_ascii=False) + "\n"
        with self._lock:
            for attempt in range(2):
                proc = self._ensure_started()
                try:
                    assert proc.stdin is not None and proc.stdout is not None
                    proc.stdin.write(req)
                    proc.stdin.flush()
                    raw = proc.stdout.readline()
                    if not raw:
                        raise RuntimeError("OCR worker closed output stream")
                    return dict(json.loads(raw))
                except Exception as exc:
                    self.close()
                    if attempt == 1:
                        return {"ok": False, "error": f"Windows OCR 调用失败: {exc}"}
        return {"ok": False, "error": "Windows OCR unreachable"}


_OCR_WORKER = _PersistentOcrWorker()
atexit.register(_OCR_WORKER.close)


@dataclass
class OcrMatch:
    text: str
    screen_rect: list[int]
    screen_center: tuple[int, int]
    image_rect: list[int]


def ocr_image(
    img: Image.Image,
    *,
    origin_x: int = 0,
    origin_y: int = 0,
    phys_width: int = 0,
    phys_height: int = 0,
) -> dict[str, Any]:
    """Recognize text and physical-screen bounding boxes from a PIL Image."""
    img_w, img_h = img.size
    pw = phys_width or img_w
    ph = phys_height or img_h
    sx_scale = pw / max(1, img_w)
    sy_scale = ph / max(1, img_h)

    ocr_scale = 1.0
    send_img = img.convert("RGB")
    if img_h < 48 or img_w < 120:
        ocr_scale = 2.0
        send_img = send_img.resize((int(img_w * ocr_scale), int(img_h * ocr_scale)), Image.Resampling.BICUBIC)

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = tf.name
        send_img.save(tmp_path, format="PNG")
        raw = _OCR_WORKER.recognize_file(tmp_path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

    if not raw.get("ok"):
        return {"ok": False, "error": raw.get("error", "OCR failed"), "lines": [], "text": ""}

    lines_out: list[dict[str, Any]] = []
    compact_lines: list[str] = []

    for ln in raw.get("lines") or []:
        words_raw = ln.get("words") or []
        if not words_raw:
            continue
        words_out: list[dict[str, Any]] = []
        min_x, min_y = 10**9, 10**9
        max_x, max_y = -1, -1

        for w in words_raw:
            ix1 = int(round(int(w["x"]) / ocr_scale))
            iy1 = int(round(int(w["y"]) / ocr_scale))
            ix2 = int(round((int(w["x"]) + int(w["w"])) / ocr_scale))
            iy2 = int(round((int(w["y"]) + int(w["h"])) / ocr_scale))
            min_x, min_y = min(min_x, ix1), min(min_y, iy1)
            max_x, max_y = max(max_x, ix2), max(max_y, iy2)

            sx1 = origin_x + int(round(ix1 * sx_scale))
            sy1 = origin_y + int(round(iy1 * sy_scale))
            sx2 = origin_x + int(round(ix2 * sx_scale))
            sy2 = origin_y + int(round(iy2 * sy_scale))
            words_out.append(
                {
                    "text": str(w.get("text") or ""),
                    "image_rect": [ix1, iy1, ix2, iy2],
                    "screen_rect": [sx1, sy1, sx2, sy2],
                    "center": [(sx1 + sx2) // 2, (sy1 + sy2) // 2],
                }
            )

        lsx1 = origin_x + int(round(min_x * sx_scale))
        lsy1 = origin_y + int(round(min_y * sy_scale))
        lsx2 = origin_x + int(round(max_x * sx_scale))
        lsy2 = origin_y + int(round(max_y * sy_scale))
        clean_text = normalize_ocr_text(str(ln.get("text") or ""))
        compact_lines.append(clean_text)
        lines_out.append(
            {
                "text": clean_text,
                "image_rect": [min_x, min_y, max_x, max_y],
                "screen_rect": [lsx1, lsy1, lsx2, lsy2],
                "center": [(lsx1 + lsx2) // 2, (lsy1 + lsy2) // 2],
                "words": words_out,
            }
        )

    return {
        "ok": True,
        "text": "\n".join(compact_lines),
        "line_count": len(lines_out),
        "lines": lines_out,
    }


def find_ocr_target(query: str, ocr_result: dict[str, Any]) -> OcrMatch | None:
    """Find best phrase/word bounding box matching ``query`` inside ``ocr_image`` output."""
    needle = re.sub(r"\s+", "", (query or "")).lower()
    if not needle or not ocr_result.get("ok"):
        return None

    for ln in ocr_result.get("lines") or []:
        words = ln.get("words") or []
        joined_tokens = [re.sub(r"\s+", "", w["text"]).lower() for w in words]
        for start in range(len(words)):
            acc = ""
            for end in range(start, len(words)):
                acc += joined_tokens[end]
                if needle in acc:
                    span = words[start : end + 1]
                    sx1 = min(w["screen_rect"][0] for w in span)
                    sy1 = min(w["screen_rect"][1] for w in span)
                    sx2 = max(w["screen_rect"][2] for w in span)
                    sy2 = max(w["screen_rect"][3] for w in span)
                    ix1 = min(w["image_rect"][0] for w in span)
                    iy1 = min(w["image_rect"][1] for w in span)
                    ix2 = max(w["image_rect"][2] for w in span)
                    iy2 = max(w["image_rect"][3] for w in span)
                    return OcrMatch(
                        text="".join(w["text"] for w in span),
                        screen_rect=[sx1, sy1, sx2, sy2],
                        screen_center=((sx1 + sx2) // 2, (sy1 + sy2) // 2),
                        image_rect=[ix1, iy1, ix2, iy2],
                    )
                if len(acc) > len(needle) + 12:
                    break

        line_compact = re.sub(r"\s+", "", str(ln.get("text") or "")).lower()
        if needle in line_compact:
            sr = ln["screen_rect"]
            ir = ln["image_rect"]
            return OcrMatch(
                text=str(ln["text"]),
                screen_rect=list(sr),
                screen_center=((sr[0] + sr[2]) // 2, (sr[1] + sr[3]) // 2),
                image_rect=list(ir),
            )
    return None
