"""DPI-aware Win32 SendInput, safe clipboard, monitors & PrintWindow/mss capture."""

from __future__ import annotations

import base64
import ctypes
import io
import struct
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mss
import psutil
import win32clipboard
import win32con
import win32gui
import win32process
import win32ui
from PIL import Image, ImageDraw, ImageFont

_user32 = ctypes.WinDLL("user32", use_last_error=True)

try:
    _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            _user32.SetProcessDPIAware()
        except Exception:
            pass

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

XBUTTON1 = 0x0001
XBUTTON2 = 0x0002

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


_user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_user32.SendInput.restype = wintypes.UINT


def _send_inputs(items: list[INPUT]) -> int:
    if not items:
        return 0
    arr = (INPUT * len(items))(*items)
    return int(_user32.SendInput(len(items), arr, ctypes.sizeof(INPUT)))


VK_MAP: dict[str, int] = {
    "backspace": 0x08, "bs": 0x08,
    "tab": 0x09,
    "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "pause": 0x13, "capslock": 0x14,
    "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, " ": 0x20,
    "pageup": 0x21, "pgup": 0x21, "prior": 0x21,
    "pagedown": 0x22, "pgdn": 0x22, "next": 0x22,
    "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C,
    "insert": 0x2D, "ins": 0x2D,
    "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "super": 0x5B, "meta": 0x5B, "rwin": 0x5C,
    "apps": 0x5D,
    "numpad0": 0x60, "numpad1": 0x61, "numpad2": 0x62, "numpad3": 0x63, "numpad4": 0x64,
    "numpad5": 0x65, "numpad6": 0x66, "numpad7": 0x67, "numpad8": 0x68, "numpad9": 0x69,
    "multiply": 0x6A, "add": 0x6B, "subtract": 0x6D, "decimal": 0x6E, "divide": 0x6F,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
    "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "numlock": 0x90, "scrolllock": 0x91,
    "browser_back": 0xA6, "browser_forward": 0xA7, "browser_refresh": 0xA8,
    "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF,
    "-": 0xBD, "minus": 0xBD,
    "=": 0xBB, "equal": 0xBB, "plus": 0xBB,
    "[": 0xDB, "]": 0xDD, "\\": 0xDC, ";": 0xBA, "'": 0xDE,
    ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0,
}

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5,
}

MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5)

_HELD_LOCK = threading.Lock()
_HELD_VKS: set[int] = set()
_HELD_KEY_NAMES: set[str] = set()
_HELD_MOUSE_BUTTONS: set[str] = set()


def get_held_key_names() -> set[str]:
    with _HELD_LOCK:
        return set(_HELD_KEY_NAMES)


def _mouse_button_flags(button: str) -> tuple[int, int, int]:
    b = (button or "left").strip().lower()
    mapping = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
        "x1": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
        "back": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
        "x2": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
        "forward": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
    }
    if b not in mapping:
        raise ValueError(f"Unsupported mouse button: {button!r}")
    return mapping[b]


def resolve_vk(key: str) -> int:
    k = key.strip().lower()
    if k in VK_MAP:
        return VK_MAP[k]
    if len(k) == 1 and ("a" <= k <= "z" or "0" <= k <= "9"):
        return ord(k.upper())
    raise ValueError(f"Unsupported key name: {key!r}")


def release_all_modifiers() -> None:
    items: list[INPUT] = []
    with _HELD_LOCK:
        vks_to_release = set(_HELD_VKS)
        mouse_to_release = list(_HELD_MOUSE_BUTTONS)
        _HELD_VKS.clear()
        _HELD_KEY_NAMES.clear()
        _HELD_MOUSE_BUTTONS.clear()

    for vk in MODIFIER_VKS:
        if _user32.GetAsyncKeyState(vk) & 0x8000:
            vks_to_release.add(vk)

    for vk in vks_to_release:
        flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
        items.append(INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=flags))))

    for btn in mouse_to_release:
        _, up_flag, mdata = _mouse_button_flags(btn)
        items.append(INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=mdata, dwFlags=up_flag))))

    if items:
        _send_inputs(items)


