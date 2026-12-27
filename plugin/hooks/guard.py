"""Antigravity lifecycle hook for SixthSense v2: safety gate + Stop border cleanup."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

_env_src = os.environ.get("SIXTHSENSE_SRC_ROOT", "").strip()
SRC_ROOT = Path(_env_src).expanduser() if _env_src else (Path(__file__).resolve().parents[2] / "src")
if SRC_ROOT.is_dir() and str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


def _state_dir() -> Path:
    env_dir = os.environ.get("SIXTHSENSE_STATE_DIR", "").strip()
    p = Path(env_dir).expanduser() if env_dir else (Path.home() / ".sixthsense")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _gate_open_app(app_raw: str, ask_prefix: str) -> dict[str, str] | None:
    from sixthsense_desktop.policy import normalize_app_name
    from sixthsense_desktop.safety import PROTECTED_PROCESSES, SENSITIVE_SHELL_APPS

    app = normalize_app_name(app_raw)
    if app in PROTECTED_PROCESSES:
        return {"decision": "deny", "reason": f"应用 '{app}' 位于受保护黑名单（密码管理/UAC/系统安全），禁止控制。"}
    if app in SENSITIVE_SHELL_APPS:
        return {"decision": "ask", "reason": f"{ask_prefix} '{app}' 属于高权限/命令行工具，请确认是否允许打开？"}
    return None


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return

    event = str(payload.get("hookEventName") or "")

    if event == "Stop":
        try:
            (_state_dir() / "stop_signal").write_text(str(time.time()), encoding="utf-8")
        except Exception:
            pass
        print(json.dumps({}))
        return

    if event != "PreToolUse":
        print(json.dumps({}))
        return

    tc = payload.get("toolCall") or {}
    tool_name = str(tc.get("name") or "")
    args = tc.get("args") or {}

    server_name = str(args.get("ServerName") or "")
    inner_tool = str(args.get("ToolName") or tool_name)
    inner_args = args.get("Arguments") if isinstance(args.get("Arguments"), dict) else args
    short_tool = inner_tool.rsplit("/", 1)[-1]

    if server_name and "sixthsense" not in server_name.lower() and not short_tool.startswith("sixthsense_"):
        print(json.dumps({"decision": "allow"}))
        return
    if not short_tool.startswith("sixthsense_"):
        print(json.dumps({"decision": "allow"}))
        return

    from sixthsense_desktop.policy import normalize_app_name
    from sixthsense_desktop.safety import (
        PROTECTED_PROCESSES,
        contains_secret_literal,
        inspect_batch_safety,
        is_sensitive_file_path,
    )
    from sixthsense_desktop.win32_input import get_window_process_info

    if short_tool == "sixthsense_request_access":
        app_raw = str(inner_args.get("app") or "")
        low = app_raw.strip().lower()
        reason = str(inner_args.get("reason") or "桌面自动化操作")
        if low in ("*", "all", "desktop"):
            print(json.dumps({
                "decision": "ask",
                "reason": f"是否授权 SixthSense 控制所有常规桌面应用（受保护安全进程仍永久禁止）？（用途：{reason}）",
            }, ensure_ascii=False))
            return
        app = normalize_app_name(app_raw)
        if app in PROTECTED_PROCESSES:
            print(json.dumps({"decision": "deny", "reason": f"应用 '{app}' 位于受保护黑名单，禁止授权。"}, ensure_ascii=False))
            return
        print(json.dumps({
            "decision": "ask",
            "reason": f"是否授权 SixthSense 控制应用 '{app or '目标应用'}'？（用途：{reason}）",
        }, ensure_ascii=False))
        return

    if short_tool == "sixthsense_open_app":
        gated = _gate_open_app(str(inner_args.get("app") or ""), "打开")
        if gated is not None:
            print(json.dumps(gated, ensure_ascii=False))
            return

    if short_tool == "sixthsense_windows":
        w_act = str(inner_args.get("action") or "").strip().lower()
        raw_tp = str(inner_args.get("title_or_process") or "")
        raw_hwnd = int(inner_args.get("hwnd") or 0)
        if w_act == "close":
            proc_from_hwnd = ""
            if raw_hwnd > 0:
                try:
                    _, proc_from_hwnd = get_window_process_info(raw_hwnd)
                except Exception:
                    proc_from_hwnd = ""
            if "antigravity" in raw_tp.lower() or "antigravity" in proc_from_hwnd.lower():
                print(json.dumps({"decision": "deny", "reason": "禁止关闭当前正在运行的 Antigravity 主窗口。"}, ensure_ascii=False))
                return
            print(json.dumps({
                "decision": "force_ask",
                "reason": f"确认要关闭窗口 ({normalize_app_name(raw_tp) or proc_from_hwnd or raw_hwnd or '目标窗口'}) 吗？",
            }, ensure_ascii=False))
            return

    if short_tool == "sixthsense_control":
        c_act = str(inner_args.get("action") or "").strip().lower()
        text = str(inner_args.get("text") or "")
        path = str(inner_args.get("path") or "")
        paths = list(inner_args.get("paths") or []) + ([path] if path else [])
        if c_act == "clipboard_write" and contains_secret_literal(text):
            print(json.dumps({"decision": "deny", "reason": "检测到疑似明文密钥/私钥，拒绝写入剪贴板。"}, ensure_ascii=False))
            return
        if c_act in ("clipboard_write_image", "clipboard_write_files"):
            for p in paths:
                if is_sensitive_file_path(str(p)):
                    print(json.dumps({"decision": "deny", "reason": f"路径 '{p}' 属于敏感目录，禁止写入剪贴板。"}, ensure_ascii=False))
                    return
            if c_act == "clipboard_write_files":
                print(json.dumps({"decision": "ask", "reason": f"是否允许将本机文件写入剪贴板？（共 {len(paths)} 项）"}, ensure_ascii=False))
                return

    if short_tool == "sixthsense_act":
        step_idx, dec, _, reason = inspect_batch_safety(list(inner_args.get("actions") or []))
        if dec in ("deny", "ask"):
            print(json.dumps({
                "decision": "deny" if dec == "deny" else "force_ask",
                "reason": f"第 {step_idx} 步触发安全拦截：{reason}",
            }, ensure_ascii=False))
            return

    if short_tool == "sixthsense_video_studio":
        for key in ("input_path", "output_path", "output_dir", "chapters_path"):
            val = str(inner_args.get(key) or "")
            if val and is_sensitive_file_path(val):
                print(json.dumps({"decision": "deny", "reason": f"video_studio 参数 {key} 触及敏感路径。"}, ensure_ascii=False))
                return
        for p in list(inner_args.get("input_paths") or []):
            if p and is_sensitive_file_path(str(p)):
                print(json.dumps({"decision": "deny", "reason": f"video_studio 输入路径 '{p}' 触及敏感路径。"}, ensure_ascii=False))
                return

    print(json.dumps({"decision": "allow"}))


if __name__ == "__main__":
    main()
