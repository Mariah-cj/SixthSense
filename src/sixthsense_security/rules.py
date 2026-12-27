"""20-rule Windows 11 (25H2/26H2) Security Baseline + CIS v4.0 L1 pure evaluator & sanitizer."""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

from sixthsense_desktop.safety import contains_secret_literal

from .collectors import collect_system_snapshot
from .models import SECURITY_DOMAINS, DomainName, SecurityAuditReport, SecurityFinding

ASR_PSEXEC_WMI_GUID = "d1e49aac-8f56-4280-b9ba-993a6d77406c"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]{16,}=*"),
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*\S+"),
)

_SEVERITY_WEIGHT: dict[str, int] = {"critical": 15, "high": 10, "medium": 5, "low": 2, "info": 0}
_STATUS_ORDER: dict[str, int] = {"fail": 0, "warn": 1, "requires_admin": 2, "pass": 3, "not_applicable": 4}
_SEV_ORDER: dict[str, int] = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
_BENIGN_WILDCARD_PROCS: frozenset[str] = frozenset({"svchost.exe", "system", "lsass.exe", "services.exe", "wininit.exe", "spoolsv.exe"})


def sanitize_security_text(text: str, *, max_len: int = 320) -> str:
    """Strip any credential/secret/token literal from security audit outputs."""
    raw = str(text or "").replace("\r", " ").replace("\n", " ").strip()
    if not raw:
        return ""
    cleaned = raw
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED:secret]", cleaned)
    if contains_secret_literal(cleaned):
        return "[REDACTED:secret]"
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1] + "…"
    return cleaned


def _rv(reg: dict[str, Any], key: str) -> tuple[Any, str]:
    item = reg.get(key)
    if isinstance(item, (tuple, list)) and len(item) == 2:
        return item[0], str(item[1])
    return None, "missing"


def _mk(**kwargs: Any) -> SecurityFinding:
    for field in ("current_value", "recommended_value", "impact_note", "rollback", "title"):
        if field in kwargs:
            kwargs[field] = sanitize_security_text(str(kwargs[field]))
    return SecurityFinding(**kwargs)


