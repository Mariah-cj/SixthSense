"""Cross-host caller identity and exclusive foreground control lease manager (SixthSense v2.3)."""

from __future__ import annotations

import contextvars
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_LEASE_TTL_S = 90.0
DEFAULT_HOST_TTL_S = 180.0
DEFAULT_DEAD_PID_GRACE_S = 5.0


@dataclass(frozen=True)
class CallerIdentity:
    client_id: str = "local"
    host: str = "local"
    pid: int = 0


_CURRENT_CALLER: contextvars.ContextVar[CallerIdentity] = contextvars.ContextVar(
    "sixthsense_current_caller",
    default=CallerIdentity(),
)


def get_current_caller() -> CallerIdentity:
    return _CURRENT_CALLER.get()


def set_current_caller(caller: CallerIdentity) -> contextvars.Token[CallerIdentity]:
    return _CURRENT_CALLER.set(caller)


def reset_current_caller(token: contextvars.Token[CallerIdentity]) -> None:
    _CURRENT_CALLER.reset(token)


class ControlLeaseManager:
    """Tracks connected Agent hosts and arbitrates exclusive foreground desktop takeover."""

    def __init__(
        self,
        *,
        default_ttl_s: float = DEFAULT_LEASE_TTL_S,
        host_ttl_s: float = DEFAULT_HOST_TTL_S,
        pid_alive_fn: Callable[[int], bool] | None = None,
        dead_pid_grace_s: float = DEFAULT_DEAD_PID_GRACE_S,
    ) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._default_ttl_s = max(5.0, float(default_ttl_s))
        self._host_ttl_s = max(15.0, float(host_ttl_s))
        self._pid_alive_fn = pid_alive_fn
        self._dead_pid_grace_s = max(0.0, float(dead_pid_grace_s))
        self._owner: dict[str, Any] | None = None
        self._hosts: dict[str, dict[str, Any]] = {}

    def set_pid_alive_checker(
        self,
        fn: Callable[[int], bool] | None,
        *,
        grace_s: float = DEFAULT_DEAD_PID_GRACE_S,
    ) -> None:
        with self._lock:
            self._pid_alive_fn = fn
            self._dead_pid_grace_s = max(0.0, float(grace_s))

    def _prune_locked(self, now: float) -> None:
        if self._owner is not None and now >= float(self._owner["expires_at"]):
            self._owner = None
            self._cond.notify_all()
        expired: list[str] = []
        self_pid = os.getpid()
        for cid, meta in self._hosts.items():
            age = now - float(meta["last_seen"])
            if age > self._host_ttl_s:
                expired.append(cid)
                continue
            pid = int(meta.get("pid") or 0)
            if (
                self._pid_alive_fn is not None
                and pid > 0
                and pid != self_pid
                and age >= self._dead_pid_grace_s
            ):
                try:
                    alive = bool(self._pid_alive_fn(pid))
                except Exception:
                    alive = True
                if not alive:
                    expired.append(cid)
        for cid in expired:
            self._hosts.pop(cid, None)
            if self._owner is not None and self._owner["client_id"] == cid:
                self._owner = None
                self._cond.notify_all()

    def is_idle(self) -> bool:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            return len(self._hosts) == 0 and self._owner is None

    def heartbeat(self, caller: CallerIdentity) -> None:
        if not caller.client_id:
            return
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            self._hosts[caller.client_id] = {
                "client_id": caller.client_id,
                "host": caller.host or "unknown",
                "pid": int(caller.pid or 0),
                "last_seen": now,
                "last_seen_wall": time.strftime("%H:%M:%S"),
            }

    def disconnect(self, client_id: str) -> bool:
        if not client_id:
            return False
        released = False
        with self._lock:
            self._hosts.pop(client_id, None)
            if self._owner is not None and self._owner["client_id"] == client_id:
                self._owner = None
                released = True
                self._cond.notify_all()
        return released

    def acquire(
        self,
        caller: CallerIdentity | None = None,
        *,
        reason: str = "",
        wait_timeout_s: float = 3.0,
        ttl_s: float | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        who = caller or get_current_caller()
        lease_ttl = max(5.0, float(ttl_s if ttl_s is not None else self._default_ttl_s))
        wait_s = max(0.0, float(wait_timeout_s))
        deadline = time.monotonic() + wait_s

        with self._cond:
            self.heartbeat(who)
            while True:
                now = time.monotonic()
                self._prune_locked(now)
                if self._owner is None or self._owner["client_id"] == who.client_id:
                    acquired_wall = (
                        self._owner["acquired_at"]
                        if (self._owner is not None and self._owner["client_id"] == who.client_id)
                        else time.strftime("%H:%M:%S")
                    )
                    self._owner = {
                        "client_id": who.client_id,
                        "host": who.host or "local",
                        "pid": int(who.pid or 0),
                        "reason": (reason or "")[:120],
                        "acquired_at": acquired_wall,
                        "expires_at": now + lease_ttl,
                    }
                    return True, self._public_owner(self._owner)

                remaining = deadline - now
                if remaining <= 0:
                    pub = self._public_owner(self._owner)
                    return False, {
                        "ok": False,
                        "busy": True,
                        "code": "CONTROL_LEASE_HELD",
                        "owner": pub,
                        "message": (
                            f"SixthSense 正由 {pub['host']} 接管中"
                            + (f"（{pub['reason']}）" if pub.get("reason") else "")
                            + "，请等待释放控制权后再试。"
                        ),
                    }
                self._cond.wait(timeout=min(0.25, remaining))

    def refresh(self, client_id: str = "", *, reason: str = "", ttl_s: float | None = None) -> None:
        cid = client_id or get_current_caller().client_id
        lease_ttl = max(5.0, float(ttl_s if ttl_s is not None else self._default_ttl_s))
        with self._lock:
            if self._owner is not None and self._owner["client_id"] == cid:
                self._owner["expires_at"] = time.monotonic() + lease_ttl
                if reason:
                    self._owner["reason"] = reason[:120]

    def release(self, client_id: str = "", *, force: bool = False) -> bool:
        cid = client_id or get_current_caller().client_id
        with self._cond:
            if self._owner is None:
                return False
            if force or self._owner["client_id"] == cid:
                self._owner = None
                self._cond.notify_all()
                return True
            return False

    def snapshot(self, caller_client_id: str = "") -> dict[str, Any]:
        cid = caller_client_id or get_current_caller().client_id
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            pub_owner = self._public_owner(self._owner) if self._owner is not None else None
            can_takeover = (self._owner is None) or (self._owner["client_id"] == cid)
            hosts = [
                {
                    "host": meta["host"],
                    "client_id": meta["client_id"],
                    "pid": meta["pid"],
                    "last_seen": meta["last_seen_wall"],
                }
                for meta in self._hosts.values()
            ]
            unique_names = sorted({h["host"] for h in hosts})
            return {
                "daemon_pid": os.getpid(),
                "active_owner": pub_owner,
                "can_takeover": can_takeover,
                "connected_hosts": unique_names,
                "connected_host_count": len(hosts),
                "connected_clients": hosts,
            }

    def reset(self) -> None:
        with self._cond:
            self._owner = None
            self._hosts.clear()
            self._cond.notify_all()

    @staticmethod
    def _public_owner(raw: dict[str, Any]) -> dict[str, Any]:
        ttl_left = max(0.0, round(float(raw["expires_at"]) - time.monotonic(), 1))
        return {
            "client_id": raw["client_id"],
            "host": raw["host"],
            "pid": raw["pid"],
            "reason": raw["reason"],
            "acquired_at": raw["acquired_at"],
            "ttl_remaining_s": ttl_left,
        }


LEASE_MANAGER = ControlLeaseManager()