def release_all_held_inputs() -> None:
    release_all_modifiers()


def _virtual_screen_rect() -> tuple[int, int, int, int]:
    vx = _user32.GetSystemMetrics(76)
    vy = _user32.GetSystemMetrics(77)
    vw = _user32.GetSystemMetrics(78)
    vh = _user32.GetSystemMetrics(79)
    return int(vx), int(vy), max(1, int(vw)), max(1, int(vh))


def _to_abs_mouse(x: int, y: int) -> tuple[int, int]:
    vx, vy, vw, vh = _virtual_screen_rect()
    nx = int(round((x - vx) * 65535 / max(1, vw - 1)))
    ny = int(round((y - vy) * 65535 / max(1, vh - 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def mouse_move(x: int, y: int, smooth: bool = False) -> None:
    if smooth:
        sx, sy = get_cursor_pos()
        steps = 8
        for i in range(1, steps + 1):
            ix = int(sx + (x - sx) * i / steps)
            iy = int(sy + (y - sy) * i / steps)
            nx, ny = _to_abs_mouse(ix, iy)
            _send_inputs([
                INPUT(
                    type=INPUT_MOUSE,
                    union=_INPUT_UNION(
                        mi=MOUSEINPUT(dx=nx, dy=ny, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)
                    ),
                )
            ])
            time.sleep(0.008)
    else:
        nx, ny = _to_abs_mouse(x, y)
        _send_inputs([
            INPUT(
                type=INPUT_MOUSE,
                union=_INPUT_UNION(
                    mi=MOUSEINPUT(dx=nx, dy=ny, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)
                ),
            )
        ])


def mouse_click(x: int, y: int, button: str = "left", clicks: int = 1) -> None:
    mouse_move(x, y)
    time.sleep(0.025)
    down_flag, up_flag, mdata = _mouse_button_flags(button)
    for i in range(max(1, clicks)):
        _send_inputs([
            INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=mdata, dwFlags=down_flag))),
            INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=mdata, dwFlags=up_flag))),
        ])
        if i < clicks - 1:
            time.sleep(0.06)


def mouse_down(x: int | None = None, y: int | None = None, button: str = "left") -> None:
    if x is not None and y is not None:
        mouse_move(x, y)
        time.sleep(0.025)
    b = (button or "left").strip().lower()
    down_flag, _, mdata = _mouse_button_flags(b)
    _send_inputs([INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=mdata, dwFlags=down_flag)))])
    with _HELD_LOCK:
        _HELD_MOUSE_BUTTONS.add(b)


def mouse_up(x: int | None = None, y: int | None = None, button: str = "left") -> None:
    if x is not None and y is not None:
        mouse_move(x, y)
        time.sleep(0.02)
    b = (button or "left").strip().lower()
    _, up_flag, mdata = _mouse_button_flags(b)
    _send_inputs([INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=mdata, dwFlags=up_flag)))])
    with _HELD_LOCK:
        _HELD_MOUSE_BUTTONS.discard(b)


def mouse_drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.25, button: str = "left") -> None:
    down_flag, up_flag, mdata = _mouse_button_flags(button)
    mouse_move(x1, y1)
    time.sleep(0.03)
    _send_inputs([INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=mdata, dwFlags=down_flag)))])
    b = (button or "left").strip().lower()
    with _HELD_LOCK:
        _HELD_MOUSE_BUTTONS.add(b)
    try:
        steps = max(6, int(duration / 0.015))
        for i in range(1, steps + 1):
            ix = int(x1 + (x2 - x1) * i / steps)
            iy = int(y1 + (y2 - y1) * i / steps)
            mouse_move(ix, iy)
            time.sleep(duration / steps)
    finally:
        _send_inputs([INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=mdata, dwFlags=up_flag)))])
        with _HELD_LOCK:
            _HELD_MOUSE_BUTTONS.discard(b)