def _eval_defense(snap: dict[str, Any]) -> list[SecurityFinding]:
    ps = snap.get("ps") or {}
    reg = snap.get("reg") or {}
    mp = ps.get("defender") or {}
    pref = ps.get("mp_pref") or {}
    dg = ps.get("device_guard") or {}
    fw = ps.get("firewall") or []
    findings: list[SecurityFinding] = []

    # DEF-01: Defender Real-Time Protection
    rtp = mp.get("RealTimeProtectionEnabled")
    if rtp is None:
        st, cur = "requires_admin", "当前会话未返回 Defender 实时保护状态（可能受权限或第三方杀软接管限制）"
    elif rtp is True:
        st, cur = "pass", "RealTimeProtectionEnabled=True"
    else:
        st, cur = "fail", f"RealTimeProtectionEnabled={rtp}"
    findings.append(_mk(
        rule_id="DEF-01", title="Microsoft Defender 实时保护", domain="defense",
        baseline_ref="Win11 25H2/26H2 Security Baseline · MDAV", status=st, severity="critical",
        workstation_impact="safe_default", current_value=cur, recommended_value="RealTimeProtectionEnabled=True",
        impact_note="开启对开发机无破坏；若编译目录过慢可仅对局部构建目录设排除而非全关。",
        rollback="在 Windows 安全中心 -> 病毒和威胁防护 -> 管理设置中恢复原开关状态。",
        settings_uri="ms-settings:windowsdefender", requires_admin_to_fix=True,
    ))

    # DEF-02: Cloud Protection & Tamper Protection
    tamper = mp.get("IsTamperProtected")
    maps = pref.get("MAPSReporting")
    if tamper is None and maps is None:
        st, cur = "requires_admin", "无法读取 TamperProtection / MAPSReporting 状态"
    elif tamper is True and (maps is None or int(maps) >= 1):
        st, cur = "pass", f"IsTamperProtected=True, MAPSReporting={maps}"
    elif tamper is False:
        st, cur = "fail", f"IsTamperProtected=False, MAPSReporting={maps}"
    else:
        st, cur = "warn", f"IsTamperProtected={tamper}, MAPSReporting={maps}"
    findings.append(_mk(
        rule_id="DEF-02", title="云端保护与防篡改保护（Tamper Protection）", domain="defense",
        baseline_ref="Win11 25H2/26H2 Security Baseline · MDAV", status=st, severity="high",
        workstation_impact="safe_default", current_value=cur, recommended_value="IsTamperProtected=True, MAPSReporting>=1",
        impact_note="防止恶意脚本静默关闭杀毒组件；Tamper Protection 只能由用户在安全中心亲自开关。",
        rollback="在 Windows 安全中心 -> 病毒和威胁防护 -> 管理设置中手动切回。",
        settings_uri="ms-settings:windowsdefender", requires_admin_to_fix=True,
    ))

    # DEF-03: VBS / HVCI Memory Integrity
    vbs = dg.get("VirtualizationBasedSecurityStatus")
    svcs = dg.get("SecurityServicesRunning") or []
    hvci_val, hvci_st = _rv(reg, "hvci_enabled")
    if vbs == 2 and (2 in svcs or hvci_val == 1):
        st, cur = "pass", f"VBS=Running(2), HVCI=Enabled (services={svcs})"
    elif hvci_val == 1:
        st, cur = "pass", "HVCI 注册表 Enabled=1"
    elif vbs is None and hvci_st == "access_denied":
        st, cur = "requires_admin", "无法读取 DeviceGuard / HVCI 状态"
    elif vbs == 2:
        st, cur = "warn", f"VBS=Running(2), 但 HVCI 未确认开启 (services={svcs}, reg={hvci_val})"
    else:
        st, cur = "warn", f"VBS={vbs}, HVCI reg={hvci_val}（未开启内存完整性）"
    findings.append(_mk(
        rule_id="DEF-03", title="虚拟化安全（VBS）与内存完整性（HVCI）", domain="defense",
        baseline_ref="Win11 26H2 Security Baseline · VBS/HVCI", status=st, severity="medium",
        workstation_impact="dev_caution", current_value=cur, recommended_value="VBS=Running(2) 且 HVCI=Enabled",
        impact_note="个别旧版虚拟网卡/反作弊/旧硬件驱动可能与 HVCI 冲突；开启后需重启验证驱动兼容性。",
        rollback="在 Windows 安全中心 -> 设备安全性 -> 内核隔离中关闭内存完整性并重启。",
        settings_uri="ms-settings:windowsdefender", requires_admin_to_fix=True,
    ))

    # DEF-04: Windows Firewall Profiles
    if isinstance(fw, list) and fw:
        disabled = [str(p.get("Name")) for p in fw if not p.get("Enabled")]
        if not disabled:
            st, cur = "pass", "Domain/Private/Public 三个防火墙配置文件全部启用"
        else:
            st, cur = "fail", f"以下防火墙配置未启用: {', '.join(disabled)}"
    else:
        vals = {k: _rv(reg, f"fw_{k}")[0] for k in ("domain", "private", "public")}
        if all(v == 1 for v in vals.values()):
            st, cur = "pass", "注册表显示 Domain/Private/Public 防火墙均启用"
        elif any(v == 0 for v in vals.values()):
            off = [k for k, v in vals.items() if v == 0]
            st, cur = "fail", f"防火墙关闭的配置: {', '.join(off)}"
        else:
            st, cur = "requires_admin", "未能读取防火墙配置状态"
    findings.append(_mk(
        rule_id="DEF-04", title="Windows 防火墙全配置文件启用", domain="defense",
        baseline_ref="CIS Windows 11 v4.0 L1 · Firewall", status=st, severity="critical",
        workstation_impact="safe_default", current_value=cur, recommended_value="Domain=On, Private=On, Public=On",
        impact_note="开启默认阻断陌生入站连接，不影响本地 127.0.0.1 MCP 与出站访问。",
        rollback="通过控制面板或 Set-NetFirewallProfile 恢复指定 Profile 状态。",
        settings_uri="ms-settings:windowsdefender", requires_admin_to_fix=True,
    ))
    return findings


