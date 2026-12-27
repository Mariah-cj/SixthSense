"""Single-process deterministic desktop action runner for SixthSense v2."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from typing import Any

import win32con
import win32gui

from .action_log import ACTION_LOG
from .app_catalog import find_app_executable
from .fast_action import capture_silent_snapshot, check_expectation, diff_ui_snapshots
from .lease import LEASE_MANAGER, get_current_caller
from .ocr_engine import find_ocr_target, ocr_image
from .overlay import OVERLAY
from .policy import AccessPolicy, normalize_app_name
from .safety import inspect_action_safety, inspect_batch_safety
from .uia_engine import (
    check_wait_condition,
    inspect_control_at_point,
    inspect_window,
    parse_target_spec,
    resolve_target,
    try_background_uia_action,
    try_uia_focus_at_point,
    try_uia_set_value_at_point,
)
from .visual_grounder import locate_visual_target
from .win32_input import (
    CaptureMeta,
    ForegroundSnapshot,
    capture_screen,
    capture_window_background,
    encode_jpeg_b64,
    ensure_foreground,
    focus_window_hwnd,
    get_cursor_pos,
    get_held_key_names,
    get_window_process_info,
    image_delta_pct,
    images_similar,
    key_down,
    key_press,
    key_up,
    list_top_windows,
    mouse_click,
    mouse_down,
    mouse_drag,
    mouse_move,
    mouse_scroll,
    mouse_up,
    release_all_held_inputs,
    smart_type,
)

FOREGROUND_ONLY_ACTIONS = frozenset(
    {
        "key", "hotkey", "key_down", "key_up",
        "double_click", "triple_click", "right_click", "middle_click", "x1_click", "x2_click",
        "mouse_move", "mouse_down", "mouse_up",
        "left_click_drag", "right_click_drag", "middle_click_drag",
    }
)


class DesktopRuntime:
    """Mutable session runtime held inside the single MCP server process."""

    def __init__(self, policy: AccessPolicy | None = None) -> None:
        self.policy = policy or AccessPolicy.load_default()
        self.current_display = 1
        self._meta_by_client_hwnd: dict[tuple[str, int], CaptureMeta] = {}
        self._meta_by_client: dict[str, tuple[int, CaptureMeta]] = {}
        self.snapshot: ForegroundSnapshot | None = None
        self._lock = threading.Lock()
        self._stop_watch_started = False

    @staticmethod
    def _caller_client_id(client_id: str = "") -> str:
        return (client_id or get_current_caller().client_id or "local").strip() or "local"

    def _store_capture_meta(self, meta: CaptureMeta, *, hwnd: int = 0, client_id: str = "") -> None:
        cid = self._caller_client_id(client_id)
        is_window_crop = bool(hwnd and getattr(meta, "display_index", 0) == 0)
        source_hwnd = int(hwnd) if is_window_crop else 0
        with self._lock:
            self._meta_by_client[cid] = (source_hwnd, meta)
            if len(self._meta_by_client) > 64:
                self._meta_by_client.pop(next(iter(self._meta_by_client)))
            if hwnd:
                self._meta_by_client_hwnd[(cid, int(hwnd))] = meta
                if len(self._meta_by_client_hwnd) > 256:
                    self._meta_by_client_hwnd.pop(next(iter(self._meta_by_client_hwnd)))

    def _get_capture_meta(
        self,
        *,
        hwnd: int = 0,
        client_id: str = "",
        strict_window: bool = True,
    ) -> CaptureMeta | None:
        cid = self._caller_client_id(client_id)
        with self._lock:
            if hwnd:
                exact = self._meta_by_client_hwnd.get((cid, int(hwnd)))
                if exact is not None:
                    return exact
            entry = self._meta_by_client.get(cid)
            if entry is None:
                return None
            src_hwnd, meta = entry
            if hwnd and strict_window and src_hwnd and src_hwnd != int(hwnd):
                return None
            return meta

    def clear_client_meta(self, client_id: str) -> None:
        cid = (client_id or "").strip()
        if not cid:
            return
        with self._lock:
            self._meta_by_client.pop(cid, None)
            stale = [k for k in self._meta_by_client_hwnd if k[0] == cid]
            for k in stale:
                self._meta_by_client_hwnd.pop(k, None)

    @property
    def last_meta(self) -> CaptureMeta | None:
        return self._get_capture_meta(hwnd=0, strict_window=False)

    @last_meta.setter
    def last_meta(self, meta: CaptureMeta | None) -> None:
        cid = self._caller_client_id()
        with self._lock:
            if meta is None:
                self._meta_by_client.pop(cid, None)
                for k in [k for k in self._meta_by_client_hwnd if k[0] == cid]:
                    self._meta_by_client_hwnd.pop(k, None)
            else:
                self._meta_by_client[cid] = (0, meta)

    def begin_control_session(
        self,
        reason: str,
        capture_snapshot: bool = True,
        *,
        wait_timeout_s: float = 3.0,
    ) -> tuple[bool, dict[str, Any]]:
        caller = get_current_caller()
        ok, info = LEASE_MANAGER.acquire(caller, reason=reason, wait_timeout_s=wait_timeout_s)
        if not ok:
            return False, info
        with self._lock:
            if capture_snapshot and self.snapshot is None and not OVERLAY.is_in_session():
                self.snapshot = ForegroundSnapshot.capture()
        prefix = f"[{caller.host}] " if (caller.host and caller.host != "local" and not reason.startswith("[")) else ""
        OVERLAY.begin_session(f"{prefix}{reason}")
        return True, info

    def handback_control_session(
        self,
        restore_focus: bool = False,
        avoid_hwnd: int = 0,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        snap_lease = LEASE_MANAGER.snapshot()
        if not force and snap_lease["active_owner"] is not None and not snap_lease["can_takeover"]:
            owner = snap_lease["active_owner"]
            return {
                "ok": False,
                "busy": True,
                "code": "CONTROL_LEASE_HELD",
                "owner": owner,
                "message": f"当前由 {owner['host']} 持有控制权，不能由其他宿主强制释放。",
            }
        release_all_held_inputs()
        LEASE_MANAGER.release(force=force)
        OVERLAY.end_session()
        with self._lock:
            snap = self.snapshot
            self.snapshot = None
        restored = False
        if restore_focus and snap is not None:
            restored = snap.restore(avoid_hwnd=avoid_hwnd)
        return {
            "ok": True,
            "in_control": False,
            "focus_restored": restored,
            "message": "已交还控制权，屏幕边缘柔光框已关闭。",
        }

    def start_stop_signal_watcher(self) -> None:
        if self._stop_watch_started:
            return
        self._stop_watch_started = True
        sig_file = self.policy.state_file.parent / "stop_signal"
        last_mtime = sig_file.stat().st_mtime if sig_file.exists() else 0.0

        def _loop() -> None:
            nonlocal last_mtime
            while True:
                try:
                    if sig_file.exists():
                        mt = sig_file.stat().st_mtime
                        if mt > last_mtime:
                            last_mtime = mt
                            self.handback_control_session(restore_focus=False, force=True)
                except Exception:
                    pass
                time.sleep(0.25)

        threading.Thread(target=_loop, name="sixthsense-stop-watch", daemon=True).start()

    def resolve_hwnd(self, hwnd: int = 0, title_or_process: str = "") -> tuple[int, str, str]:
        target = hwnd
        if not target and title_or_process:
            needle = title_or_process.strip().lower()
            norm_needle = normalize_app_name(needle)
            for w in list_top_windows(include_minimized=True):
                if (
                    needle in w["title"].lower()
                    or needle in w["process"].lower()
                    or normalize_app_name(w["process"]) == norm_needle
                ):
                    target = w["hwnd"]
                    break
            if not target:
                raise RuntimeError(f"未找到匹配窗口: {title_or_process!r}")
        if target and not win32gui.IsWindow(target):
            raise RuntimeError(f"指定窗口 hwnd={target} 已关闭或无效。")
        if not target:
            target = win32gui.GetForegroundWindow()
        if not target or not win32gui.IsWindow(target):
            raise RuntimeError("未找到可用活动窗口。")
        title = (win32gui.GetWindowText(target) or "").strip()
        _, proc_name = get_window_process_info(target)
        return int(target), title, proc_name

    def enforce_window_access(self, hwnd: int = 0, title_or_process: str = "") -> tuple[int, str, str]:
        target, title, proc_name = self.resolve_hwnd(hwnd, title_or_process)
        allowed, msg = self.policy.is_allowed(proc_name)
        if not allowed:
            raise PermissionError(f"{msg}（当前窗口: '{title}' / 进程: '{proc_name}'）")
        return target, title, proc_name

    def _run_ocr(
        self,
        hwnd: int = 0,
        region: list[int] | None = None,
        window_only: bool = True,
        update_meta: bool = True,
    ) -> tuple[dict[str, Any], CaptureMeta]:
        if region and len(region) == 4:
            region_meta = self._get_capture_meta(hwnd=hwnd)
            if region_meta is not None:
                sx1, sy1 = region_meta.image_to_screen(region[0], region[1])
                sx2, sy2 = region_meta.image_to_screen(region[2], region[3])
            else:
                sx1, sy1, sx2, sy2 = [int(v) for v in region]
            _, meta, pil_img = capture_screen(
                region=(min(sx1, sx2), min(sy1, sy2), abs(sx2 - sx1), abs(sy2 - sy1)),
                max_width=1920,
            )
            res = ocr_image(pil_img, origin_x=meta.origin_x, origin_y=meta.origin_y, phys_width=meta.phys_width, phys_height=meta.phys_height)
            res["capture_method"] = "region"
            return res, meta

        if hwnd and (window_only or win32gui.GetForegroundWindow() != hwnd) and not win32gui.IsIconic(hwnd):
            _, meta, pil_img, method = capture_window_background(hwnd, max_width=1920)
            if method != "printwindow_blank":
                if update_meta:
                    self._store_capture_meta(meta, hwnd=hwnd)
                res = ocr_image(pil_img, origin_x=meta.origin_x, origin_y=meta.origin_y, phys_width=meta.phys_width, phys_height=meta.phys_height)
                res["capture_method"] = method
                return res, meta

        _, meta, pil_img = capture_screen(display_index=self.current_display, max_width=1920)
        if update_meta:
            self._store_capture_meta(meta, hwnd=0)
        res = ocr_image(pil_img, origin_x=meta.origin_x, origin_y=meta.origin_y, phys_width=meta.phys_width, phys_height=meta.phys_height)
        res["capture_method"] = "screen"
        return res, meta

    def inspect(
        self,
        *,
        hwnd: int = 0,
        title_or_process: str = "",
        mode: str = "uia",
        include_text: bool = True,
        include_screenshot: bool = False,
        annotate: bool = True,
        window_only: bool = True,
        query: str = "",
        max_elements: int = 160,
        max_width: int = 1280,
        include_words: bool = False,
    ) -> dict[str, Any]:
        target_hwnd, title, proc = self.enforce_window_access(hwnd, title_or_process)
        norm_mode = (mode or "uia").strip().lower()
        t0 = time.perf_counter()
        OVERLAY.set_observing(f"观察 {proc} ({norm_mode})")
        try:
            out: dict[str, Any] = {
                "ok": True,
                "mode": norm_mode,
                "hwnd": target_hwnd,
                "title": title,
                "process": proc,
                "foreground": (win32gui.GetForegroundWindow() == target_hwnd),
            }
            elements_for_ann: list[dict[str, Any]] | None = None

            if norm_mode in ("uia", "all"):
                info = inspect_window(hwnd=target_hwnd, max_elements=max_elements, include_text=include_text)
                elements_for_ann = info["elements"]
                out["element_count"] = info["element_count"]
                out["elapsed_ms"] = info["elapsed_ms"]
                out["compact_lines"] = info["compact_lines"]
                if include_text:
                    out["text"] = info.get("text", "")

            if norm_mode in ("ocr", "all") or query:
                ocr_res, meta = self._run_ocr(hwnd=target_hwnd, window_only=window_only, update_meta=True)
                if query:
                    hit = find_ocr_target(query, ocr_res)
                    out["query"] = query
                    out["query_match"] = (
                        {
                            "found": True,
                            "text": hit.text,
                            "screen_point": list(hit.screen_center),
                            "screen_rect": hit.screen_rect,
                        }
                        if hit is not None
                        else {"found": False}
                    )
                if not include_words and isinstance(ocr_res.get("lines"), list):
                    compact_ocr = dict(ocr_res)
                    compact_ocr["lines"] = [
                        {
                            "text": ln.get("text", ""),
                            "center": ln.get("center"),
                            "screen_rect": ln.get("screen_rect"),
                        }
                        for ln in ocr_res["lines"]
                    ]
                    out["ocr"] = compact_ocr
                else:
                    out["ocr"] = ocr_res
                out["capture"] = meta.to_dict()

            if include_screenshot or norm_mode == "snapshot":
                ann = elements_for_ann if annotate else None
                if (window_only or win32gui.GetForegroundWindow() != target_hwnd) and not win32gui.IsIconic(target_hwnd):
                    jpg, meta, _, method = capture_window_background(target_hwnd, max_width=max_width, annotations=ann)
                    if method == "printwindow_blank":
                        jpg, meta, _ = capture_screen(display_index=self.current_display, max_width=max_width, annotations=ann)
                        method = "screen_fallback"
                else:
                    jpg, meta, _ = capture_screen(display_index=self.current_display, max_width=max_width, annotations=ann)
                    method = "screen"
                self._store_capture_meta(meta, hwnd=target_hwnd if method not in ("screen", "screen_fallback") else 0)
                out["capture"] = meta.to_dict()
                out["capture_method"] = method
                out["jpeg_b64"] = encode_jpeg_b64(jpg)

            ACTION_LOG.record(
                state="observing",
                mode="silent_inspect",
                app=proc,
                action=f"inspect:{norm_mode}",
                target=query or title,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                ok=True,
                detail=f"elements={out.get('element_count', 0)}" if "element_count" in out else out.get("capture_method", ""),
            )
            return out
        finally:
            OVERLAY.end_observing()

    def open_application(self, app: str, url: str = "", new_window: bool = False, focus: bool = True) -> dict[str, Any]:
        norm = normalize_app_name(app)
        allowed, msg = self.policy.is_allowed(norm)
        if not allowed:
            return {"ok": False, "error": msg}

        exe = find_app_executable(app) or shutil.which(app) or shutil.which(norm)
        existing = [w for w in list_top_windows(include_minimized=True) if normalize_app_name(w["process"]) == norm]

        if norm in ("chrome", "msedge") and url:
            if not exe:
                return {"ok": False, "error": f"未找到浏览器可执行文件: {app}"}
            cmd = [exe] + (["--new-window"] if new_window else []) + [url]
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 6.0
            win = None
            while time.monotonic() < deadline:
                wins = [w for w in list_top_windows(include_minimized=True) if normalize_app_name(w["process"]) == norm]
                if wins:
                    win = wins[0]
                    if focus:
                        focus_window_hwnd(win["hwnd"])
                    break
                time.sleep(0.2)
            time.sleep(0.5)
            return {"ok": True, "app": norm, "opened_url": url, "window": win}

        if existing and not new_window:
            w = existing[0]
            if focus:
                focus_window_hwnd(w["hwnd"])
            return {"ok": True, "reused_existing": True, "focused": focus, "window": w}

        if not exe:
            return {"ok": False, "error": f"无法定位可执行程序: {app!r}"}
        args = [exe] + ([url] if url else [])
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            wins = [w for w in list_top_windows(include_minimized=True) if normalize_app_name(w["process"]) == norm]
            if wins:
                if focus:
                    focus_window_hwnd(wins[0]["hwnd"])
                return {"ok": True, "launched": exe, "focused": focus, "window": wins[0]}
            time.sleep(0.25)
        return {"ok": True, "launched": exe, "note": "进程已启动，等待顶层窗口就绪。"}

    def manage_window(self, action: str = "list", title_or_process: str = "", hwnd: int = 0) -> dict[str, Any]:
        act = (action or "list").strip().lower()
        if act == "list":
            return {"ok": True, "windows": list_top_windows(include_minimized=True)}

        target_hwnd, title, proc = self.enforce_window_access(hwnd, title_or_process)
        if act == "focus":
            ok = focus_window_hwnd(target_hwnd)
        elif act == "minimize":
            win32gui.ShowWindow(target_hwnd, win32con.SW_MINIMIZE)
            ok = True
        elif act == "maximize":
            win32gui.ShowWindow(target_hwnd, win32con.SW_MAXIMIZE)
            ok = True
        elif act == "restore":
            win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
            ok = True
        elif act == "close":
            if "antigravity" in proc.lower() or "antigravity" in title.lower():
                return {"ok": False, "blocked_sensitive": True, "error": "禁止关闭 Antigravity 主窗口。"}
            win32gui.PostMessage(target_hwnd, win32con.WM_CLOSE, 0, 0)
            ok = True
        else:
            return {"ok": False, "error": f"不支持的窗口动作: {action!r}"}
        return {"ok": ok, "action": act, "hwnd": target_hwnd, "title": win32gui.GetWindowText(target_hwnd), "process": proc}

    def _resolve_point(
        self,
        *,
        target: str = "",
        coordinate: list[int] | None = None,
        hwnd: int = 0,
        coord_space: str = "auto",
        ocr_fallback_visual: bool = False,
    ) -> tuple[int, int, str, bool]:
        if target:
            kind, _, value = parse_target_spec(target)
            if kind in ("ocr", "ocr_or_visual"):
                ocr_res, _ = self._run_ocr(hwnd=hwnd, window_only=bool(hwnd), update_meta=False)
                hit = find_ocr_target(value, ocr_res)
                if hit is not None:
                    sx, sy = hit.screen_center
                    is_pwd, pt_label = inspect_control_at_point(sx, sy)
                    return sx, sy, f"ocr:{hit.text!r}@({sx},{sy})" + (f" [{pt_label}]" if pt_label else ""), is_pwd
                if ocr_fallback_visual or kind == "ocr_or_visual":
                    res = locate_visual_target(
                        f"文字为“{value}”的按钮或控件",
                        hwnd=hwnd,
                        display_index=self.current_display,
                        window_only=bool(hwnd and win32gui.GetForegroundWindow() != hwnd),
                    )
                    if not res.get("found"):
                        raise ValueError(
                            str(res.get("error") or f"OCR 未识别到文本 {value!r}，且 Qwen3-VL 视觉回退未定位到该目标")
                        )
                    sx, sy = int(res["screen_point"][0]), int(res["screen_point"][1])
                    is_pwd, pt_label = inspect_control_at_point(sx, sy)
                    return (
                        sx,
                        sy,
                        f"ocr_fallback_visual:{res.get('label') or value}@({sx},{sy}) [{res['vlm_ms']}ms]"
                        + (f" [{pt_label}]" if pt_label else ""),
                        is_pwd,
                    )
                raise ValueError(
                    f"OCR 未识别到文本 {value!r}（可传 ocr_fallback_visual=true 或使用 ocr+visual:{value} 自动回退 Qwen3-VL）"
                )

            if kind == "visual":
                res = locate_visual_target(
                    value,
                    hwnd=hwnd,
                    display_index=self.current_display,
                    window_only=bool(hwnd and win32gui.GetForegroundWindow() != hwnd),
                )
                if not res.get("found"):
                    raise ValueError(str(res.get("error") or f"Qwen3-VL 未定位到视觉目标 {value!r}"))
                sx, sy = int(res["screen_point"][0]), int(res["screen_point"][1])
                is_pwd, pt_label = inspect_control_at_point(sx, sy)
                return (
                    sx,
                    sy,
                    f"visual:{res.get('label') or value}@({sx},{sy}) [{res['vlm_ms']}ms]"
                    + (f" [{pt_label}]" if pt_label else ""),
                    is_pwd,
                )

            rec, candidates = resolve_target(target, hwnd=hwnd or None)
            if rec is None:
                raise ValueError(f"UIA 未定位到控件 {target!r}（可改用 ocr:文字 或 visual:图标描述）")
            extra = f"（{len(candidates)}个候选中首个）" if len(candidates) > 1 else ""
            return rec.center[0], rec.center[1], f"{rec.ref} [{rec.short_type}] {rec.name!r}{extra}", rec.is_password

        if coordinate and len(coordinate) >= 2:
            cx, cy = float(coordinate[0]), float(coordinate[1])
            norm_cs = (coord_space or "auto").strip().lower()
            if norm_cs == "screen":
                norm_cs = "physical"
            meta = self._get_capture_meta(hwnd=hwnd, strict_window=(norm_cs == "auto"))
            use_img = (norm_cs == "image") or (norm_cs == "auto" and meta is not None)
            if use_img and meta is not None:
                sx, sy = meta.image_to_screen(cx, cy)
                desc = f"img({int(cx)},{int(cy)})->screen({sx},{sy})"
            else:
                sx, sy = int(cx), int(cy)
                desc = f"screen({sx},{sy})"
            is_pwd, pt_label = inspect_control_at_point(sx, sy)
            return sx, sy, (f"{desc} [{pt_label}]" if pt_label else desc), is_pwd

        raise ValueError("必须提供 target（@eN / 按钮:名 / id: / ocr: / visual:）或 coordinate([x, y])。")

    def _can_try_background_step(self, spec: dict[str, Any]) -> bool:
        act = str(spec.get("action") or "").strip().lower()
        if act in ("wait", "cursor_position"):
            return True
        if act in FOREGROUND_ONLY_ACTIONS:
            return False
        target = str(spec.get("target") or "").strip()
        if not target and act != "scroll":
            return False
        if target:
            kind, _, _ = parse_target_spec(target)
            if kind in ("ocr", "ocr_or_visual", "visual"):
                return False
        has_coord = bool(spec.get("coordinate"))
        if act in ("left_click", "click", "invoke", "set_value"):
            return bool(target) and not has_coord
        if act == "type":
            return bool(target) and not has_coord and not bool(spec.get("clear_first", False)) and str(spec.get("mode") or "auto") != "paste"
        if act == "scroll":
            return not has_coord
        return False

    def _wait_screen_stable(self, *, window_hwnd: int = 0, max_wait_s: float = 1.2, interval_s: float = 0.2) -> None:
        def _grab():
            if window_hwnd and win32gui.IsWindow(window_hwnd) and not win32gui.IsIconic(window_hwnd):
                _, _, im, m = capture_window_background(window_hwnd, max_width=640, jpeg_quality=60)
                if m != "printwindow_blank":
                    return im
            _, _, im = capture_screen(display_index=self.current_display, max_width=640, jpeg_quality=60)
            return im

        prev = _grab()
        deadline = time.monotonic() + max_wait_s
        while time.monotonic() < deadline:
            if OVERLAY.is_aborted():
                return
            time.sleep(interval_s)
            curr = _grab()
            if images_similar(prev, curr):
                return
            prev = curr

    def _exec_wait(self, spec: dict[str, Any], *, hwnd: int = 0, use_win_stab: bool = False) -> dict[str, Any]:
        until = str(spec.get("until") or "")
        gone = bool(spec.get("gone", False))
        raw_dur = spec.get("duration_ms")
        if raw_dur is None:
            raw_dur = spec.get("ms")
        if raw_dur is None and spec.get("seconds") is not None:
            raw_dur = int(float(spec["seconds"]) * 1000)
        timeout_ms = int(spec.get("timeout_ms") or (raw_dur if raw_dur is not None else 8000))

        if not until:
            sleep_ms = int(raw_dur) if raw_dur is not None else int(spec.get("timeout_ms") or 500)
            dur = min(max(0.05, sleep_ms / 1000.0), 15.0)
            deadline = time.monotonic() + dur
            while time.monotonic() < deadline:
                if OVERLAY.is_aborted():
                    return {"ok": False, "aborted": True, "error": "ABORTED_BY_ESC"}
                time.sleep(0.06)
            return {"ok": True, "action": "wait", "mode": "background", "waited_ms": int(dur * 1000)}

        if until.strip().lower() == "screen_stable":
            self._wait_screen_stable(window_hwnd=hwnd if use_win_stab else 0, max_wait_s=min(timeout_ms / 1000.0, 8.0))
            return {"ok": not OVERLAY.is_aborted(), "action": "wait", "until": "screen_stable"}

        deadline = time.monotonic() + max(0.5, timeout_ms / 1000.0)
        last_detail = ""
        while time.monotonic() < deadline:
            if OVERLAY.is_aborted():
                return {"ok": False, "aborted": True, "error": "ABORTED_BY_ESC"}
            ok, last_detail = check_wait_condition(until, hwnd=hwnd or None, gone=gone)
            if ok:
                return {"ok": True, "action": "wait", "mode": "background", "until": until, "gone": gone, "detail": last_detail}
            time.sleep(0.22)
        return {"ok": False, "action": "wait", "error": f"等待超时 ({timeout_ms}ms): {last_detail}"}

    def _exec_foreground_step(
        self,
        spec: dict[str, Any],
        *,
        hwnd: int = 0,
        coord_space: str = "auto",
        ocr_fallback_visual: bool = False,
    ) -> dict[str, Any]:
        if OVERLAY.is_aborted():
            return {"ok": False, "aborted": True, "error": "ABORTED_BY_ESC"}

        act = str(spec.get("action") or "").strip().lower()
        if act == "wait":
            return self._exec_wait(spec, hwnd=hwnd, use_win_stab=False)
        if act == "cursor_position":
            x, y = get_cursor_pos()
            return {"ok": True, "action": act, "cursor": [x, y]}

        dec, cat, s_reason = inspect_action_safety(spec, held_keys=get_held_key_names())
        if dec != "allow":
            self.handback_control_session(restore_focus=False)
            return {"ok": False, "blocked_sensitive": True, "handback_to_user": True, "category": cat, "error": s_reason}

        if hwnd and win32gui.IsWindow(hwnd):
            ensure_foreground(hwnd)

        target = str(spec.get("target") or "").strip()
        coord = spec.get("coordinate")
        end_coord = spec.get("end_coordinate")
        text = str(spec.get("text") or "")
        direction = str(spec.get("direction") or "down")
        amount = int(spec.get("amount") or 4)
        clear_first = bool(spec.get("clear_first", False))
        mode = str(spec.get("mode") or "auto")

        step_ocr_fallback = bool(spec.get("ocr_fallback_visual", ocr_fallback_visual))
        step_coord_space = str(spec.get("coord_space") or coord_space)

        def _safe_point(t: str = "", c: list[int] | None = None) -> tuple[int, int, str]:
            px, py, pdesc, is_pwd = self._resolve_point(
                target=t,
                coordinate=c,
                hwnd=hwnd,
                coord_space=step_coord_space,
                ocr_fallback_visual=step_ocr_fallback,
            )
            dec2, cat2, reason2 = inspect_action_safety(spec, is_password=is_pwd, resolved_label=pdesc)
            if dec2 != "allow":
                raise PermissionError(f"SENSITIVE_BLOCK::{cat2}::{reason2}")
            return px, py, pdesc

        try:
            if act in ("left_click", "click", "double_click", "triple_click", "right_click", "middle_click", "x1_click", "x2_click"):
                x, y, desc = _safe_point(target, coord)
                OVERLAY.flash_target(x, y, label=desc)
                btn_map = {"right_click": "right", "middle_click": "middle", "x1_click": "x1", "x2_click": "x2"}
                btn = btn_map.get(act, "left")
                clicks = 2 if act == "double_click" else (3 if act == "triple_click" else 1)
                mouse_click(x, y, button=btn, clicks=clicks)
                return {"ok": True, "action": act, "mode": "takeover", "button": btn, "point": [x, y], "resolved": desc}

            if act == "mouse_move":
                x, y, desc = _safe_point(target, coord)
                OVERLAY.flash_target(x, y, label=desc, duration_ms=220)
                mouse_move(x, y, smooth=True)
                return {"ok": True, "action": act, "mode": "takeover", "point": [x, y], "resolved": desc}

            if act in ("mouse_down", "mouse_up"):
                btn = str(spec.get("button") or "left").strip().lower()
                x, y, desc = (None, None, "current cursor")
                if target or coord:
                    x, y, desc = _safe_point(target, coord)
                    OVERLAY.flash_target(x, y, label=desc)
                (mouse_down if act == "mouse_down" else mouse_up)(x, y, button=btn)
                return {"ok": True, "action": act, "mode": "takeover", "button": btn, "resolved": desc}

            if act in ("left_click_drag", "right_click_drag", "middle_click_drag", "drag"):
                drag_btn = "right" if act == "right_click_drag" else ("middle" if act == "middle_click_drag" else "left")
                x1, y1, d1 = _safe_point(target, coord)
                if not end_coord or len(end_coord) < 2:
                    raise ValueError(f"{act} 需要 end_coordinate=[x2, y2]")
                x2, y2, d2 = _safe_point("", end_coord)
                OVERLAY.flash_target(x1, y1, label=f"drag start")
                mouse_drag(x1, y1, x2, y2, button=drag_btn)
                OVERLAY.flash_target(x2, y2, label=f"drag end")
                return {"ok": True, "action": act, "mode": "takeover", "from": [x1, y1], "to": [x2, y2], "resolved": f"{d1} -> {d2}"}

            if act == "scroll":
                x, y, desc = None, None, "current cursor"
                if target or coord:
                    x, y, desc = _safe_point(target, coord)
                elif hwnd and win32gui.IsWindow(hwnd):
                    l, t, r, b = win32gui.GetWindowRect(hwnd)
                    x, y = (l + r) // 2, (t + b) // 2
                    desc = f"window_center({x},{y})"
                if x is not None and y is not None:
                    OVERLAY.flash_target(x, y, label=f"scroll:{direction}", duration_ms=220)
                mouse_scroll(x, y, direction=direction, amount=amount)
                return {"ok": True, "action": act, "mode": "takeover", "direction": direction, "amount": amount, "at": desc}

            if act == "type":
                desc = "focused control"
                if target or coord:
                    x, y, desc = _safe_point(target, coord)
                    OVERLAY.flash_target(x, y, label=desc)
                    try_uia_focus_at_point(x, y)
                    mouse_click(x, y, button="left", clicks=1)
                    time.sleep(0.06)
                smart_type(text, mode=mode, clear_first=clear_first)
                return {"ok": True, "action": act, "mode": "takeover", "chars": len(text), "resolved": desc}

            if act == "set_value":
                x, y, desc = _safe_point(target, coord)
                if not try_uia_set_value_at_point(x, y, text):
                    mouse_click(x, y, button="left", clicks=1)
                    time.sleep(0.05)
                    smart_type(text, mode=mode, clear_first=True)
                    return {"ok": True, "action": act, "mode": "takeover", "fallback": "smart_type", "resolved": desc}
                return {"ok": True, "action": act, "mode": "takeover", "via": "UIA ValuePattern", "resolved": desc}

            if act in ("key_down", "key_up", "key", "hotkey"):
                combo = text or str(spec.get("key") or "")
                if not combo:
                    raise ValueError(f"{act} 需要提供 text 或 key")
                if act == "key_down":
                    key_down(combo)
                elif act == "key_up":
                    key_up(combo)
                else:
                    key_press(combo)
                return {"ok": True, "action": act, "mode": "takeover", "combo": combo}
        except PermissionError as pe:
            msg = str(pe)
            if msg.startswith("SENSITIVE_BLOCK::"):
                _, cat, reason = msg.split("::", 2)
                self.handback_control_session(restore_focus=False)
                return {"ok": False, "blocked_sensitive": True, "handback_to_user": True, "category": cat, "error": reason}
            raise

        raise ValueError(f"不支持的动作类型: {act!r}")

    def run_act(
        self,
        actions: list[dict[str, Any]],
        *,
        hwnd: int = 0,
        title_or_process: str = "",
        execution_mode: str = "auto",
        finish: str = "screenshot",
        verify_expect: str = "",
        settle_ms: int = 120,
        hold_control: bool = False,
        restore_focus: bool = False,
        window_only: bool = False,
        max_width: int = 1280,
        coord_space: str = "auto",
        ocr_fallback_visual: bool = False,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        if not actions:
            return {"ok": False, "error": "actions 不能为空"}

        exec_mode = (execution_mode or "auto").strip().lower()
        bad_idx, dec, cat, s_reason = inspect_batch_safety(actions, initial_held=get_held_key_names())
        if dec != "allow":
            self.handback_control_session(restore_focus=False)
            return {
                "ok": False,
                "blocked_sensitive": True,
                "handback_to_user": True,
                "category": cat,
                "error": f"第 {bad_idx} 步触发安全拦截: {s_reason}",
            }

        try:
            target_hwnd, title, proc = self.enforce_window_access(hwnd, title_or_process)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}

        before_snap = capture_silent_snapshot(target_hwnd, include_text=True, include_ocr=False) if verify_expect else None
        _, _, before_pil = capture_screen(display_index=self.current_display, max_width=640, jpeg_quality=60)

        in_takeover = exec_mode == "takeover"
        session_started = False
        lease_busy: dict[str, Any] | None = None
        bg_step_count = 0
        fg_step_count = 0
        caller = get_current_caller()
        host_tag = f"[{caller.host}] " if (caller.host and caller.host != "local") else ""

        def _enter_takeover(label: str) -> bool:
            nonlocal in_takeover, session_started, lease_busy
            in_takeover = True
            if not session_started:
                lease_res = self.begin_control_session(f"控制 {proc}: {label}", capture_snapshot=True)
                if isinstance(lease_res, tuple) and len(lease_res) == 2:
                    ok_lease, lease_info = lease_res
                else:
                    ok_lease, lease_info = True, {}
                if not ok_lease:
                    in_takeover = False
                    lease_busy = lease_info
                    return False
                session_started = True
            else:
                LEASE_MANAGER.refresh(reason=f"控制 {proc}: {label}")
                OVERLAY.update_status(f"{host_tag}{proc} {label}")
            if target_hwnd and win32gui.IsWindow(target_hwnd):
                ensure_foreground(target_hwnd)
            return True

        if in_takeover:
            if not _enter_takeover(f"执行 {len(actions)} 步"):
                return lease_busy or {"ok": False, "busy": True, "code": "CONTROL_LEASE_HELD", "error": "控制权正被其他宿主占用"}

        results: list[dict[str, Any]] = []
        aborted = False
        failed = False
        try:
            for idx, spec in enumerate(actions, start=1):
                if in_takeover and OVERLAY.is_aborted():
                    aborted = True
                    results.append({"step": idx, "ok": False, "aborted": True, "error": "ABORTED_BY_ESC"})
                    break

                act = str(spec.get("action") or "").strip().lower()
                step_label = f"[{idx}/{len(actions)}] {act} {str(spec.get('target') or spec.get('text') or '')[:18]}"
                prefer_bg = (
                    exec_mode != "takeover"
                    and self._can_try_background_step(spec)
                    and not get_held_key_names()
                )
                if prefer_bg:
                    if act == "wait":
                        res = self._exec_wait(spec, hwnd=target_hwnd, use_win_stab=not in_takeover)
                    elif act == "cursor_position":
                        x, y = get_cursor_pos()
                        res = {"ok": True, "action": act, "mode": "background", "cursor": [x, y]}
                    else:
                        res = try_background_uia_action(
                            action=act,
                            target=str(spec.get("target") or ""),
                            text=str(spec.get("text") or ""),
                            direction=str(spec.get("direction") or "down"),
                            amount=int(spec.get("amount") or 4),
                            hwnd=target_hwnd,
                        )
                        if res.get("ok"):
                            bg_step_count += 1
                        elif res.get("needs_takeover") and exec_mode == "auto":
                            if not _enter_takeover(step_label):
                                return lease_busy or {"ok": False, "busy": True, "code": "CONTROL_LEASE_HELD"}
                            try:
                                res = self._exec_foreground_step(
                                    spec,
                                    hwnd=target_hwnd,
                                    coord_space=coord_space,
                                    ocr_fallback_visual=ocr_fallback_visual,
                                )
                                res["escalated_from_background"] = True
                                fg_step_count += 1
                            except Exception as exc:
                                res = {"ok": False, "action": act, "error": str(exc)}
                elif exec_mode == "background":
                    res = {"ok": False, "needs_takeover": True, "action": act, "error": f"步骤 {idx} 需要前台键鼠"}
                else:
                    if not _enter_takeover(step_label):
                        return lease_busy or {"ok": False, "busy": True, "code": "CONTROL_LEASE_HELD"}
                    try:
                        res = self._exec_foreground_step(
                            spec,
                            hwnd=target_hwnd,
                            coord_space=coord_space,
                            ocr_fallback_visual=ocr_fallback_visual,
                        )
                        fg_step_count += 1
                    except Exception as exc:
                        res = {"ok": False, "action": act, "error": str(exc)}

                res["step"] = idx
                results.append(res)
                ACTION_LOG.record(
                    state="paused" if res.get("aborted") else ("controlling" if res.get("mode") == "takeover" else "observing"),
                    mode=str(res.get("mode") or ("takeover" if in_takeover else "background")),
                    app=proc,
                    action=act,
                    target=str(res.get("resolved") or spec.get("target") or spec.get("text") or spec.get("coordinate") or ""),
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=bool(res.get("ok")),
                    detail=str(res.get("error") or ""),
                    is_password=bool(res.get("category") == "password_field"),
                )
                if res.get("aborted"):
                    aborted = True
                    break
                if not res.get("ok"):
                    failed = True
                    break
                time.sleep(0.05)

            if not aborted and not failed and settle_ms > 0:
                time.sleep(min(1500, settle_ms) / 1000.0)
        finally:
            if session_started:
                release_all_held_inputs()
                if hold_control and not aborted and not failed:
                    LEASE_MANAGER.refresh(reason=f"持有 {proc} · 等待下一步")
                    OVERLAY.park_session(f"{host_tag}SixthSense 持有 {proc} · 等待下一步")
                else:
                    # Deterministic default: hide glow border and release lease as soon as the action finishes
                    LEASE_MANAGER.release()
                    OVERLAY.end_session()
                    with self._lock:
                        snap = self.snapshot if (restore_focus and not aborted) else None
                        self.snapshot = None
                    if snap is not None:
                        snap.restore(avoid_hwnd=target_hwnd)

        cur_hwnd = target_hwnd if win32gui.IsWindow(target_hwnd) else int(win32gui.GetForegroundWindow() or 0)
        cur_title = win32gui.GetWindowText(cur_hwnd) if cur_hwnd else title
        _, _, after_pil = capture_screen(display_index=self.current_display, max_width=640, jpeg_quality=60)
        delta_pct = image_delta_pct(before_pil, after_pil)

        if fg_step_count == 0 and not in_takeover:
            exec_used = "silent_background"
        elif bg_step_count > 0 and fg_step_count > 0:
            exec_used = "hybrid_silent_first"
        else:
            exec_used = "foreground_takeover"

        payload: dict[str, Any] = {
            "ok": (not failed and not aborted),
            "execution_used": exec_used,
            "background_steps": bg_step_count,
            "takeover_steps": fg_step_count,
            "in_control_session": OVERLAY.is_in_session() and not aborted,
            "aborted_by_esc": aborted,
            "completed_steps": sum(1 for r in results if r.get("ok")),
            "total_steps": len(actions),
            "hwnd": cur_hwnd,
            "window": cur_title,
            "process": proc,
            "frame_delta_pct": delta_pct,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "host": caller.host,
            "steps": results,
        }
        if payload["ok"] and fg_step_count > 0 and delta_pct < 0.05:
            acted = {str(s.get("action") or "").strip().lower() for s in actions}
            if acted & {"click", "left_click", "double_click", "scroll"}:
                payload["hint"] = (
                    "画面几乎无变化 (frame_delta_pct<0.05)。点击网页文本/链接建议优先使用 "
                    "target='ocr+visual:关键词'（避免手算坐标或 image/physical 坐标空间偏差）；"
                    "滚动前请先点击内容区获取焦点或增大 amount（如 6~10）。"
                )

        if verify_expect and before_snap is not None and cur_hwnd:
            need_ocr = verify_expect.lower().startswith("ocr:")
            after_snap = capture_silent_snapshot(cur_hwnd, include_text=True, include_ocr=need_ocr)
            delta = diff_ui_snapshots(before_snap, after_snap)
            expect_ok, expect_detail = check_expectation(verify_expect, after_snap, delta)
            payload["verified"] = expect_ok
            payload["verification_detail"] = expect_detail
            payload["ui_delta"] = delta
            if not expect_ok:
                payload["ok"] = False

        fin = (finish or "none").strip().lower()
        if fin == "screenshot" and cur_hwnd:
            use_bg = (not in_takeover or window_only) and win32gui.GetForegroundWindow() != cur_hwnd and not win32gui.IsIconic(cur_hwnd)
            if use_bg:
                jpg, meta, _, cap_m = capture_window_background(cur_hwnd, max_width=max_width)
                if cap_m == "printwindow_blank":
                    jpg, meta, _ = capture_screen(display_index=self.current_display, max_width=max_width)
                    cap_m = "screen"
            else:
                jpg, meta, _ = capture_screen(display_index=self.current_display, max_width=max_width)
                cap_m = "screen"
            self._store_capture_meta(meta, hwnd=cur_hwnd if cap_m != "screen" else 0)
            payload["capture_method"] = cap_m
            payload["capture"] = meta.to_dict()
            payload["jpeg_b64"] = encode_jpeg_b64(jpg)
        return payload
