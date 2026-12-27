"""Dry-run-first, reversible remediation planner & whitelisted ms-settings navigator."""

from __future__ import annotations

import os
import sys
from typing import Any

from .models import (
    FORBIDDEN_TOPICS,
    SAFE_SETTINGS_URIS,
    RemediationStep,
    SecurityGuideReport,
)
from .rules import evaluate_snapshot, run_security_audit, sanitize_security_text

_MANUAL_PLAYBOOKS: dict[str, list[str]] = {
    "DEF-01": [
        "打开「Windows 安全中心 -> 病毒和威胁防护 -> 管理设置」。",
        "开启「实时保护」，如需编译加速仅对项目构建目录添加局部排除项。",
    ],
    "DEF-02": [
        "打开「Windows 安全中心 -> 病毒和威胁防护 -> 管理设置」。",
        "确认开启「云提供的保护」与「篡改防护（Tamper Protection）」。",
    ],
    "DEF-03": [
        "打开「Windows 安全中心 -> 设备安全性 -> 内核隔离 -> 内存完整性」。",
        "如确认无老旧驱动冲突再开启并重启验证。",
    ],
    "DEF-04": [
        "打开「Windows 安全中心 -> 防火墙和网络保护」。",
        "确认域网络、专用网络、公用网络防火墙均处于开启状态。",
    ],
    "NET-01": [
        "在管理员 PowerShell 中确认 SCHANNEL 未显式启用 TLS 1.0/1.1 Server 项，保留 Win11 默认 TLS 1.2/1.3。",
    ],
    "NET-02": [
        "若无需访问老旧匿名 SMB 共享，在管理员终端关闭 AllowInsecureGuestAuth 并评估开启客户端 SMB 签名。",
    ],
    "NET-03": [
        "打开网卡 IPv4 属性 -> 高级 -> WINS，选择「禁用 TCP/IP 上的 NetBIOS」。",
    ],
    "NET-04": [
        "核对清单中绑定 0.0.0.0 / :: 的非系统进程，将仅需本机使用的开发服务改为绑定 127.0.0.1。",
    ],
    "ACC-01": [
        "打开控制面板 -> 用户账户 -> 更改用户账户控制设置，保持默认（至少第 3 档：安全桌面提示）。",
    ],
    "ACC-02": [
        "在管理员 PowerShell 确认内置 Guest 账户已禁用（Disable-LocalUser -Name Guest）且 LimitBlankPasswordUse=1。",
    ],
    "ACC-03": [
        "打开「设置 -> 系统 -> 远程桌面」，不使用时关闭；如必须使用，勾选「需要设备使用网络级身份验证（NLA）」。",
    ],
    "ASR-01": [
        "按 Win11 25H2 官方基线，先在管理员 PowerShell 将 PSExec/WMI 规则设为审计模式（Audit=2）：",
        "Add-MpPreference -AttackSurfaceReductionRules_Ids d1e49aac-8f56-4280-b9ba-993a6d77406c -AttackSurfaceReductionRules_Actions AuditMode",
    ],
    "ASR-02": [
        "在管理员终端通过组策略或注册表将 DisableIE11LaunchViaCOM 设为 1。",
    ],
    "ASR-03": [
        "删除或改回 Policies\\Attachments\\SaveZoneInformation=1 的禁用项，保持下载文件来源标记（MotW）开启。",
    ],
    "AUD-01": [
        "在本地组策略「计算机配置 -> 管理模板 -> 系统 -> 审核进程创建」中启用「在进程创建事件中包含命令行」。",
    ],
    "AUD-02": [
        "打开「设置 -> Windows 更新」，在剪辑或开发空闲期安装最新累积安全更新并重启。",
    ],
    "AUD-03": [
        "在本地安全策略中开启 NTLM 传入流量审计（仅审计记录，不阻断连接）。",
    ],
    "WKS-01": [
        "打开「设置 -> 应用 -> 启动」，人工核对并关闭不需要随开机启动的非核心软件。",
    ],
    "WKS-02": [
        "确认 ~/.sixthsense/daemon.json 仅绑定 127.0.0.1 且使用随机 64 字符 Bearer Token。",
    ],
    "WKS-03": [
        "打开「设置 -> 隐私和安全性 -> 常规」，关闭「允许应用使用我的广告 ID 向我展示个性化广告」。",
    ],
}