def mouse_scroll(x: int | None, y: int | None, direction: str = "down", amount: int = 4) -> None:
    if x is not None and y is not None:
        mouse_move(x, y)
        time.sleep(0.02)
    delta = 120 * max(1, abs(int(amount)))
    d = direction.lower()
    if d == "down":
        flag, val = MOUSEEVENTF_WHEEL, (-delta) & 0xFFFFFFFF
    elif d == "up":
        flag, val = MOUSEEVENTF_WHEEL, delta & 0xFFFFFFFF
    elif d == "right":
        flag, val = MOUSEEVENTF_HWHEEL, delta & 0xFFFFFFFF
    elif d == "left":
        flag, val = MOUSEEVENTF_HWHEEL, (-delta) & 0xFFFFFFFF
    else:
        flag, val = MOUSEEVENTF_WHEEL, (-delta) & 0xFFFFFFFF
    _send_inputs([INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=val, dwFlags=flag)))])


def key_down(combo: str) -> None:
    parts = [p.strip() for p in combo.replace("+", " ").split() if p.strip()]
    if not parts:
        return
    vks = [resolve_vk(p) for p in parts]
    downs = [
        INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)))
        for vk in vks
    ]
    _send_inputs(downs)
    with _HELD_LOCK:
        _HELD_VKS.update(vks)
        for p in parts:
            _HELD_KEY_NAMES.add(p.lower())


def key_up(combo: str) -> None:
    parts = [p.strip() for p in combo.replace("+", " ").split() if p.strip()]
    if not parts:
        return
    vks = [resolve_vk(p) for p in parts]
    ups = [
        INPUT(
            type=INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0))),
        )
        for vk in reversed(vks)
    ]
    _send_inputs(ups)
    with _HELD_LOCK:
        _HELD_VKS.difference_update(vks)
        for p in parts:
            _HELD_KEY_NAMES.discard(p.lower())


def key_press(combo: str) -> None:
    parts = [p.strip() for p in combo.replace("+", " ").split() if p.strip()]
    if not parts:
        return
    vks = [resolve_vk(p) for p in parts]
    downs = [
        INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)))
        for vk in vks
    ]
    ups = [
        INPUT(
            type=INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0))),
        )
        for vk in reversed(vks)
    ]
    _send_inputs(downs)
    time.sleep(0.03)
    _send_inputs(ups)


def type_unicode(text: str, interval: float = 0.004) -> None:
    for ch in text:
        if ch == "\n":
            key_press("enter")
            time.sleep(interval)
            continue
        if ch == "\t":
            key_press("tab")
            time.sleep(interval)
            continue
        encoded = ch.encode("utf-16-le")
        for i in range(0, len(encoded), 2):
            code_unit = int.from_bytes(encoded[i : i + 2], "little")
            _send_inputs([
                INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wScan=code_unit, dwFlags=KEYEVENTF_UNICODE))),
                INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wScan=code_unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))),
            ])
        if interval > 0:
            time.sleep(interval)


_CF_EXCLUDE_HISTORY = _user32.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
_CF_CAN_INCLUDE_HISTORY = _user32.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
_CF_CAN_UPLOAD_CLOUD = _user32.RegisterClipboardFormatW("CanUploadToCloudClipboard")


def _apply_clipboard_history_flags(exclude_history: bool) -> None:
    if not exclude_history:
        return
    zero = (0).to_bytes(4, "little")
    if _CF_EXCLUDE_HISTORY:
        win32clipboard.SetClipboardData(_CF_EXCLUDE_HISTORY, zero)
    if _CF_CAN_INCLUDE_HISTORY:
        win32clipboard.SetClipboardData(_CF_CAN_INCLUDE_HISTORY, zero)
    if _CF_CAN_UPLOAD_CLOUD:
        win32clipboard.SetClipboardData(_CF_CAN_UPLOAD_CLOUD, zero)