def _eval_network(snap: dict[str, Any]) -> list[SecurityFinding]:
    reg = snap.get("reg") or {}
    ports = snap.get("listening_ports") or []
    findings: list[SecurityFinding] = []

    # NET-01: Legacy TLS 1.0/1.1 vs TLS 1.2/1.3
    t10, _ = _rv(reg, "tls10_server")
    t11, _ = _rv(reg, "tls11_server")
    if t10 == 1 or t11 == 1:
        st, cur = "fail", f"检测到显式启用旧协议: TLS1.0={t10}, TLS1.1={t11}"
    elif t10 == 0 and t11 == 0:
        st, cur = "pass", "TLS 1.0/1.1 Server 已显式禁用（现代 TLS 1.2/1.3 默认生效）"
    else:
        st, cur = "pass", "未显式启用 TLS 1.0/1.1（沿用 Win11 26H2 默认现代 TLS 1.2/1.3）"
    findings.append(_mk(
        rule_id="NET-01", title="现代传输加密（TLS 1.2/1.3，禁用遗留 TLS 1.0/1.1）", domain="network",
        baseline_ref="Win11 26H2 Security Baseline · Cryptography", status=st, severity="high",
        workstation_impact="safe_default", current_value=cur, recommended_value="禁用 TLS 1.0/1.1，仅用 TLS 1.2/1.3",
        impact_note="仅在连接极老旧校园/内网 HTTPS 站点时才可能出现握手不兼容。",
        rollback="删除或改回 SCHANNEL\\Protocols\\TLS 1.0|1.1 注册表项并重启。",
        settings_uri="ms-settings:network-status", requires_admin_to_fix=True,
    ))

    # NET-02: SMBv1 & SMB Signing / Insecure Guest
    smb1, _ = _rv(reg, "smb1_server")
    guest_smb, _ = _rv(reg, "smb_insecure_guest")
    sig, _ = _rv(reg, "smb_require_sig")
    if smb1 == 1 or guest_smb == 1:
        st, cur = "fail", f"SMBv1={smb1}, AllowInsecureGuestAuth={guest_smb}, RequireSigning={sig}"
    elif sig == 1:
        st, cur = "pass", f"SMBv1 未开启, AllowInsecureGuestAuth={guest_smb}, RequireSecuritySignature=1"
    else:
        st, cur = "warn", f"SMBv1 未开启，但 SMB 客户端强制签名未显式设为 1 (RequireSecuritySignature={sig})"
    findings.append(_mk(
        rule_id="NET-02", title="SMB 安全基线（禁用 SMBv1 与不安全来宾登录 + SMB 签名）", domain="network",
        baseline_ref="Win11 24H2/25H2 Security Baseline · SMB", status=st, severity="high",
        workstation_impact="dev_caution", current_value=cur, recommended_value="SMB1=0, AllowInsecureGuestAuth=0, RequireSecuritySignature=1",
        impact_note="若局域网 NAS/旧路由器仅支持匿名 SMB 共享，强制签名或禁来宾可能导致访问失败。",
        rollback="恢复 LanmanWorkstation\\Parameters 下 AllowInsecureGuestAuth/RequireSecuritySignature 原值。",
        settings_uri="ms-settings:network-status", requires_admin_to_fix=True,
    ))

    # NET-03: NetBIOS over TCP/IP (Win11 25H2 Baseline)
    nb_opts = reg.get("netbios_options") or []
    if not nb_opts:
        st, cur = "not_applicable", "未枚举到 NetBT 接口选项"
    elif all(v == 2 for v in nb_opts):
        st, cur = "pass", f"全部 {len(nb_opts)} 个网络接口均已禁用 NetBIOS (NetbiosOptions=2)"
    else:
        non_disabled = sum(1 for v in nb_opts if v != 2)
        st, cur = "warn", f"{non_disabled}/{len(nb_opts)} 个网络接口未强制禁用 NetBIOS (值={nb_opts[:6]})"
    findings.append(_mk(
        rule_id="NET-03", title="禁用 NetBIOS over TCP/IP 广播解析", domain="network",
        baseline_ref="Win11 25H2 Security Baseline · Network", status=st, severity="medium",
        workstation_impact="safe_default", current_value=cur, recommended_value="所有网卡 NetbiosOptions=2 (Disabled)",
        impact_note="减少局域网 NBNS 欺骗风险；仅极老旧局域网共享名解析依赖 NetBIOS。",
        rollback="在网卡 IPv4 高级 WINS 设置中切回默认（NetbiosOptions=0）。",
        settings_uri="ms-settings:network-status", requires_admin_to_fix=True,
    ))

    # NET-04: Non-loopback Listening Ports Exposure
    exposed = [
        p for p in ports
        if (not p.get("loopback")) and str(p.get("process") or "").lower() not in _BENIGN_WILDCARD_PROCS
    ]
    if not exposed:
        st, cur = "pass", f"共 {len(ports)} 个监听端口，未发现非常规进程绑定 0.0.0.0/:: 对外暴露"
    else:
        sample = ", ".join(f"{p['process'] or 'pid:' + str(p['pid'])}:{p['port']}({p['ip']})" for p in exposed[:6])
        st, cur = "warn", f"发现 {len(exposed)} 个非系统进程监听非回环地址: {sample}"
    findings.append(_mk(
        rule_id="NET-04", title="本机对外监听端口暴露面自查", domain="network",
        baseline_ref="CIS Windows 11 v4.0 L1 · Attack Surface", status=st, severity="medium",
        workstation_impact="dev_caution", current_value=cur, recommended_value="本地开发/AI 服务仅绑定 127.0.0.1，避免无鉴权暴露 0.0.0.0",
        impact_note="局域网联机或容器端口映射可能需要 0.0.0.0；请核对清单中是否有遗忘的测试服务。",
        rollback="调整对应服务的监听地址参数（如改回 127.0.0.1）或通过防火墙限制来源网段。",
        settings_uri="ms-settings:windowsdefender", requires_admin_to_fix=False,
    ))
    return findings


