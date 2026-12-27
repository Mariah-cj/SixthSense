"""Silent UI state-delta verification helpers for SixthSense desktop actions."""

from __future__ import annotations

import hashlib
import time
from typing import Any

import win32gui

from .ocr_engine import ocr_image
from .policy import normalize_app_name
from .uia_engine import inspect_window
from .win32_input import capture_window_background, get_window_process_info, list_top_windows


def resolve_window_by_app_or_title(
    *,
    hwnd: int = 0,
    app: str = "",
    title_contains: str = "",
) -> tuple[int, str, str] | None:
    if hwnd and win32gui.IsWindow(hwnd):
        _, proc = get_window_process_info(hwnd)
        return hwnd, win32gui.GetWindowText(hwnd), proc

    norm_app = normalize_app_name(app) if app else ""
    title_needle = title_contains.strip().lower()
    for w in list_top_windows(include_minimized=True):
        w_proc_norm = normalize_app_name(w.get("process", ""))
        w_title = w.get("title", "")
        if norm_app and w_proc_norm != norm_app and norm_app not in w.get("process", "").lower():
            continue
        if title_needle and title_needle not in w_title.lower():
            continue
        return int(w["hwnd"]), w_title, str(w.get("process", ""))
    return None


def capture_silent_snapshot(
    hwnd: int,
    *,
    include_text: bool = True,
    include_ocr: bool = False,
    max_elements: int = 80,
) -> dict[str, Any]:
    info = inspect_window(
        hwnd=hwnd,
        include_text=include_text,
        max_elements=max_elements,
        max_text_chars=3000,
    )
    elements = info.get("elements") or []
    labels = [f"{el.get('control_type', '')}:{el.get('name', '')}" for el in elements if el.get("name")]
    text_excerpt = str(info.get("text") or "")[:2000]
    ocr_text = ""
    if include_ocr or (not labels and not text_excerpt):
        cap = capture_window_background(hwnd, max_width=1440)
        if cap is not None:
            _, meta, pil_img, _ = cap
            ocr_res = ocr_image(
                pil_img,
                origin_x=meta.origin_x,
                origin_y=meta.origin_y,
                phys_width=meta.phys_width,
                phys_height=meta.phys_height,
            )
            if ocr_res.get("ok"):
                ocr_text = str(ocr_res.get("text") or "")[:2000]

    title = win32gui.GetWindowText(hwnd) if win32gui.IsWindow(hwnd) else str(info.get("title") or "")
    digest_src = f"{title}\n{'|'.join(labels[:60])}\n{text_excerpt[:600]}\n{ocr_text[:600]}"
    fp = hashlib.sha1(digest_src.encode("utf-8", errors="replace")).hexdigest()[:12]
    return {
        "hwnd": hwnd,
        "title": title,
        "process": info.get("process", ""),
        "fingerprint": fp,
        "element_count": len(elements),
        "elements": elements[:40],
        "labels": labels,
        "text_excerpt": text_excerpt,
        "ocr_text": ocr_text,
    }


def diff_ui_snapshots(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    before_set = set(before.get("labels") or [])
    after_set = set(after.get("labels") or [])
    added = [lbl for lbl in (after.get("labels") or []) if lbl not in before_set][:20]
    removed = [lbl for lbl in (before.get("labels") or []) if lbl not in after_set][:20]
    title_changed = before.get("title") != after.get("title")
    text_changed = before.get("text_excerpt") != after.get("text_excerpt")
    ocr_changed = before.get("ocr_text") != after.get("ocr_text")
    changed = (
        before.get("fingerprint") != after.get("fingerprint")
        or title_changed
        or bool(added)
        or bool(removed)
        or text_changed
        or ocr_changed
    )
    return {
        "changed": changed,
        "fingerprint_before": before.get("fingerprint"),
        "fingerprint_after": after.get("fingerprint"),
        "title_changed": title_changed,
        "title_before": before.get("title"),
        "title_after": after.get("title"),
        "added_controls": added,
        "removed_controls": removed,
        "text_changed": text_changed,
    }


def check_expectation(expect: str, after: dict[str, Any], delta: dict[str, Any]) -> tuple[bool, str]:
    spec = (expect or "").strip()
    if not spec:
        return True, "no post-condition specified"
    lower = spec.lower()
    if lower == "any_change":
        ok = bool(delta.get("changed"))
        return ok, "UI state changed" if ok else "UI fingerprint unchanged"
    if lower.startswith("title:"):
        needle = spec[6:].strip().lower()
        ok = needle in str(after.get("title") or "").lower()
        return ok, f"title contains {needle!r}={ok}"
    if lower.startswith("ocr:"):
        needle = spec[4:].strip().lower()
        hay = (str(after.get("ocr_text") or "") + "\n" + str(after.get("text_excerpt") or "")).lower()
        ok = needle in hay
        return ok, f"ocr/text contains {needle!r}={ok}"
    if lower.startswith("control:") or lower.startswith("element:"):
        needle = spec.split(":", 1)[1].strip().lower()
        ok = any(needle in lbl.lower() for lbl in (after.get("labels") or []))
        return ok, f"control contains {needle!r}={ok}"

    needle = (spec[5:].strip() if lower.startswith("text:") else spec).lower()
    hay = "\n".join(
        [
            str(after.get("title") or ""),
            str(after.get("text_excerpt") or ""),
            str(after.get("ocr_text") or ""),
            " ".join(after.get("labels") or []),
        ]
    ).lower()
    ok = needle in hay
    return ok, f"state contains {needle!r}={ok}"