def read_clipboard_text() -> str:
    win32clipboard.OpenClipboard()
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            return str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT))
        return ""
    finally:
        win32clipboard.CloseClipboard()


def read_clipboard_summary() -> dict[str, Any]:
    win32clipboard.OpenClipboard()
    try:
        out: dict[str, Any] = {"ok": True, "text": "", "has_image": False, "image_size": None, "files": []}
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            out["text"] = str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT))
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_DIB):
            dib = win32clipboard.GetClipboardData(win32con.CF_DIB)
            out["has_image"] = True
            if isinstance(dib, (bytes, bytearray)) and len(dib) >= 12:
                w, h = struct.unpack_from("<ii", dib, 4)
                out["image_size"] = [int(w), abs(int(h))]
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
            files = win32clipboard.GetClipboardData(win32con.CF_HDROP)
            out["files"] = [str(f) for f in (files or ())]
        if out["files"]:
            out["content_type"] = "files"
        elif out["has_image"]:
            out["content_type"] = "image"
        elif out["text"]:
            out["content_type"] = "text"
        else:
            out["content_type"] = "empty"
        return out
    finally:
        win32clipboard.CloseClipboard()


def write_clipboard_text(text: str, exclude_history: bool = False) -> None:
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        _apply_clipboard_history_flags(exclude_history)
    finally:
        win32clipboard.CloseClipboard()


def write_clipboard_image(image_path: str, exclude_history: bool = True) -> dict[str, Any]:
    p = Path(image_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"图片文件不存在: {p}")
    with Image.open(p) as raw_im:
        if raw_im.mode in ("RGBA", "LA", "PA"):
            bg = Image.new("RGB", raw_im.size, (255, 255, 255))
            alpha = raw_im.convert("RGBA")
            bg.paste(alpha, mask=alpha.split()[3])
            rgb = bg
        else:
            rgb = raw_im.convert("RGB")
        w, h = rgb.size
        buf = io.BytesIO()
        rgb.save(buf, format="BMP")
    dib_bytes = buf.getvalue()[14:]

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_DIB, dib_bytes)
        _apply_clipboard_history_flags(exclude_history)
    finally:
        win32clipboard.CloseClipboard()
    return {"ok": True, "format": "CF_DIB", "path": str(p), "size": [w, h]}


def write_clipboard_files(paths: list[str], exclude_history: bool = True) -> dict[str, Any]:
    resolved: list[str] = []
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"目标文件或目录不存在: {p}")
        resolved.append(str(p))
    if not resolved:
        raise ValueError("paths 不能为空")

    blob = ("\0".join(resolved) + "\0\0").encode("utf-16-le")
    dropfiles = struct.pack("<IiiII", 20, 0, 0, 0, 1) + blob

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_HDROP, dropfiles)
        _apply_clipboard_history_flags(exclude_history)
    finally:
        win32clipboard.CloseClipboard()
    return {"ok": True, "format": "CF_HDROP", "files": resolved, "count": len(resolved)}


def paste_text_safely(text: str) -> None:
    old_text: str | None = None
    try:
        old_text = read_clipboard_text()
    except Exception:
        old_text = None

    write_clipboard_text(text, exclude_history=True)
    time.sleep(0.03)
    key_press("ctrl+v")
    time.sleep(0.08)

    if old_text is not None:
        try:
            if read_clipboard_text() == text:
                write_clipboard_text(old_text, exclude_history=True)
        except Exception:
            pass


def smart_type(text: str, mode: str = "auto", clear_first: bool = False) -> None:
    if clear_first:
        key_press("ctrl+a")
        time.sleep(0.03)
        key_press("backspace")
        time.sleep(0.03)
    if mode == "paste" or (mode == "auto" and (len(text) > 35 or "\n" in text)):
        paste_text_safely(text)
    else:
        type_unicode(text)