def _eval_account(snap: dict[str, Any]) -> list[SecurityFinding]:
    reg = snap.get("reg") or {}
    ps = snap.get("ps") or {}
    findings: list[SecurityFinding] = []

    # ACC-01: UAC + Secure Desktop
    lua, lua_st = _rv(reg, "uac_enable_lua")
    consent, _ = _rv(reg, "uac_consent_admin")
    sec_desk, _ = _rv(reg, "uac_secure_desktop")
    if lua_st == "access_denied":
        st, cur = "requires_admin", "无法读取 UAC 策略项"
    elif lua == 1 and (consent is None or int(consent) >= 2) and sec_desk == 1:
        st, cur = "pass", f"EnableLUA=1, ConsentPromptBehaviorAdmin={consent}, PromptOnSecureDesktop=1"
    elif lua == 0 or consent == 0:
        st, cur = "fail", f"UAC 已关闭或静默提权: EnableLUA={lua}, ConsentPromptBehaviorAdmin={consent}"
    else:
        st, cur = "warn", f"EnableLUA={lua}, ConsentPromptBehaviorAdmin={consent}, PromptOnSecureDesktop={sec_desk}"
    findings.append(_mk(
        rule_id="ACC-01", title="UAC 与管理员安全桌面确认（Admin Approval Mode）", domain="account",
        baseline_ref="Win11 26H2 Security Baseline · Administrator Protection", status=st, severity="critical",
        workstation_impact="safe_default", current_value=cur, recommended_value="EnableLUA=1, ConsentPromptBehaviorAdmin>=2, PromptOnSecureDesktop=1",
        impact_note="防止后台静默提权；本工具绝不触碰或绕过 UAC 弹窗。",
        rollback="在控制面板 -> 更改用户账户控制设置中恢复原档位。",
        settings_uri="ms-settings:windowsdefender", requires_admin_to_fix=True,
    ))

    # ACC-02: Guest Account Disabled & Blank Password Limit
    guest_on = ps.get("guest_enabled")
    blank, _ = _rv(reg, "limit_blank_pwd")
    if guest_on is True or blank == 0:
        st, cur = "fail", f"GuestEnabled={guest_on}, LimitBlankPasswordUse={blank}"
    elif guest_on is False and (blank == 1 or blank is None):
        st, cur = "pass", f"Guest 账户已禁用, LimitBlankPasswordUse={blank}"
    elif blank == 1:
        st, cur = "pass", "LimitBlankPasswordUse=1（Guest 状态未返回，默认禁用）"
    else:
        st, cur = "requires_admin", "未能读取 Guest 账户与空密码策略"
    findings.append(_mk(
        rule_id="ACC-02", title="内置来宾账户禁用与空密码网络登录限制", domain="account",
        baseline_ref="CIS Windows 11 v4.0 L1 · Account Policies", status=st, severity="high",
        workstation_impact="safe_default", current_value=cur, recommended_value="Guest=Disabled, LimitBlankPasswordUse=1",
        impact_note="对个人主力机无负面影响。",
        rollback="通过 Disable-LocalUser / Enable-LocalUser 与 Lsa\\LimitBlankPasswordUse 恢复。",
        settings_uri="", requires_admin_to_fix=True,
    ))

    # ACC-03: Remote Desktop (RDP) & NLA
    deny_rdp, _ = _rv(reg, "rdp_deny")
    nla, _ = _rv(reg, "rdp_nla")
    if deny_rdp == 1 or deny_rdp is None:
        st, cur = "pass", f"远程桌面已关闭 (fDenyTSConnections={deny_rdp})"
    elif deny_rdp == 0 and nla == 1:
        st, cur = "warn", "远程桌面已开启（已启用 NLA=1；如不常用建议关闭减小暴露面）"
    else:
        st, cur = "fail", f"远程桌面已开启且未强制 NLA (fDenyTSConnections=0, UserAuthentication={nla})"
    findings.append(_mk(
        rule_id="ACC-03", title="远程桌面（RDP）开关与网络级身份验证（NLA）", domain="account",
        baseline_ref="CIS Windows 11 v4.0 L1 · Remote Desktop", status=st, severity="high",
        workstation_impact="safe_default", current_value=cur, recommended_value="非必要关闭 RDP；启用时必须开启 NLA(UserAuthentication=1)",
        impact_note="如你不需要从外部远程桌面连这台笔记本，关闭可显著降低 3389 暴力破解风险。",
        rollback="在系统设置 -> 系统 -> 远程桌面中重新打开即可。",
        settings_uri="ms-settings:remotedesktop", requires_admin_to_fix=True,
    ))
    return findings


