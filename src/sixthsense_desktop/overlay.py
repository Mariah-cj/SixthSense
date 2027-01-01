"""Click-through 4-state soft-glow border, status pill, target reticle, Esc kill switch & tray sync."""

from __future__ import annotations

import ctypes
import math
import queue
import threading
import time
import tkinter as tk
from collections import deque
from ctypes import wintypes
from typing import Any, Callable

from .action_log import ACTION_LOG
from .tray import SystemTray
from .win32_input import release_all_modifiers

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetParent.argtypes = [wintypes.HWND]
_user32.GetParent.restype = wintypes.HWND
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = wintypes.LONG
_user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
_user32.SetWindowLongW.restype = wintypes.LONG
_user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

WDA_EXCLUDEFROMCAPTURE = 0x00000011
VK_ESCAPE = 0x1B

VALID_STATES: tuple[str, ...] = ("idle", "observing", "controlling", "paused")
MIN_VISIBLE_MS = 260
PAUSE_FLASH_MS = 1200

_PALETTES: dict[str, tuple[tuple[int, int, str, float], ...]] = {
    "controlling": (
        (0, 4, "#FF7A1A", 0.90),
        (4, 10, "#FF9A3C", 0.42),
        (14, 18, "#FFC285", 0.18),
    ),
    "observing": (
        (0, 3, "#0EA5E9", 0.55),
        (3, 6, "#38BDF8", 0.24),
    ),
    "paused": (
        (0, 5, "#E53935", 0.92),
        (5, 11, "#EF5350", 0.44),
        (16, 16, "#FF8A80", 0.18),
    ),
}

_PILL_ACCENT: dict[str, str] = {
    "controlling": "#FF7A1A",
    "observing": "#0EA5E9",
    "paused": "#E53935",
    "idle": "#10B981",
}


def _apply_window_style(tk_win: tk.Misc, *, click_through: bool = True) -> int:
    try:
        tk_win.update_idletasks()
        hwnd = int(_user32.GetParent(tk_win.winfo_id()) or tk_win.winfo_id())
        style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        new_style = style | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE
        if click_through:
            new_style |= WS_EX_TRANSPARENT
        _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
        _user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(WDA_EXCLUDEFROMCAPTURE))
        return hwnd
    except Exception:
        return 0