@dataclass
class CaptureMeta:
    display_index: int
    origin_x: int
    origin_y: int
    phys_width: int
    phys_height: int
    img_width: int
    img_height: int

    def image_to_screen(self, x: float, y: float) -> tuple[int, int]:
        sx = self.origin_x + int(round(x * self.phys_width / max(1, self.img_width)))
        sy = self.origin_y + int(round(y * self.phys_height / max(1, self.img_height)))
        return sx, sy

    def norm1000_to_screen(self, nx: float, ny: float) -> tuple[int, int]:
        """Map Qwen3-VL 0..1000 normalized coordinates to physical desktop coordinates."""
        cx = max(0.0, min(1000.0, float(nx)))
        cy = max(0.0, min(1000.0, float(ny)))
        sx = self.origin_x + int(round(cx * self.phys_width / 1000.0))
        sy = self.origin_y + int(round(cy * self.phys_height / 1000.0))
        return sx, sy

    def norm1000_to_image(self, nx: float, ny: float) -> tuple[int, int]:
        cx = max(0.0, min(1000.0, float(nx)))
        cy = max(0.0, min(1000.0, float(ny)))
        ix = int(round(cx * self.img_width / 1000.0))
        iy = int(round(cy * self.img_height / 1000.0))
        return ix, iy

    def to_dict(self) -> dict[str, int]:
        return {
            "display_index": self.display_index,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "phys_width": self.phys_width,
            "phys_height": self.phys_height,
            "img_width": self.img_width,
            "img_height": self.img_height,
        }


def list_displays() -> list[dict[str, int]]:
    with mss.mss() as sct:
        return [
            {
                "index": idx,
                "left": int(m["left"]),
                "top": int(m["top"]),
                "width": int(m["width"]),
                "height": int(m["height"]),
            }
            for idx, m in enumerate(sct.monitors[1:], start=1)
        ]


def _annotate_and_encode(
    img: Image.Image,
    display_index: int,
    origin_x: int,
    origin_y: int,
    max_width: int = 1280,
    annotations: list[dict[str, Any]] | None = None,
    jpeg_quality: int = 78,
) -> tuple[bytes, CaptureMeta, Image.Image]:
    phys_w, phys_h = img.size
    if max_width > 0 and phys_w > max_width:
        scale = max_width / phys_w
        img = img.resize((max_width, max(1, int(round(phys_h * scale)))), Image.Resampling.LANCZOS)

    img_w, img_h = img.size
    meta = CaptureMeta(
        display_index=display_index,
        origin_x=origin_x,
        origin_y=origin_y,
        phys_width=phys_w,
        phys_height=phys_h,
        img_width=img_w,
        img_height=img_h,
    )

    if annotations:
        draw = ImageDraw.Draw(img)
        sx = img_w / max(1, phys_w)
        sy = img_h / max(1, phys_h)
        try:
            font = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 12)
        except Exception:
            font = ImageFont.load_default()

        for item in annotations:
            rect = item.get("rect")
            ref = item.get("ref", "")
            if not rect or not ref:
                continue
            x1 = max(0, min(img_w - 1, int(round((rect[0] - origin_x) * sx))))
            y1 = max(0, min(img_h - 1, int(round((rect[1] - origin_y) * sy))))
            x2 = max(0, min(img_w - 1, int(round((rect[2] - origin_x) * sx))))
            y2 = max(0, min(img_h - 1, int(round((rect[3] - origin_y) * sy))))
            if x2 <= 0 or y2 <= 0 or x1 >= img_w or y1 >= img_h:
                continue
            draw.rectangle([x1, y1, x2, y2], outline=(255, 115, 24), width=2)
            label = ref.lstrip("@")
            tw = len(label) * 7 + 6
            th = 15
            ly = max(0, y1 - th)
            draw.rectangle([x1, ly, min(img_w - 1, x1 + tw), ly + th], fill=(255, 115, 24))
            draw.text((x1 + 3, ly + 1), label, fill=(255, 255, 255), font=font)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=jpeg_quality, optimize=False)
    return buf.getvalue(), meta, img