def _eval_asr(snap: dict[str, Any]) -> list[SecurityFinding]:
    ps = snap.get("ps") or {}
    reg = snap.get("reg") or {}
    pref = ps.get("mp_pref") or {}
    findings: list[SecurityFinding] = []

    # ASR-01: Attack Surface Reduction Rules (25H2 PSExec/WMI Audit)
    ids = [str(x).lower() for x in (pref.get("AttackSurfaceReductionRules_Ids") or [])]
    acts = list(pref.get("AttackSurfaceReductionRules_Actions") or [])
    if not pref:
        st, cur = "requires_admin", "当前权限未读取到 Defender ASR 规则列表"
    elif ASR_PSEXEC_WMI_GUID in ids:
        idx = ids.index(ASR_PSEXEC_WMI_GUID)
        mode = acts[idx] if idx < len(acts) else "?"
        st, cur = "pass", f"已配置 {len(ids)} 条 ASR 规则，含 25H2 PSExec/WMI 规则 (mode={mode})"
    elif ids:
        st, cur = "warn", f"已配置 {len(ids)} 条 ASR 规则，尚未加入 25H2 新增的 PSExec/WMI 审计规则"
    else:
        st, cur = "warn", "当前未配置自定义 ASR 规则（家庭/个人版默认空；建议先按 Audit 模式评估）"
    findings.append(_mk(
        rule_id="ASR-01", title="攻击面缩减规则（含 25H2 PSExec/WMI 审计项）", domain="asr",
        baseline_ref="Win11 25H2 Security Baseline · ASR d1e49aac", status=st, severity="medium",
        workstation_impact="audit_first", current_value=cur, recommended_value="25H2 PSExec/WMI 规则先设为 Audit(2) 观察无误杀",
        impact_note="直接设 Block(1) 可能误杀部分自动化安装或运维脚本；25H2 官方基线也要求先 Audit(2)。",
        rollback="通过 Remove-MpPreference -AttackSurfaceReductionRules_Ids 移除指定规则 GUID。",
        settings_uri="ms-settings:windowsdefender", requires_admin_to_fix=True,
    ))

    # ASR-02: Disable IE11 Launch via COM Automation (25H2)
    ie_com, _ = _rv(reg, "ie11_com_block")
    if ie_com == 1:
        st, cur = "pass", "DisableIE11LaunchViaCOM=1（已显式禁用 IE11 COM 启动）"
    else:
        st, cur = "warn", f"DisableIE11LaunchViaCOM={ie_com}（未通过策略显式禁用旧版 IE11 COM 调用）"
    findings.append(_mk(
        rule_id="ASR-02", title="禁用旧版 IE11 COM 自动化调用", domain="asr",
        baseline_ref="Win11 25H2 Security Baseline · Legacy IE11", status=st, severity="low",
        workstation_impact="safe_default", current_value=cur, recommended_value="DisableIE11LaunchViaCOM=1",
        impact_note="防止老旧恶意脚本经由 COM 唤起遗留 IE11 渲染引擎；现代浏览器/Edge 不受影响。",
        rollback="删除 HKLM\\SOFTWARE\\Policies\\Microsoft\\Internet Explorer\\Main\\DisableIE11LaunchViaCOM。",
        settings_uri="", requires_admin_to_fix=True,
    ))

    # ASR-03: Mark of the Web (MotW) preserved
    motw_u, _ = _rv(reg, "motw_disable_policy")
    motw_m, _ = _rv(reg, "motw_hklm_policy")
    if motw_u == 1 or motw_m == 1:
        st, cur = "fail", f"检测到关闭了下载文件来源标记 (SaveZoneInformation: HKCU={motw_u}, HKLM={motw_m})"
    else:
        st, cur = "pass", "Mark of the Web (Zone.Identifier) 保持默认开启，网络下载文件受 SmartScreen 保护"
    findings.append(_mk(
        rule_id="ASR-03", title="保留网络下载/复制文件的来源标记（Mark of the Web）", domain="asr",
        baseline_ref="Win11 24H2/25H2 Security Baseline · File Explorer MotW", status=st, severity="high",
        workstation_impact="safe_default", current_value=cur, recommended_value="不禁用 SaveZoneInformation（保留 MotW 标记）",
        impact_note="确保从网上下载的脚本与可执行文件会触发安全提示，防止误双击执行。",
        rollback="恢复 Policies\\Attachments\\SaveZoneInformation 原值。",
        settings_uri="ms-settings:windowsdefender", requires_admin_to_fix=False,
    ))
    return findings


