"""Per-application authorization policy persisted under ~/.sixthsense/policy.json."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .safety import PROTECTED_PROCESSES

DEFAULT_DENYLIST: frozenset[str] = PROTECTED_PROCESSES

APP_ALIASES: dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "谷歌浏览器": "chrome",
    "edge": "msedge",
    "msedge": "msedge",
    "microsoft edge": "msedge",
    "notepad": "notepad",
    "记事本": "notepad",
    "calc": "calculatorapp",
    "calculator": "calculatorapp",
    "计算器": "calculatorapp",
    "explorer": "explorer",
    "文件资源管理器": "explorer",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "wps": "wps",
    "weixin": "weixin",
    "wechat": "wechat",
    "微信": "wechat",
    "qq": "qq",
    "jianying": "jianyingpro",
    "剪映": "jianyingpro",
    "resolve": "resolve",
    "davinci": "resolve",
    "davinci resolve": "resolve",
    "达芬奇": "resolve",
    "obs": "obs64",
    "vlc": "vlc",
    "potplayer": "potplayermini64",
    "feishu": "feishu",
    "飞书": "feishu",
    "vscode": "code",
    "code": "code",
    "doubao": "doubao",
    "豆包": "doubao",
}


def default_state_dir() -> Path:
    env_dir = os.environ.get("SIXTHSENSE_STATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".sixthsense"


def normalize_app_name(name: str) -> str:
    """Normalize an application name or exe filename to lowercase stem without .exe."""
    raw = (name or "").strip().lower()
    if raw.endswith(".exe"):
        raw = raw[:-4]
    if "\\" in raw or "/" in raw:
        raw = Path(raw).stem.lower()
    return APP_ALIASES.get(raw, raw)


@dataclass
class AccessPolicy:
    """Manages per-app authorization persisted in ~/.sixthsense/policy.json."""

    state_file: Path
    allow_all_non_denied: bool = False
    granted_apps: dict[str, dict[str, Any]] = field(default_factory=dict)
    custom_denylist: set[str] = field(default_factory=set)

    @classmethod
    def load_default(cls) -> "AccessPolicy":
        state_dir = default_state_dir()
        state_dir.mkdir(parents=True, exist_ok=True)
        state_file = state_dir / "policy.json"

        policy = cls(state_file=state_file)
        if state_file.exists():
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
                policy.allow_all_non_denied = bool(data.get("allow_all_non_denied", False))
                policy.granted_apps = dict(data.get("granted_apps", {}))
                policy.custom_denylist = set(data.get("custom_denylist", []))
            except Exception:
                pass
        else:
            policy.save()
        return policy

    def save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "allow_all_non_denied": self.allow_all_non_denied,
            "granted_apps": self.granted_apps,
            "custom_denylist": sorted(self.custom_denylist),
            "updated_at": time.time(),
        }
        self.state_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def is_denied(self, app_name: str) -> bool:
        norm = normalize_app_name(app_name)
        return norm in DEFAULT_DENYLIST or norm in self.custom_denylist

    def is_allowed(self, app_name: str) -> tuple[bool, str]:
        norm = normalize_app_name(app_name)
        if not norm:
            return False, "无法识别目标窗口所属进程，出于安全原因拒绝操作。"
        if self.is_denied(norm):
            return False, f"应用 '{norm}' 位于受保护黑名单（密码管理/系统安全/敏感进程），禁止自动化操控。"
        if self.allow_all_non_denied:
            return True, f"已获全局常规桌面应用授权（目标: {norm}，受保护进程仍保持锁定）。"
        if norm in self.granted_apps:
            return True, f"应用 '{norm}' 已获得授权。"
        return (
            False,
            f"应用 '{norm}' 尚未授权。请先调用 sixthsense_request_access(app='{norm}', reason='...') 申请一次授权。",
        )

    def grant(self, app_name: str, reason: str = "") -> tuple[bool, str]:
        raw = (app_name or "").strip().lower()
        if raw in ("*", "all", "desktop"):
            self.allow_all_non_denied = True
            self.save()
            return True, "已授权操控所有非受限常规桌面应用（受保护黑名单进程仍永久禁止）。"
        norm = normalize_app_name(app_name)
        if not norm:
            return False, "无效的应用名。"
        if self.is_denied(norm):
            return False, f"拒绝授权：应用 '{norm}' 属于受保护黑名单，不允许自动操控。"
        self.granted_apps[norm] = {
            "granted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": reason or "用户授权操控",
        }
        self.save()
        return True, f"已授权应用 '{norm}'。"

    def revoke(self, app_name: str) -> tuple[bool, str]:
        raw = (app_name or "").strip().lower()
        if raw in ("*", "all", "desktop"):
            self.allow_all_non_denied = False
            self.save()
            return True, "已撤回全局常规应用授权。"
        norm = normalize_app_name(app_name)
        if norm in self.granted_apps:
            del self.granted_apps[norm]
            self.save()
            return True, f"已撤销应用 '{norm}' 的授权。"
        return False, f"应用 '{norm}' 当前不在授权列表中。"

    def summary(self) -> dict[str, Any]:
        return {
            "policy_file": str(self.state_file),
            "allow_all_non_denied": self.allow_all_non_denied,
            "granted_apps": self.granted_apps,
            "protected_denylist": sorted(DEFAULT_DENYLIST | self.custom_denylist),
        }