def capture_screen(
    display_index: int = 1,
    region: tuple[int, int, int, int] | None = None,
    max_width: int = 1280,
    annotations: list[dict[str, Any]] | None = None,
    jpeg_quality: int = 78,
) -> tuple[bytes, CaptureMeta, Image.Image]:
    with mss.mss() as sct:
        monitors = sct.monitors
        if region is not None:
            left, top, width, height = region
            grab_box = {"left": int(left), "top": int(top), "width": max(1, int(width)), "height": max(1, int(height))}
        else:
            idx = max(1, min(display_index, len(monitors) - 1))
            grab_box = monitors[idx]
        shot = sct.grab(grab_box)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    return _annotate_and_encode(
        img=img,
        display_index=display_index,
        origin_x=int(grab_box["left"]),
        origin_y=int(grab_box["top"]),
        max_width=max_width,
        annotations=annotations,
        jpeg_quality=jpeg_quality,
    )


def capture_window_background(
    hwnd: int,
    max_width: int = 1280,
    annotations: list[dict[str, Any]] | None = None,
    jpeg_quality: int = 78,
) -> tuple[bytes, CaptureMeta, Image.Image, str]:
    if not win32gui.IsWindow(hwnd):
        raise RuntimeError(f"窗口句柄无效: hwnd={hwnd}")
    if win32gui.IsIconic(hwnd):
        raise RuntimeError("目标窗口处于最小化状态，无法后台截图（请先还原窗口）。")

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width = max(1, int(right - left))
    height = max(1, int(bottom - top))

    hwnd_dc = None
    mfc_dc = None
    save_dc = None
    save_bitmap = None
    img: Image.Image | None = None
    method = "printwindow"

    try:
        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        save_bitmap = win32ui.CreateBitmap()
        save_bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(save_bitmap)

        ok = _user32.PrintWindow(wintypes.HWND(hwnd), wintypes.HDC(save_dc.GetSafeHdc()), wintypes.UINT(2))
        if not ok:
            ok = _user32.PrintWindow(wintypes.HWND(hwnd), wintypes.HDC(save_dc.GetSafeHdc()), wintypes.UINT(0))
        if ok:
            bmpinfo = save_bitmap.GetInfo()
            bmpstr = save_bitmap.GetBitmapBits(True)
            img = Image.frombuffer("RGB", (bmpinfo["bmWidth"], bmpinfo["bmHeight"]), bmpstr, "raw", "BGRX", 0, 1).copy()
    finally:
        for obj, act in ((save_bitmap, "handle"), (save_dc, "dc"), (mfc_dc, "dc")):
            if obj is not None:
                try:
                    if act == "handle":
                        win32gui.DeleteObject(obj.GetHandle())
                    else:
                        obj.DeleteDC()
                except Exception:
                    pass
        if hwnd_dc is not None:
            try:
                win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass

    is_blank = img is None or (img.convert("L").getextrema()[1] <= 2)
    if is_blank:
        if win32gui.GetForegroundWindow() == hwnd:
            jpg, meta, fallback_img = capture_screen(
                region=(left, top, width, height),
                max_width=max_width,
                annotations=annotations,
                jpeg_quality=jpeg_quality,
            )
            return jpg, meta, fallback_img, "mss_region_fallback"
        method = "printwindow_blank"
        if img is None:
            img = Image.new("RGB", (width, height), (0, 0, 0))

    jpg, meta, out_img = _annotate_and_encode(
        img=img,
        display_index=0,
        origin_x=int(left),
        origin_y=int(top),
        max_width=max_width,
        annotations=annotations,
        jpeg_quality=jpeg_quality,
    )
    return jpg, meta, out_img, method