def _raise_no_activate(hwnd: int) -> None:
    if not hwnd:
        return
    try:
        _user32.SetWindowPos(
            wintypes.HWND(hwnd),
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
    except Exception:
        pass


class ControlOverlay:
    """Thread-safe controller for SixthSense v2.2 4-state shell (border, pill, reticle, log, tray)."""

    def __init__(self, *, min_visible_ms: int = MIN_VISIBLE_MS, pause_flash_ms: int = PAUSE_FLASH_MS) -> None:
        self._cmd_q: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._abort_event = threading.Event()
        self._session_event = threading.Event()
        self._started = False
        self._lock = threading.Lock()
        self._ui_thread: threading.Thread | None = None
        self._esc_thread: threading.Thread | None = None
        self._tray: SystemTray | None = None
        self._on_quit: Callable[[], None] | None = None

        self._state = "idle"
        self._session_label = ""
        self._session_started_at = 0.0
        self._shown_at = 0.0
        self._visible = False
        self._min_visible_ms = max(0, int(min_visible_ms))
        self._pause_flash_ms = max(1200, int(pause_flash_ms))
        self._recent_reticles: deque[dict[str, Any]] = deque(maxlen=40)
        self._hide_timer: threading.Timer | None = None
        self._pause_timer: threading.Timer | None = None

    def attach_tray(self, tray: SystemTray | None) -> None:
        self._tray = tray
        if tray is not None:
            tray.set_state(self._state, self._session_label)

    def set_quit_handler(self, handler: Callable[[], None] | None) -> None:
        self._on_quit = handler

    def _handle_tray_quit(self) -> None:
        cb = self._on_quit
        if cb is not None:
            try:
                cb()
            except Exception:
                pass
        else:
            self.shutdown()

    def shutdown(self) -> None:
        """Stop timers, hide overlay windows, and remove the Win32 tray icon cleanly."""
        self._cancel_timers()
        self._session_event.clear()
        self._visible = False
        self._state = "idle"
        try:
            self._cmd_q.put_nowait(("hide", None))
        except Exception:
            pass
        tray = self._tray
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass

    def _sync_tray(self, state: str, detail: str = "") -> None:
        tray = self._tray
        if tray is not None:
            try:
                tray.set_state(state, detail)
            except Exception:
                pass

    def _cancel_timers(self) -> None:
        for attr in ("_hide_timer", "_pause_timer"):
            t = getattr(self, attr, None)
            if t is not None:
                try:
                    t.cancel()
                except Exception:
                    pass
                setattr(self, attr, None)

    def ensure_started(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._ui_thread = threading.Thread(target=self._run_tk_loop, name="sixthsense-overlay", daemon=True)
            self._ui_thread.start()
            self._esc_thread = threading.Thread(target=self._watch_esc_loop, name="sixthsense-esc", daemon=True)
            self._esc_thread.start()
        if self._tray is None:
            tray = SystemTray(
                on_abort=self.trigger_abort,
                on_show_log=self.show_log_window,
                on_test_overlay=lambda: self.test_overlay(duration_ms=1500),
                on_restart_shell=self.restart_ui,
                on_quit=self._handle_tray_quit,
            )
            self._tray = tray
            tray.ensure_started(timeout_s=1.0)
            tray.set_state(self._state, self._session_label)

    def get_state(self) -> str:
        return self._state

    def is_in_session(self) -> bool:
        return self._session_event.is_set()

    def session_info(self) -> dict[str, Any]:
        from .lease import LEASE_MANAGER

        tray_info = self._tray.state_info() if self._tray is not None else {"tray_alive": False}
        lease_info = LEASE_MANAGER.snapshot()
        return {
            "version": "2.5.2",
            "state": self._state,
            "in_control": self._session_event.is_set(),
            "aborted_by_esc": self._abort_event.is_set(),
            "status": self._session_label,
            "duration_sec": round(time.time() - self._session_started_at, 2) if self._session_event.is_set() else 0.0,
            "visible": bool(self._visible),
            "overlay_visible": bool(self._visible),
            "ui_thread_alive": bool(self._ui_thread and self._ui_thread.is_alive()),
            "esc_thread_alive": bool(self._esc_thread and self._esc_thread.is_alive()),
            "tray_alive": bool(tray_info.get("tray_alive", False)),
            "tray_tooltip": str(tray_info.get("tray_tooltip", "")),
            "history_count": ACTION_LOG.count(),
            "recent_reticles": list(self._recent_reticles)[-5:],
            **lease_info,
        }

    def set_state(self, state: str, status_text: str = "") -> None:
        norm = state if state in VALID_STATES else "idle"
        self._cancel_timers()
        self._state = norm
        if norm == "controlling":
            self.begin_session(status_text or "SixthSense 正在接管键鼠")
        elif norm == "observing":
            self.set_observing(status_text or "静默观察中")
        elif norm == "paused":
            self.trigger_abort()
        else:
            self._session_event.clear()
            self._session_label = ""
            self._visible = False
            self._sync_tray("idle", "")
            if self._started:
                self._cmd_q.put(("hide", ""))

    def set_observing(self, status_text: str = "静默观察中") -> None:
        self.ensure_started()
        if self._session_event.is_set():
            return  # never downgrade an active controlling session
        self._cancel_timers()
        self._state = "observing"
        self._session_label = status_text
        self._sync_tray("observing", status_text)

    def end_observing(self) -> None:
        if self._session_event.is_set():
            return
        if self._state == "observing":
            self._state = "idle"
            self._session_label = ""
            self._sync_tray("idle", "")

    def begin_session(self, status_text: str = "SixthSense 正在接管键鼠") -> None:
        """Enter controlling state and display border + pill until end_session()."""
        self.ensure_started()
        self._cancel_timers()
        self._abort_event.clear()
        now = time.monotonic()
        if not self._session_event.is_set():
            self._session_started_at = time.time()
            self._shown_at = now
        self._session_event.set()
        self._state = "controlling"
        self._session_label = status_text
        self._visible = True
        self._sync_tray("controlling", status_text)
        self._cmd_q.put(("show", ("controlling", status_text)))

    def begin_action(self, status_text: str) -> None:
        self.begin_session(status_text)

    def update_status(self, status_text: str) -> None:
        self._session_label = status_text
        if self._session_event.is_set():
            self._sync_tray("controlling", status_text)
            if self._started:
                self._cmd_q.put(("update", status_text))

    def park_session(self, status_text: str = "SixthSense 持有控制权 · 等待下一步") -> None:
        if self._started and self._session_event.is_set() and not self._abort_event.is_set():
            self._session_label = status_text
            self._sync_tray("controlling", status_text)
            self._cmd_q.put(("update", status_text))

    def end_session(self) -> None:
        """Hand control back; enforce min_visible_ms so short clicks stay visibly identifiable."""
        self._cancel_timers()
        self._session_event.clear()
        self._session_label = ""
        elapsed_ms = (time.monotonic() - self._shown_at) * 1000.0 if self._shown_at else float(self._min_visible_ms)
        remaining_ms = max(0.0, self._min_visible_ms - elapsed_ms)

        if self._state != "paused":
            self._state = "idle"
            self._sync_tray("idle", "")

        if remaining_ms > 10.0 and self._started:
            def _delayed_hide() -> None:
                if not self._session_event.is_set() and self._state == "idle":
                    self._visible = False
                    self._cmd_q.put(("hide", ""))

            self._hide_timer = threading.Timer(remaining_ms / 1000.0, _delayed_hide)
            self._hide_timer.daemon = True
            self._hide_timer.start()
        else:
            self._visible = False
            if self._started:
                self._cmd_q.put(("hide", ""))

    def end_action(self) -> None:
        self.end_session()

    def trigger_abort(self) -> None:
        """Immediate human takeover via Esc, pill Stop button, or tray menu."""
        from .lease import LEASE_MANAGER

        self._cancel_timers()
        self._abort_event.set()
        self._session_event.clear()
        LEASE_MANAGER.release(force=True)
        self._state = "paused"
        msg = "⏸ 已按 Esc 暂停 · 控制权已交还"
        self._session_label = msg
        self._visible = True
        release_all_modifiers()
        self._sync_tray("paused", "已暂停，控制权已交还")
        if self._started:
            self._cmd_q.put(("show_paused", msg))

        def _recover_idle() -> None:
            if not self._session_event.is_set() and self._state == "paused":
                self._state = "idle"
                self._session_label = ""
                self._visible = False
                self._sync_tray("idle", "")
                if self._started:
                    self._cmd_q.put(("hide", ""))

        self._pause_timer = threading.Timer(self._pause_flash_ms / 1000.0, _recover_idle)
        self._pause_timer.daemon = True
        self._pause_timer.start()

    def flash_target(self, x: int, y: int, label: str = "", duration_ms: int = 260) -> dict[str, Any]:
        """Flash a click-through, capture-excluded reticle ring at exact screen coordinates."""
        dur = max(200, min(600, int(duration_ms)))
        ev = {
            "x": int(x),
            "y": int(y),
            "label": (label or "")[:32],
            "duration_ms": dur,
            "ts": round(time.time(), 3),
        }
        self._recent_reticles.append(ev)
        if self._started:
            self._cmd_q.put(("reticle", ev))
        return ev

    def test_overlay(self, duration_ms: int = 1500) -> dict[str, Any]:
        """Non-invasive visual self-test: glow border + pill + center reticle, zero input injected."""
        self.ensure_started()
        dur = max(400, min(5000, int(duration_ms)))
        self.begin_session("SixthSense 自检提示 · 未发送任何键鼠")
        try:
            cx = int(_user32.GetSystemMetrics(0)) // 2
            cy = int(_user32.GetSystemMetrics(1)) // 2
        except Exception:
            cx, cy = 960, 540
        self.flash_target(cx, cy, label="自检落点光圈", duration_ms=min(550, dur))

        def _finish() -> None:
            if not self._abort_event.is_set() and self._state == "controlling":
                self.end_session()

        t = threading.Timer(dur / 1000.0, _finish)
        t.daemon = True
        t.start()
        return {"ok": True, "duration_ms": dur, "reticle": [cx, cy], "state": self._state}

    def show_log_window(self) -> None:
        self.ensure_started()
        self._cmd_q.put(("show_log", ""))

    def restart_ui(self) -> None:
        self.ensure_started()
        self._sync_tray(self._state, self._session_label)
        self._cmd_q.put(("resync", self._state))

    def is_aborted(self) -> bool:
        return self._abort_event.is_set()

    def clear_abort(self) -> None:
        self._abort_event.clear()

    def _watch_esc_loop(self) -> None:
        while True:
            if self._session_event.is_set():
                if _user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000:
                    self.trigger_abort()
                    time.sleep(0.35)
                else:
                    time.sleep(0.025)
            else:
                time.sleep(0.1)

    def _run_tk_loop(self) -> None:
        try:
            root = tk.Tk()
            root.withdraw()
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()

            def _make_rings(palette: tuple[tuple[int, int, str, float], ...]):
                items: list[tuple[tk.Toplevel, int, float]] = []
                for inset, thick, color, base_alpha in palette:
                    geoms = [
                        f"{max(1, sw - 2 * inset)}x{thick}+{inset}+{inset}",
                        f"{max(1, sw - 2 * inset)}x{thick}+{inset}+{max(0, sh - inset - thick)}",
                        f"{thick}x{max(1, sh - 2 * inset - 2 * thick)}+{inset}+{inset + thick}",
                        f"{thick}x{max(1, sh - 2 * inset - 2 * thick)}+{max(0, sw - inset - thick)}+{inset + thick}",
                    ]
                    for g in geoms:
                        w = tk.Toplevel(root)
                        w.overrideredirect(True)
                        w.attributes("-topmost", True)
                        w.attributes("-alpha", base_alpha)
                        w.configure(bg=color)
                        w.geometry(g)
                        w.withdraw()
                        hwnd = _apply_window_style(w, click_through=True)
                        items.append((w, hwnd, base_alpha))
                return items

            ring_sets: dict[str, list[tuple[tk.Toplevel, int, float]]] = {
                "controlling": _make_rings(_PALETTES["controlling"]),
                "paused": _make_rings(_PALETTES["paused"]),
            }

            # Top status pill (clickable stop button, excluded from capture)
            pill = tk.Toplevel(root)
            pill.overrideredirect(True)
            pill.attributes("-topmost", True)
            pill.attributes("-alpha", 0.94)
            pill.configure(bg="#18181D")
            frame = tk.Frame(pill, bg="#18181D", highlightbackground="#FF7A1A", highlightthickness=2, padx=14, pady=6)
            frame.pack(fill="both", expand=True)

            label_var = tk.StringVar(value="⚡ SixthSense 正在接管键鼠 · 按 Esc 立即停止")
            lbl = tk.Label(
                frame,
                textvariable=label_var,
                bg="#18181D",
                fg="#FFF7ED",
                font=("Microsoft YaHei UI", 9, "bold"),
            )
            lbl.pack(side="left", padx=(0, 12))

            stop_btn = tk.Button(
                frame,
                text="交还控制 (Esc)",
                command=self.trigger_abort,
                bg="#FF7A1A",
                fg="#FFFFFF",
                activebackground="#E53935",
                activeforeground="#FFFFFF",
                relief="flat",
                font=("Microsoft YaHei UI", 8, "bold"),
                padx=9,
                pady=2,
                cursor="hand2",
            )
            stop_btn.pack(side="right")
            pill.withdraw()
            pill_hwnd = _apply_window_style(pill, click_through=False)

            # Click-through target reticle window (transparent chroma key)
            reticle_win = tk.Toplevel(root)
            reticle_win.overrideredirect(True)
            reticle_win.attributes("-topmost", True)
            chroma = "#010203"
            reticle_win.configure(bg=chroma)
            try:
                reticle_win.attributes("-transparentcolor", chroma)
            except Exception:
                pass
            reticle_size = 64
            canvas = tk.Canvas(reticle_win, width=reticle_size, height=reticle_size, bg=chroma, highlightthickness=0)
            canvas.pack()
            c = reticle_size // 2
            canvas.create_oval(6, 6, reticle_size - 6, reticle_size - 6, outline="#FF7A1A", width=3)
            canvas.create_oval(16, 16, reticle_size - 16, reticle_size - 16, outline="#FFF7ED", width=1)
            canvas.create_line(c - 12, c, c + 12, c, fill="#FF7A1A", width=2)
            canvas.create_line(c, c - 12, c, c + 12, fill="#FF7A1A", width=2)
            reticle_win.withdraw()
            reticle_hwnd = _apply_window_style(reticle_win, click_through=True)
            reticle_hide_id: str | None = None

            log_win: tk.Toplevel | None = None
            active_mode = ""
            breathe_mode = False

            def _place_pill() -> None:
                pill.update_idletasks()
                pw = pill.winfo_reqwidth()
                px = max(12, (sw - pw) // 2)
                pill.geometry(f"+{px}+14")

            def _hide_rings() -> None:
                for items in ring_sets.values():
                    for w, _, _ in items:
                        w.withdraw()

            def _show_rings(kind: str) -> None:
                _hide_rings()
                for w, hwnd, base_alpha in ring_sets.get(kind, []):
                    w.attributes("-alpha", base_alpha)
                    w.deiconify()
                    _raise_no_activate(hwnd)

            def _open_log_popup() -> None:
                nonlocal log_win
                if log_win is not None and log_win.winfo_exists():
                    log_win.deiconify()
                    log_win.lift()
                    return
                lw = tk.Toplevel(root)
                lw.title("SixthSense 最近操作记录（只读 · 已脱敏）")
                lw.geometry("760x380")
                lw.configure(bg="#18181D")
                lw.attributes("-topmost", True)
                txt = tk.Text(
                    lw,
                    bg="#121216",
                    fg="#E5E7EB",
                    font=("Consolas", 9),
                    wrap="none",
                    relief="flat",
                    padx=10,
                    pady=8,
                )
                txt.pack(fill="both", expand=True, padx=10, pady=(10, 6))

                def _refresh() -> None:
                    rows = ACTION_LOG.recent(50)
                    lines = ["时间     | 状态        | 模式               | 应用             | 动作           | 耗时(ms) | 目标 / 详情"]
                    lines.append("-" * 110)
                    for r in rows:
                        ok_s = "OK" if r["ok"] else "ERR"
                        lines.append(
                            f"{r['ts']} | {r['state']:<11} | {r['mode']:<18} | {r['app']:<16} | {r['action']:<14} | {r['elapsed_ms']:>7.1f} | [{ok_s}] {r['target']} {r['detail']}"
                        )
                    txt.configure(state="normal")
                    txt.delete("1.0", "end")
                    txt.insert("1.0", "\n".join(lines))
                    txt.configure(state="disabled")

                btn_bar = tk.Frame(lw, bg="#18181D")
                btn_bar.pack(fill="x", padx=10, pady=(0, 10))
                tk.Button(btn_bar, text="刷新", command=_refresh, bg="#2563EB", fg="#FFFFFF", relief="flat", padx=12).pack(side="left")
                tk.Button(btn_bar, text="关闭", command=lw.destroy, bg="#374151", fg="#FFFFFF", relief="flat", padx=12).pack(side="right")
                _refresh()
                log_win = lw

            def _poll() -> None:
                nonlocal active_mode, breathe_mode, reticle_hide_id
                try:
                    while True:
                        cmd, payload = self._cmd_q.get_nowait()
                        if cmd == "show":
                            kind, msg = payload
                            active_mode = kind
                            breathe_mode = (kind == "controlling")
                            label_var.set(f"⚡ {msg}  ·  按 Esc 立即交还控制权")
                            frame.configure(highlightbackground=_PILL_ACCENT.get(kind, "#FF7A1A"))
                            stop_btn.configure(bg=_PILL_ACCENT.get(kind, "#FF7A1A"))
                            _show_rings(kind)
                            pill.deiconify()
                            _place_pill()
                            _raise_no_activate(pill_hwnd)
                        elif cmd == "show_paused":
                            active_mode = "paused"
                            breathe_mode = False
                            label_var.set(str(payload))
                            frame.configure(highlightbackground=_PILL_ACCENT["paused"])
                            stop_btn.configure(bg=_PILL_ACCENT["paused"])
                            _show_rings("paused")
                            pill.deiconify()
                            _place_pill()
                            _raise_no_activate(pill_hwnd)
                        elif cmd == "update":
                            if active_mode == "controlling":
                                label_var.set(f"⚡ {payload}  ·  按 Esc 立即交还控制权")
                                _place_pill()
                                _raise_no_activate(pill_hwnd)
                        elif cmd == "hide":
                            active_mode = ""
                            breathe_mode = False
                            _hide_rings()
                            pill.withdraw()
                        elif cmd == "reticle":
                            rx = int(payload["x"]) - c
                            ry = int(payload["y"]) - c
                            reticle_win.geometry(f"{reticle_size}x{reticle_size}+{rx}+{ry}")
                            reticle_win.deiconify()
                            _raise_no_activate(reticle_hwnd)
                            if reticle_hide_id is not None:
                                try:
                                    root.after_cancel(reticle_hide_id)
                                except Exception:
                                    pass
                            reticle_hide_id = root.after(int(payload["duration_ms"]), reticle_win.withdraw)
                        elif cmd == "show_log":
                            _open_log_popup()
                        elif cmd == "resync":
                            st = str(payload or "")
                            if st == "controlling":
                                _show_rings("controlling")
                                pill.deiconify()
                                _place_pill()
                                _raise_no_activate(pill_hwnd)
                            elif st == "paused":
                                _show_rings("paused")
                                pill.deiconify()
                                _place_pill()
                                _raise_no_activate(pill_hwnd)
                            else:
                                _hide_rings()
                                pill.withdraw()
                except queue.Empty:
                    pass

                if active_mode == "controlling" and breathe_mode:
                    pulse = 0.78 + 0.22 * math.sin(time.monotonic() * 2.8)
                    for w, _, base_alpha in ring_sets["controlling"]:
                        try:
                            w.attributes("-alpha", round(base_alpha * pulse, 3))
                        except Exception:
                            pass

                root.after(40, _poll)

            root.after(40, _poll)
            root.mainloop()
        except Exception:
            pass


OVERLAY = ControlOverlay()