def _is_forbidden_request(raw_id: str) -> str:
    low = (raw_id or "").strip().lower()
    for kw in FORBIDDEN_TOPICS:
        if kw in low:
            return f"拒绝项 '{raw_id}'：触及安全禁区（严禁修改电源计划/休眠、绕过 UAC 或读取凭据）。"
    return ""


def build_remediation_guide(
    rule_ids: list[str],
    *,
    dry_run: bool = True,
    confirm_open_settings: bool = False,
    snapshot: dict[str, Any] | None = None,
) -> SecurityGuideReport:
    """Build a reviewable, reversible remediation plan; never mutates system configuration."""
    cleaned_ids = [str(r or "").strip() for r in rule_ids if str(r or "").strip()]
    if not cleaned_ids:
        return SecurityGuideReport(
            ok=False,
            dry_run=dry_run,
            system_mutated=False,
            requested_rule_ids=[],
            notice="rule_ids 不能为空；请先执行 sixthsense_security_audit 并传入用户确认要处理的规则编号（如 ['WKS-03']）。",
        )

    audit = (
        evaluate_snapshot(snapshot, include_markdown=False)
        if snapshot is not None
        else run_security_audit(include_markdown=False)
    )
    by_id = {f.rule_id.upper(): f for f in audit.findings}

    steps: list[RemediationStep] = []
    accepted = 0
    rejected = 0
    opened_any = False

    for raw in cleaned_ids:
        forbid = _is_forbidden_request(raw)
        if forbid:
            rejected += 1
            steps.append(
                RemediationStep(
                    rule_id=sanitize_security_text(raw, max_len=48),
                    title="安全禁区拦截",
                    accepted=False,
                    status_before="rejected",
                    workstation_impact="dev_caution",
                    requires_admin=True,
                    before_value="",
                    recommended_value="",
                    rejection_reason=forbid,
                )
            )
            continue

        norm = raw.upper()
        finding = by_id.get(norm)
        if finding is None:
            rejected += 1
            steps.append(
                RemediationStep(
                    rule_id=sanitize_security_text(raw, max_len=48),
                    title="未知规则编号",
                    accepted=False,
                    status_before="unknown",
                    workstation_impact="dev_caution",
                    requires_admin=True,
                    before_value="",
                    recommended_value="",
                    rejection_reason=f"未定义的规则编号 '{raw}'；请从 sixthsense_security_audit 返回的 rule_id 中选择。",
                )
            )
            continue

        accepted += 1
        opened = False
        uri = finding.settings_uri if finding.settings_uri in SAFE_SETTINGS_URIS else ""
        if (not dry_run) and confirm_open_settings and uri and (not finding.requires_admin_to_fix):
            if sys.platform == "win32" and hasattr(os, "startfile"):
                try:
                    os.startfile(uri)  # type: ignore[attr-defined]
                    opened = True
                    opened_any = True
                except OSError:
                    opened = False

        steps.append(
            RemediationStep(
                rule_id=finding.rule_id,
                title=finding.title,
                accepted=True,
                status_before=finding.status,
                workstation_impact=finding.workstation_impact,
                requires_admin=finding.requires_admin_to_fix,
                before_value=finding.current_value,
                recommended_value=finding.recommended_value,
                manual_steps=_MANUAL_PLAYBOOKS.get(finding.rule_id, ["请对照推荐值核验并逐项修改。"]),
                rollback=finding.rollback,
                settings_uri=uri,
                opened_settings=opened,
            )
        )

    notice = (
        "当前为只读规划模式（dry_run=True），未修改任何系统设置也未弹出窗口。"
        if dry_run
        else (
            "已按用户确认打开白名单系统设置页供人工核对，全程未自动篡改注册表、防火墙或服务。"
            if opened_any
            else "已生成逐项人工确认与回滚步骤；涉及管理员边界或无直达设置页的条目需由用户亲自操作。"
        )
    )
    return SecurityGuideReport(
        ok=(accepted > 0),
        dry_run=dry_run,
        system_mutated=False,
        requested_rule_ids=cleaned_ids,
        accepted_count=accepted,
        rejected_count=rejected,
        steps=steps,
        notice=notice,
    )