def images_similar(img1: Image.Image, img2: Image.Image, threshold: float = 1.8) -> bool:
    a = img1.convert("L").resize((160, 90))
    b = img2.convert("L").resize((160, 90))
    pa = a.tobytes()
    pb = b.tobytes()
    diff = sum(abs(x - y) for x, y in zip(pa, pb)) / max(1, len(pa))
    return diff <= threshold


def image_delta_pct(img1: Image.Image, img2: Image.Image) -> float:
    a = img1.convert("L").resize((160, 90))
    b = img2.convert("L").resize((160, 90))
    pa = a.tobytes()
    pb = b.tobytes()
    diff = sum(abs(x - y) for x, y in zip(pa, pb)) / max(1, len(pa))
    return round(diff / 255.0 * 100.0, 3)


def encode_jpeg_b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def get_window_process_info(hwnd: int) -> tuple[int, str]:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid:
            return 0, ""
        proc = psutil.Process(pid)
        return int(pid), proc.name()
    except Exception:
        return 0, ""


def list_top_windows(include_minimized: bool = True) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    def _cb(hwnd: int, _: Any) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return
        ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        if ex_style & win32con.WS_EX_TOOLWINDOW:
            return
        is_min = bool(win32gui.IsIconic(hwnd))
        if is_min and not include_minimized:
            return
        try:
            l, t, r, b = win32gui.GetWindowRect(hwnd)
        except Exception:
            return
        if not is_min and (r - l < 40 or b - t < 40):
            return
        pid, proc_name = get_window_process_info(hwnd)
        results.append({
            "hwnd": int(hwnd),
            "title": title,
            "process": proc_name,
            "pid": pid,
            "minimized": is_min,
            "maximized": bool(win32gui.GetWindowPlacement(hwnd)[1] == win32con.SW_SHOWMAXIMIZED),
            "rect": [int(l), int(t), int(r), int(b)],
        })

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception as exc:
        raise RuntimeError(f"EnumWindows 失败 ({exc})：需在交互式 Windows 桌面会话中运行 sixthsense-mcp。") from exc
    fg = win32gui.GetForegroundWindow()
    for w in results:
        w["foreground"] = (w["hwnd"] == fg)
    return results


def focus_window_hwnd(hwnd: int) -> bool:
    if not win32gui.IsWindow(hwnd):
        return False
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.08)
    try:
        key_press("alt")
    except Exception:
        pass
    try:
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        try:
            fg = win32gui.GetForegroundWindow()
            cur_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
            tgt_tid = win32process.GetWindowThreadProcessId(hwnd)[0]
            if cur_tid and tgt_tid and cur_tid != tgt_tid:
                _user32.AttachThreadInput(cur_tid, tgt_tid, True)
                win32gui.SetForegroundWindow(hwnd)
                _user32.AttachThreadInput(cur_tid, tgt_tid, False)
        except Exception:
            return False
    time.sleep(0.08)
    return True


def ensure_foreground(hwnd: int) -> bool:
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    if win32gui.GetForegroundWindow() == hwnd and not win32gui.IsIconic(hwnd):
        return True
    return focus_window_hwnd(hwnd)


@dataclass
class ForegroundSnapshot:
    prev_hwnd: int
    prev_cursor: tuple[int, int]

    @classmethod
    def capture(cls) -> "ForegroundSnapshot":
        try:
            fg = int(win32gui.GetForegroundWindow() or 0)
        except Exception:
            fg = 0
        try:
            pos = get_cursor_pos()
        except Exception:
            pos = (0, 0)
        return cls(prev_hwnd=fg, prev_cursor=pos)

    def restore(self, avoid_hwnd: int = 0) -> bool:
        restored = False
        if self.prev_hwnd and self.prev_hwnd != avoid_hwnd and win32gui.IsWindow(self.prev_hwnd):
            try:
                restored = focus_window_hwnd(self.prev_hwnd)
            except Exception:
                restored = False
        try:
            mouse_move(self.prev_cursor[0], self.prev_cursor[1], smooth=False)
        except Exception:
            pass
        return restored
