"""Deterministic security & sensitive-operation guardrails for SixthSense."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Hard-protected processes that automation must NEVER access or launch.
PROTECTED_PROCESSES: frozenset[str] = frozenset(
    {
        "1password",
        "bitwarden",
        "keepass",
        "keepassxc",
        "lastpass",
        "dashlane",
        "enpass",
        "nordpass",
        "roboform",
        "protonpass",
        "consent",            # Windows UAC elevation prompt
        "credentialuibroker", # Windows Credential Manager
        "logonui",            # Windows login/lock screen
        "lockapp",
        "lsass",
        "csrss",
        "winlogon",
        "taskmgr",
        "regedit",
        "mmc",
        "secpol",
        "gpedit",
        "lusrmgr",
        "diskpart",
        "bcdedit",
        "runas",
        "smartscreen",
        "sechealthui",        # Windows Security / Defender UI
    }
)

# Shell / admin consoles that require explicit confirmation when launched.
SENSITIVE_SHELL_APPS: frozenset[str] = frozenset(
    {
        "cmd",
        "powershell",
        "pwsh",
        "wt",
        "windowsterminal",
        "control",
        "devmgmt",
    }
)

# Hotkeys blocked unconditionally (system security/lock screen).
HARD_DENY_HOTKEYS: frozenset[str] = frozenset(
    {
        "ctrl+alt+del",
        "ctrl+alt+delete",
        "win+l",
        "lwin+l",
        "rwin+l",
    }
)

# High-risk hotkeys requiring user approval / handback.
ASK_HOTKEYS: frozenset[str] = frozenset(
    {
        "win+r",
        "lwin+r",
        "win+x",
        "lwin+x",
        "ctrl+shift+esc",
        "shift+delete",
        "shift+del",
        "alt+f4",
    }
)

# Semantic UI target/label keywords that indicate human-only sensitive actions.
SENSITIVE_TARGET_CATEGORIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "credential",
        "密码 / 验证码 / 双重认证等隐私凭证区域",
        (
            "密码", "口令", "pin码", "验证码", "短信验证", "人机验证", "滑块验证",
            "安全验证", "双重认证", "动态口令", "password", "passcode", "captcha",
            "recaptcha", "hcaptcha", "turnstile", "2fa", "totp", "otp",
        ),
    ),
    (
        "payment",
        "付款 / 下单 / 转账 / 金融交易操作",
        (
            "确认支付", "立即支付", "付款", "去付款", "立即付款", "立即购买", "确认购买",
            "提交订单", "去结算", "立即结算", "微信支付", "支付宝", "转账", "提现",
            "充值", "confirm payment", "pay now", "checkout", "place order", "purchase",
            "billing",
        ),
    ),
    (
        "destructive",
        "不可逆删除 / 格式化 / 注销账号等高危操作",
        (
            "永久删除", "彻底删除", "清空回收站", "格式化", "注销账号", "删除账号",
            "恢复出厂", "delete account", "delete permanently", "empty recycle bin",
            "format drive", "factory reset",
        ),
    ),
    (
        "system_admin",
        "系统关机 / 重启 / 防护篡改等管理员操作",
        (
            "立即关机", "强制关机", "重启电脑", "关闭防火墙", "关闭实时保护",
            "shut down", "restart windows", "disable defender",
        ),
    ),
)

SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]{20,}=*"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)

SENSITIVE_PATH_FRAGMENTS: tuple[str, ...] = (
    "\\.ssh\\",
    "/.ssh/",
    "id_rsa",
    "id_ed25519",
    "\\windows\\system32\\",
    "\\windows\\syswow64\\",
    "\\system32\\config\\sam",
)


def normalize_hotkey(combo: str) -> str:
    """Canonicalize hotkey strings like 'Alt + F4' or 'Shift + Del'."""
    parts = [p.strip().lower() for p in combo.replace("+", " ").split() if p.strip()]
    alias = {
        "control": "ctrl",
        "lctrl": "ctrl",
        "rctrl": "ctrl",
        "menu": "alt",
        "lalt": "alt",
        "ralt": "alt",
        "lshift": "shift",
        "rshift": "shift",
        "super": "win",
        "meta": "win",
        "lwin": "win",
        "rwin": "win",
        "del": "delete",
        "return": "enter",
        "escape": "esc",
    }
    normed = [alias.get(p, p) for p in parts]
    order = {"ctrl": 0, "alt": 1, "shift": 2, "win": 3}
    mods = sorted([p for p in normed if p in order], key=lambda x: order[x])
    keys = [p for p in normed if p not in order]
    return "+".join(mods + keys)


def contains_secret_literal(text: str) -> bool:
    """Return True when text appears to contain a raw API token or private key."""
    if not text:
        return False
    return any(p.search(text) for p in SECRET_PATTERNS)


def is_sensitive_file_path(raw_path: str) -> bool:
    """Block copying credential keys or protected Windows system files via clipboard."""
    if not raw_path:
        return False
    norm = raw_path.strip().lower()
    name = Path(norm).name
    if name == ".env" or name.startswith(".env."):
        return True
    return any(frag in norm for frag in SENSITIVE_PATH_FRAGMENTS)


def match_sensitive_text(label: str) -> tuple[str, str] | None:
    """Match sensitive UI labels/targets against human-only guardrail categories."""
    low = (label or "").strip().lower()
    if not low:
        return None
    for cat, desc, keywords in SENSITIVE_TARGET_CATEGORIES:
        for kw in keywords:
            if kw in low:
                return cat, desc
    return None


def inspect_action_safety(
    spec: dict[str, Any],
    *,
    is_password: bool = False,
    resolved_label: str = "",
    held_keys: set[str] | None = None,
) -> tuple[str, str, str]:
    """Evaluate a desktop action before execution.

    Returns ``(decision, category, reason)`` where ``decision`` is one of
    ``'allow'``, ``'ask'``, or ``'deny'``.
    """
    act = str(spec.get("action") or "").strip().lower()
    target = str(spec.get("target") or "")
    text = str(spec.get("text") or spec.get("key") or "")

    if is_password:
        return (
            "deny",
            "password_field",
            "目标控件为密码输入框（IsPassword=True），出于安全规则已主动拦截并交还控制权，请由您本人输入。",
        )

    if act in ("key", "hotkey", "key_down"):
        effective_parts = list(held_keys or ()) + [text]
        combo = normalize_hotkey("+".join(p for p in effective_parts if p))
        if combo in HARD_DENY_HOTKEYS:
            return (
                "deny",
                "system_security_hotkey",
                f"快捷键 {combo!r} 属于系统安全/锁屏组合键，已主动拦截，请由您本人操作。",
            )
        if combo in ASK_HOTKEYS:
            return (
                "ask",
                "high_risk_hotkey",
                f"快捷键 {combo!r} 属于高风险操作（关闭窗口/永久删除/任务管理器/运行框），请确认是否执行或自行操作。",
            )

    if act in ("type", "set_value") and contains_secret_literal(text):
        return (
            "deny",
            "secret_leak",
            "检测到疑似明文密钥或私钥内容，禁止通过桌面输入链路写入，请由您本人粘贴。",
        )

    # Check visual:/ocr:/UIA label text, skipping raw free-form typing text
    combined_label = f"{target} {resolved_label}".strip()
    hit = match_sensitive_text(combined_label)
    if hit is not None:
        cat, desc = hit
        if cat == "credential":
            return (
                "deny",
                cat,
                f"目标控件涉及{desc}（{combined_label[:60]}），已主动拦截并交还控制权，请由您本人完成。",
            )
        return (
            "ask",
            cat,
            f"检测到高风险敏感交互（{desc}：{combined_label[:60]}），已主动拦截，请确认或由您亲自操作。",
        )

    return "allow", "", ""


def inspect_batch_safety(
    actions: list[dict[str, Any]],
    *,
    initial_held: set[str] | None = None,
) -> tuple[int, str, str, str]:
    """Validate an entire action batch while tracking held modifier/key state across steps.

    Catches split-chord bypasses such as ``key_down('alt')`` followed by ``key('f4')``.
    Returns ``(step_index_1based, decision, category, reason)``; ``(0, 'allow', '', '')`` if clean.
    """
    held: set[str] = set(initial_held or ())
    for idx, step in enumerate(actions, start=1):
        if not isinstance(step, dict):
            continue
        act = str(step.get("action") or "").strip().lower()
        text = str(step.get("text") or step.get("key") or "")

        dec, cat, reason = inspect_action_safety(step, held_keys=held)
        if dec != "allow":
            return idx, dec, cat, reason

        if act == "key_down" and text:
            for part in normalize_hotkey(text).split("+"):
                if part:
                    held.add(part)
        elif act == "key_up" and text:
            for part in normalize_hotkey(text).split("+"):
                held.discard(part)
    return 0, "allow", "", ""