def _eval_audit(snap: dict[str, Any]) -> list[SecurityFinding]:
    reg = snap.get("reg") or {}
    ps = snap.get("ps") or {}
    findings: list[SecurityFinding] = []

    # AUD-01: Event 4688 Command Line Auditing (25H2 Baseline)
    cmd_aud, _ = _rv(reg, "proc_cmdline_audit")
    if cmd_aud == 1:
        st, cur = "pass", "ProcessCreationIncludeCmdLine_Enabled=1"
    else:
        st, cur = "warn", f"ProcessCreationIncludeCmdLine_Enabled={cmd_aud}（未在进程创建日志中记录命令行）"
    findings.append(_mk(
        rule_id="AUD-01", title="进程创建审计日志包含命令行（Event ID 4688）", domain="audit",
        baseline_ref="Win11 25H2 Security Baseline · Logging", status=st, severity="low",
        workstation_impact="audit_first", current_value=cur, recommended_value="ProcessCreationIncludeCmdLine_Enabled=1",
        impact_note="便于事后溯源可疑脚本启动链；注意避免在命令行明文传入密码。",
        rollback="将 ProcessCreationIncludeCmdLine_Enabled 设回 0 或删除该项。",
        settings_uri="", requires_admin_to_fix=True,
    ))

    # AUD-02: Windows Update Freshness & Pending Reboot
    hotfix = ps.get("latest_hotfix") or {}
    installed_on = str(hotfix.get("InstalledOn") or "")
    hf_id = str(hotfix.get("HotFixID") or "")
    _, reboot_st = _rv(reg, "reboot_pending")
    if reboot_st == "ok":
        st, cur = "warn", f"存在待重启的 Windows 更新（最近补丁 {hf_id} @ {installed_on}）"
    elif installed_on:
        try:
            age_days = (datetime.now() - datetime.strptime(installed_on, "%Y-%m-%d")).days
            if age_days <= 45:
                st, cur = "pass", f"最近补丁 {hf_id} 安装于 {installed_on}（约 {max(0, age_days)} 天前）"
            else:
                st, cur = "warn", f"最近补丁 {hf_id} 安装于 {installed_on}（已超过 {age_days} 天，建议检查更新）"
        except ValueError:
            st, cur = "pass", f"最近补丁 {hf_id} ({installed_on})"
    else:
        st, cur = "requires_admin", "未能读取最近已安装补丁记录"
    findings.append(_mk(
        rule_id="AUD-02", title="系统安全补丁新鲜度与待重启状态", domain="audit",
        baseline_ref="CIS Windows 11 v4.0 L1 · Windows Update", status=st, severity="medium",
        workstation_impact="safe_default", current_value=cur, recommended_value="45 天内保持安全补丁更新且无积压重启",
        impact_note="建议在剪辑渲染空档期统一安装更新并重启。",
        rollback="可在设置 -> Windows 更新 -> 更新历史记录 -> 卸载更新中回退单个补丁。",
        settings_uri="ms-settings:windowsupdate", requires_admin_to_fix=False,
    ))

    # AUD-03: NTLM Auditing (25H2 Baseline)
    ntlm, ntlm_st = _rv(reg, "ntlm_audit_in")
    if ntlm_st == "access_denied":
        st, cur = "requires_admin", "当前权限无法读取 NTLM 审计项"
    elif isinstance(ntlm, int) and ntlm >= 1:
        st, cur = "pass", f"AuditReceivingNTLMTraffic={ntlm}（已开启 NTLM 审计）"
    else:
        st, cur = "warn", f"AuditReceivingNTLMTraffic={ntlm}（未开启 NTLM 审计日志）"
    findings.append(_mk(
        rule_id="AUD-03", title="增强 NTLM 身份验证审计", domain="audit",
        baseline_ref="Win11 25H2 Security Baseline · NTLM Auditing", status=st, severity="low",
        workstation_impact="audit_first", current_value=cur, recommended_value="AuditReceivingNTLMTraffic>=1",
        impact_note="仅开启审计记录，不阻断任何登录或共享连接。",
        rollback="删除或清零 Control\\Lsa\\MSV1_0\\AuditReceivingNTLMTraffic。",
        settings_uri="", requires_admin_to_fix=True,
    ))
    return findings


