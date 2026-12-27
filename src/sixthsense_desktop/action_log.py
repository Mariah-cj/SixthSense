"""Thread-safe sanitized ring-buffer action log for SixthSense v2.2 interaction shell."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

from .lease import get_current_caller
from .safety import contains_secret_literal

DEFAULT_MAX_LOG_ENTRIES = 100


@dataclass(frozen=True)
class ActionRecord:
    ts: str
    state: str
    mode: str
    app: str
    action: str
    target: str
    elapsed_ms: float
    ok: bool
    detail: str = ""
    host: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sanitize(text: str, *, is_password: bool = False, max_len: int = 120) -> str:
    raw = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if is_password:
        return "[REDACTED:password]"
    if raw and contains_secret_literal(raw):
        return "[REDACTED:secret]"
    if len(raw) > max_len:
        return raw[: max_len - 1] + "…"
    return raw


class ActionLog:
    """In-memory bounded ring buffer of recent desktop actions (no disk persistence)."""

    def __init__(self, maxlen: int = DEFAULT_MAX_LOG_ENTRIES) -> None:
        self._maxlen = max(1, int(maxlen))
        self._lock = threading.Lock()
        self._items: deque[ActionRecord] = deque(maxlen=self._maxlen)

    @property
    def maxlen(self) -> int:
        return self._maxlen

    def record(
        self,
        *,
        state: str,
        mode: str,
        app: str,
        action: str,
        target: str = "",
        elapsed_ms: float = 0.0,
        ok: bool = True,
        detail: str = "",
        is_password: bool = False,
        host: str = "",
    ) -> ActionRecord:
        safe_target = _sanitize(target, is_password=is_password, max_len=120)
        safe_detail = _sanitize(detail, is_password=is_password, max_len=160)
        resolved_host = _sanitize(host or get_current_caller().host, max_len=40)
        rec = ActionRecord(
            ts=time.strftime("%H:%M:%S"),
            state=str(state or "idle"),
            mode=str(mode or "background"),
            app=_sanitize(app, max_len=48),
            action=_sanitize(action, max_len=36),
            target=safe_target,
            elapsed_ms=round(max(0.0, float(elapsed_ms)), 1),
            ok=bool(ok),
            detail=safe_detail,
            host=resolved_host,
        )
        with self._lock:
            self._items.append(rec)
        return rec

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        n = min(self._maxlen, max(1, int(limit)))
        with self._lock:
            items = list(self._items)[-n:]
        return [item.to_dict() for item in reversed(items)]

    def count(self) -> int:
        with self._lock:
            return len(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


ACTION_LOG = ActionLog(maxlen=DEFAULT_MAX_LOG_ENTRIES)
