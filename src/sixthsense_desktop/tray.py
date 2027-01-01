"""Zero-dependency native Win32 Shell_NotifyIconW system tray for SixthSense v2.2."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Callable

TRAY_MENU_ITEMS: tuple[str, ...] = (
    "交还控制 (Esc)",
    "查看最近操作记录",
    "自检提示效果",
    "重新同步状态提示",
    "退出 SixthSense",
)

STATE_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "idle": (16, 185, 129),        # Emerald green
    "observing": (14, 165, 233),   # Lake blue
    "controlling": (255, 122, 26), # Bright orange
    "paused": (229, 57, 53),       # Crimson red
}

STATE_LABELS_ZH: dict[str, str] = {
    "idle": "待命",
    "observing": "静默观察中",
    "controlling": "正在接管键鼠",
    "paused": "已按 Esc 暂停",
}


def format_tray_tooltip(state: str, detail: str = "") -> str:
    label = STATE_LABELS_ZH.get(state, "待命")
    base = f"SixthSense · {label}"
    if detail:
        text = f"{base} · {detail}"
    else:
        text = base
    return text[:127]


if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    WM_DESTROY = 0x0002
    WM_COMMAND = 0x0111
    WM_USER = 0x0400
    WM_TRAYICON = WM_USER + 20
    WM_LBUTTONUP = 0x0202
    WM_RBUTTONUP = 0x0205
    WM_CONTEXTMENU = 0x007B

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    TPM_RIGHTBUTTON = 0x0002
    TPM_BOTTOMALIGN = 0x0020

    CMD_ABORT = 1001
    CMD_SHOW_LOG = 1002
    CMD_TEST_OVERLAY = 1003
    CMD_RESTART_SHELL = 1004
    CMD_QUIT = 1005

    BI_RGB = 0
    DIB_RGB_COLORS = 0

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
        ]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class ICONINFO(ctypes.Structure):
        _fields_ = [
            ("fIcon", wintypes.BOOL),
            ("xHotspot", wintypes.DWORD),
            ("yHotspot", wintypes.DWORD),
            ("hbmMask", wintypes.HBITMAP),
            ("hbmColor", wintypes.HBITMAP),
        ]

    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(BITMAPINFOHEADER),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    _gdi32.CreateBitmap.restype = wintypes.HBITMAP
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL

    _user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.DefWindowProcW.restype = LRESULT
    _user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    _user32.RegisterClassW.restype = wintypes.ATOM
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.DestroyMenu.argtypes = [wintypes.HMENU]
    _user32.DestroyMenu.restype = wintypes.BOOL
    _user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
    _user32.CreateIconIndirect.restype = wintypes.HICON
    _user32.DestroyIcon.argtypes = [wintypes.HICON]
    _user32.DestroyIcon.restype = wintypes.BOOL
    _user32.CreatePopupMenu.argtypes = []
    _user32.CreatePopupMenu.restype = wintypes.HMENU
    _user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    _user32.AppendMenuW.restype = wintypes.BOOL
    _user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p
    ]
    _user32.TrackPopupMenu.restype = wintypes.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.PostMessageW.restype = wintypes.BOOL
    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _user32.PostQuitMessage.restype = None
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = wintypes.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.TranslateMessage.restype = wintypes.BOOL
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = LRESULT
    _shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    _shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    def _create_state_icon(rgb: tuple[int, int, int], size: int = 32) -> int:
        """Render a crisp anti-aliased colored status ring + core dot HICON using raw BGRA DIB."""
        r, g, b = rgb
        pixels = bytearray(size * size * 4)
        cx = (size - 1) / 2.0
        cy = (size - 1) / 2.0
        outer_r = size * 0.44
        ring_in = size * 0.27
        core_r = size * 0.17

        for y in range(size):
            for x in range(size):
                dx = x - cx
                dy = y - cy
                d = (dx * dx + dy * dy) ** 0.5
                idx = (y * size + x) * 4
                if d <= outer_r:
                    if d <= core_r:
                        # Bright inner dot
                        alpha = 255
                        cr, cg, cb = 255, 255, 255
                    elif d >= ring_in:
                        # Outer saturated ring with subtle edge fade
                        fade = max(0.0, min(1.0, (outer_r - d + 0.8)))
                        alpha = int(255 * fade)
                        cr, cg, cb = r, g, b
                    else:
                        # Dark translucent inner moat for contrast on light & dark taskbars
                        alpha = 235
                        cr, cg, cb = 26, 28, 34
                    pixels[idx] = cb
                    pixels[idx + 1] = cg
                    pixels[idx + 2] = cr
                    pixels[idx + 3] = alpha

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = size
        bmi.biHeight = -size  # top-down
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = BI_RGB

        bits_ptr = ctypes.c_void_p()
        hdc = _gdi32.CreateCompatibleDC(None)
        hbm_color = _gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
        if hbm_color and bits_ptr.value:
            ctypes.memmove(bits_ptr.value, bytes(pixels), len(pixels))
        hbm_mask = _gdi32.CreateBitmap(size, size, 1, 1, None)
        _gdi32.DeleteDC(hdc)

        ii = ICONINFO()
        ii.fIcon = True
        ii.hbmMask = hbm_mask
        ii.hbmColor = hbm_color
        hicon = _user32.CreateIconIndirect(ctypes.byref(ii))
        if hbm_color:
            _gdi32.DeleteObject(hbm_color)
        if hbm_mask:
            _gdi32.DeleteObject(hbm_mask)
        return int(hicon or 0)


class SystemTray:
    """Thread-safe native Win32 system tray icon reflecting SixthSense 4-state lifecycle."""

    def __init__(
        self,
        *,
        on_abort: Callable[[], None] | None = None,
        on_show_log: Callable[[], None] | None = None,
        on_test_overlay: Callable[[], None] | None = None,
        on_restart_shell: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self._on_abort = on_abort or (lambda: None)
        self._on_show_log = on_show_log or (lambda: None)
        self._on_test_overlay = on_test_overlay or (lambda: None)
        self._on_restart_shell = on_restart_shell or (lambda: None)
        self._on_quit = on_quit or (lambda: None)

        self._lock = threading.Lock()
        self._started = False
        self._alive = False
        self._ready_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._wndproc_ref: Any = None
        self._icons: dict[str, int] = {}
        self._state = "idle"
        self._tooltip = format_tray_tooltip("idle")
        self._last_error = ""

    def ensure_started(self, timeout_s: float = 1.5) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._started:
                return self._alive
            self._started = True
            self._ready_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="sixthsense-tray", daemon=True)
            self._thread.start()
        self._ready_event.wait(timeout=timeout_s)
        return self._alive

    def is_alive(self) -> bool:
        return bool(self._alive and self._thread and self._thread.is_alive())

    def state_info(self) -> dict[str, Any]:
        return {
            "tray_alive": self.is_alive(),
            "tray_state": self._state,
            "tray_tooltip": self._tooltip,
            "tray_menu_items": list(TRAY_MENU_ITEMS),
            "tray_error": self._last_error,
        }

    def set_state(self, state: str, detail: str = "") -> None:
        norm = state if state in STATE_COLORS_RGB else "idle"
        tip = format_tray_tooltip(norm, detail)
        self._state = norm
        self._tooltip = tip
        if sys.platform == "win32" and self._alive and self._hwnd:
            self._apply_notify_icon(NIM_MODIFY)

    def stop(self) -> None:
        if sys.platform == "win32" and self._hwnd:
            try:
                nid = NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                nid.hWnd = self._hwnd
                nid.uID = 1
                _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                _user32.PostMessageW(self._hwnd, WM_DESTROY, 0, 0)
            except Exception:
                pass
        self._alive = False

    def _apply_notify_icon(self, action: int) -> bool:
        try:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAYICON
            nid.hIcon = self._icons.get(self._state) or self._icons.get("idle") or 0
            nid.szTip = self._tooltip[:127]
            return bool(_shell32.Shell_NotifyIconW(action, ctypes.byref(nid)))
        except Exception as exc:
            self._last_error = str(exc)
            return False

    def _show_menu(self) -> None:
        try:
            menu = _user32.CreatePopupMenu()
            _user32.AppendMenuW(menu, MF_STRING, CMD_ABORT, TRAY_MENU_ITEMS[0])
            _user32.AppendMenuW(menu, MF_STRING, CMD_SHOW_LOG, TRAY_MENU_ITEMS[1])
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, MF_STRING, CMD_TEST_OVERLAY, TRAY_MENU_ITEMS[2])
            _user32.AppendMenuW(menu, MF_STRING, CMD_RESTART_SHELL, TRAY_MENU_ITEMS[3])
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, TRAY_MENU_ITEMS[4])
            pt = wintypes.POINT()
            _user32.GetCursorPos(ctypes.byref(pt))
            _user32.SetForegroundWindow(self._hwnd)
            _user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN, pt.x, pt.y, 0, self._hwnd, None)
            _user32.PostMessageW(self._hwnd, 0, 0, 0)
            _user32.DestroyMenu(menu)
        except Exception as exc:
            self._last_error = str(exc)

    def _dispatch_cmd(self, cmd_id: int) -> None:
        target: Callable[[], None] | None = None
        if cmd_id == CMD_ABORT:
            target = self._on_abort
        elif cmd_id == CMD_SHOW_LOG:
            target = self._on_show_log
        elif cmd_id == CMD_TEST_OVERLAY:
            target = self._on_test_overlay
        elif cmd_id == CMD_RESTART_SHELL:
            target = self._on_restart_shell
        elif cmd_id == CMD_QUIT:
            target = self._on_quit
        if target is not None:
            threading.Thread(target=target, name=f"sixthsense-tray-cmd-{cmd_id}", daemon=True).start()

    def _run_loop(self) -> None:
        try:
            hinst = _kernel32.GetModuleHandleW(None)
            cls_name = f"SixthSenseTray_{int(time.time() * 1000)}"

            def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_TRAYICON:
                    if lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                        self._show_menu()
                        return 0
                    if lparam == WM_LBUTTONUP:
                        self._dispatch_cmd(CMD_SHOW_LOG)
                        return 0
                elif msg == WM_COMMAND:
                    self._dispatch_cmd(wparam & 0xFFFF)
                    return 0
                elif msg == WM_DESTROY:
                    _user32.PostQuitMessage(0)
                    return 0
                return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

            self._wndproc_ref = WNDPROC(_wndproc)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            _user32.RegisterClassW(ctypes.byref(wc))

            hwnd = _user32.CreateWindowExW(0, cls_name, "SixthSense Tray", 0, 0, 0, 0, 0, 0, 0, hinst, None)
            if not hwnd:
                self._last_error = f"CreateWindowExW failed: {ctypes.get_last_error()}"
                self._ready_event.set()
                return
            self._hwnd = int(hwnd)

            for st, rgb in STATE_COLORS_RGB.items():
                self._icons[st] = _create_state_icon(rgb, size=32)

            added = self._apply_notify_icon(NIM_ADD)
            self._alive = bool(added)
            if not added:
                self._last_error = f"Shell_NotifyIconW(NIM_ADD) failed: {ctypes.get_last_error()}"
            self._ready_event.set()

            msg = wintypes.MSG()
            while _user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self._last_error = str(exc)
            self._alive = False
            self._ready_event.set()
        finally:
            self._alive = False
            for hicon in list(self._icons.values()):
                if hicon:
                    try:
                        _user32.DestroyIcon(hicon)
                    except Exception:
                        pass
            self._icons.clear()
            if self._hwnd:
                try:
                    _user32.DestroyWindow(self._hwnd)
                except Exception:
                    pass
                self._hwnd = 0