def _eval_workstation(snap: dict[str, Any]) -> list[SecurityFinding]:
    reg = snap.get("reg") or {}
    run_u = snap.get("startup_hkcu") or {}
    run_m = snap.get("startup_hklm") or {}
    daemon = snap.get("daemon_state") or {}
    findings: list[SecurityFinding] = []

    # WKS-01: Startup Run Entries Hygiene
    all_runs = {**{f"HKCU:{k}": v for k, v in run_u.items()}, **{f"HKLM:{k}": v for k, v in run_m.items()}}
    suspicious = [
        k for k, v in all_runs.items()
        if any(tok in v.lower() for tok in ("\\temp\\", "powershell", "wscript", "mshta", "cmd.exe /c"))
    ]
    names_preview = ", ".join(list(all_runs.keys())[:8])
    if suspicious:
        st, cur = "fail", f"开机自启共 {len(all_runs)} 项，发现可疑脚本/Temp 路径项: {', '.join(suspicious)}"
    elif len(all_runs) > 12:
        st, cur = "warn", f"开机自启共 {len(all_runs)} 项（偏多，建议精简）: {names_preview}"
    else:
        st, cur = "pass", f"开机自启共 {len(all_runs)} 项，未发现 Temp/脚本类异常项 ({names_preview or '无'})"
    findings.append(_mk(
        rule_id="WKS-01", title="开机自启项暴露面核查（HKCU/HKLM Run）", domain="workstation",
        baseline_ref="CIS Windows 11 v4.0 L1 · Persistence Hygiene", status=st, severity="medium",
        workstation_impact="dev_caution", current_value=cur, recommended_value="无 Temp/脚本型异常自启，且仅保留必要启动项",
        impact_note="清理自启前请确认对应软件（输入法/显卡面板/代理）是否需要随开机启动。",
        rollback="在系统设置 -> 应用 -> 启动中重新开启对应开关。",
        settings_uri="ms-settings:startupapps", requires_admin_to_fix=False,
    ))

    # WKS-02: Local SixthSense Daemon Loopback & Auth Check
    if not daemon.get("exists"):
        st, cur = "not_applicable", "未发现 ~/.sixthsense/daemon.json（尚未启动共享守护进程）"
    elif daemon.get("loopback_only") and daemon.get("token_strong"):
        st, cur = "pass", f"共享守护进程仅绑定 127.0.0.1:{daemon.get('port')} 且启用 >=32 字符 Bearer Token (v{daemon.get('version')})"
    else:
        st, cur = "fail", f"本地守护配置存在暴露或弱鉴权风险 (loopback={daemon.get('loopback_only')}, token_strong={daemon.get('token_strong')})"
    findings.append(_mk(
        rule_id="WKS-02", title="SixthSense 本地共享守护进程回环与鉴权自检", domain="workstation",
        baseline_ref="SixthSense Constitution C4 · Local Loopback Auth", status=st, severity="high",
        workstation_impact="safe_default", current_value=cur, recommended_value="仅绑定 127.0.0.1 且使用 >=32 字符随机 Bearer Token",
        impact_note="防止局域网其他设备未授权调用本机桌面控制接口。",
        rollback="重启 SixthSense 共享守护进程会自动轮换新的 64 字符随机 Token。",
        settings_uri="", requires_admin_to_fix=False,
    ))

    # WKS-03: Advertising ID & Privacy Telemetry
    ad_id, _ = _rv(reg, "advertising_id")
    telem, _ = _rv(reg, "telemetry_level")
    if ad_id == 1:
        st, cur = "warn", f"系统广告 ID 已开启 (AdvertisingInfo.Enabled=1), AllowTelemetry={telem}"
    else:
        st, cur = "pass", f"系统广告 ID 已关闭 (Enabled={ad_id}), AllowTelemetry={telem}"
    findings.append(_mk(
        rule_id="WKS-03", title="系统广告 ID 与隐私诊断开关", domain="workstation",
        baseline_ref="CIS Windows 11 v4.0 L1 · Privacy", status=st, severity="low",
        workstation_impact="safe_default", current_value=cur, recommended_value="AdvertisingInfo.Enabled=0（关闭跨应用广告追踪）",
        impact_note="普通用户即可在系统设置 -> 隐私和安全性 -> 常规中关闭，不影响任何开发软件。",
        rollback="在系统设置 -> 隐私和安全性 -> 常规中重新打开“允许应用使用广告 ID”。",
        settings_uri="ms-settings:privacy-general", requires_admin_to_fix=False,
    ))
    return findings


_EVALUATORS = {
    "defense": _eval_defense,
    "network": _eval_network,
    "account": _eval_account,
    "asr": _eval_asr,
    "audit": _eval_audit,
    "workstation": _eval_workstation,
}


def _render_markdown(report: SecurityAuditReport) -> str:
    lines = [
        f"## Windows 安全只读体检报告（得分：**{report.score}/100**）",
        f"- 系统：`{report.os_version}` · 当前权限：`{'管理员' if report.is_admin else '标准用户'}` · 耗时：`{report.elapsed_ms:.0f} ms`",
        (
            f"- 汇总：共 `{report.total_rules}` 项（通过 `{report.counts.get('pass', 0)}` · "
            f"待优化 `{report.counts.get('warn', 0)}` · 高危 `{report.counts.get('fail', 0)}` · "
            f"需管理员核验 `{report.counts.get('requires_admin', 0)}` · 不适用 `{report.counts.get('not_applicable', 0)}`）"
        ),
        "",
        "| 规则 | 状态 | 风险 | 兼容分级 | 项目 | 当前观测 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for f in report.findings:
        lines.append(
            f"| `{f.rule_id}` | `{f.status}` | `{f.severity}` | `{f.workstation_impact}` | {f.title} | {f.current_value} |"
        )
    return "\n".join(lines)


def evaluate_snapshot(
    snapshot: dict[str, Any],
    *,
    domains: list[str] | None = None,
    include_markdown: bool = True,
    elapsed_ms: float = 0.0,
) -> SecurityAuditReport:
    """Pure-function evaluation of a collected snapshot (deterministic & offline testable)."""
    selected: list[DomainName] = [
        d for d in (domains or list(SECURITY_DOMAINS)) if d in SECURITY_DOMAINS
    ]  # type: ignore[misc]
    if not selected:
        selected = list(SECURITY_DOMAINS)  # type: ignore[assignment]

    findings: list[SecurityFinding] = []
    for dom in selected:
        findings.extend(_EVALUATORS[dom](snapshot))

    findings.sort(key=lambda f: (_STATUS_ORDER[f.status], _SEV_ORDER[f.severity], f.rule_id))

    counts = {k: 0 for k in ("pass", "warn", "fail", "requires_admin", "not_applicable")}
    deduction = 0
    for f in findings:
        counts[f.status] = counts.get(f.status, 0) + 1
        if f.status == "fail":
            deduction += _SEVERITY_WEIGHT.get(f.severity, 5)
        elif f.status == "warn":
            deduction += max(1, _SEVERITY_WEIGHT.get(f.severity, 2) // 2)
    score = max(0, min(100, 100 - deduction))

    report = SecurityAuditReport(
        ok=True,
        os_version=sanitize_security_text(str(snapshot.get("os_version") or "")),
        is_admin=bool(snapshot.get("is_admin", False)),
        score=score,
        elapsed_ms=round(max(0.0, float(elapsed_ms)), 1),
        domains_checked=selected,
        total_rules=len(findings),
        counts=counts,
        findings=findings,
    )
    if include_markdown:
        report.markdown_report = _render_markdown(report)
    return report


def run_security_audit(
    *,
    domains: list[str] | None = None,
    include_markdown: bool = True,
) -> SecurityAuditReport:
    """Execute a full local read-only security audit on this Windows workstation."""
    t0 = time.perf_counter()
    selected = [d for d in (domains or list(SECURITY_DOMAINS)) if d in SECURITY_DOMAINS] or list(SECURITY_DOMAINS)
    snap = collect_system_snapshot(selected)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return evaluate_snapshot(snap, domains=selected, include_markdown=include_markdown, elapsed_ms=elapsed_ms)
