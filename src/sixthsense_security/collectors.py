"""Pure read-only Windows 11 security telemetry collectors (zero mutations, zero network)."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

from .models import SECURITY_DOMAINS

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]


def is_process_elevated() -> bool:
    """Return True if the current process runs with Administrator privileges."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _read_reg_value(hive: int, subkey: str, name: str) -> tuple[Any, str]:
    """Read a single registry value read-only; returns (value, 'ok'|'missing'|'access_denied')."""
    if winreg is None:
        return None, "missing"
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, name)
            return val, "ok"
    except FileNotFoundError:
        return None, "missing"
    except PermissionError:
        return None, "access_denied"
    except OSError:
        return None, "missing"


def _enum_reg_values(hive: int, subkey: str) -> tuple[dict[str, str], str]:
    """Enumerate all values in a registry key read-only."""
    if winreg is None:
        return {}, "missing"
    out: dict[str, str] = {}
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, idx)
                    out[str(name)] = str(val)
                    idx += 1
                except OSError:
                    break
        return out, "ok"
    except FileNotFoundError:
        return {}, "missing"
    except PermissionError:
        return {}, "access_denied"
    except OSError:
        return {}, "missing"


def _read_netbios_options() -> list[int]:
    """Read TcpipNetbiosOptions across TCP/IP interfaces (2 = disabled per Win11 25H2 baseline)."""
    if winreg is None:
        return []
    base = r"SYSTEM\CurrentControlSet\Services\NetBT\Parameters\Interfaces"
    opts: list[int] = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, winreg.KEY_READ) as root:
            idx = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, idx)
                    idx += 1
                    val, status = _read_reg_value(winreg.HKEY_LOCAL_MACHINE, f"{base}\\{sub}", "NetbiosOptions")
                    if status == "ok" and isinstance(val, int):
                        opts.append(val)
                except OSError:
                    break
    except OSError:
        pass
    return opts


def _collect_listening_ports() -> list[dict[str, Any]]:
    """Read-only local TCP listening sockets via psutil (never scans external hosts)."""
    try:
        import psutil
    except ImportError:
        return []

    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    try:
        conns = psutil.net_connections(kind="tcp")
    except Exception:
        return []

    for c in conns:
        if getattr(c, "status", "") != "LISTEN" or not c.laddr:
            continue
        ip = str(c.laddr.ip)
        port = int(c.laddr.port)
        if (ip, port) in seen:
            continue
        seen.add((ip, port))
        pname = ""
        if c.pid:
            try:
                pname = psutil.Process(c.pid).name()
            except Exception:
                pname = ""
        rows.append(
            {
                "ip": ip,
                "port": port,
                "pid": int(c.pid or 0),
                "process": pname,
                "loopback": ip in ("127.0.0.1", "::1", "localhost"),
            }
        )
    rows.sort(key=lambda r: (r["loopback"], r["port"]))
    return rows


def _collect_daemon_state() -> dict[str, Any]:
    """Read-only check of local SixthSense daemon config (never returns raw token)."""
    p = Path.home() / ".sixthsense" / "daemon.json"
    if not p.is_file():
        return {"exists": False}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        url = str(data.get("url") or data.get("base_url") or "")
        tok = str(data.get("token") or "")
        return {
            "exists": True,
            "loopback_only": ("127.0.0.1" in url or "localhost" in url) and "0.0.0.0" not in url,
            "token_strong": len(tok) >= 32 and tok.isascii(),
            "port": int(data.get("port") or 0),
            "version": str(data.get("version") or ""),
        }
    except Exception:
        return {"exists": True, "parse_error": True}


def _collect_powershell_readonly(domains: set[str], timeout_s: float = 8.0) -> dict[str, Any]:
    """Single batched read-only PowerShell probe for Defender / Firewall / Updates / Guest."""
    if sys.platform != "win32":
        return {}
    need_ps = bool(domains & {"defense", "account", "asr", "audit"})
    if not need_ps:
        return {}

    ps_script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$out = @{}
try {
    $mp = Get-MpComputerStatus
    if ($mp) {
        $out.defender = @{
            RealTimeProtectionEnabled = $mp.RealTimeProtectionEnabled
            AntivirusEnabled = $mp.AntivirusEnabled
            IsTamperProtected = $mp.IsTamperProtected
            BehaviorMonitorEnabled = $mp.BehaviorMonitorEnabled
            AntispywareSignatureAge = $mp.AntispywareSignatureAge
        }
    }
} catch {}
try {
    $pref = Get-MpPreference
    if ($pref) {
        $out.mp_pref = @{
            MAPSReporting = $pref.MAPSReporting
            AttackSurfaceReductionRules_Ids = @($pref.AttackSurfaceReductionRules_Ids)
            AttackSurfaceReductionRules_Actions = @($pref.AttackSurfaceReductionRules_Actions)
        }
    }
} catch {}
try {
    $fw = Get-NetFirewallProfile | Select-Object Name, Enabled, DefaultInboundAction
    if ($fw) { $out.firewall = @($fw) }
} catch {}
try {
    $dg = Get-CimInstance -ClassName Win32_DeviceGuard -Namespace root\Microsoft\Windows\DeviceGuard
    if ($dg) {
        $out.device_guard = @{
            VirtualizationBasedSecurityStatus = $dg.VirtualizationBasedSecurityStatus
            SecurityServicesRunning = @($dg.SecurityServicesRunning)
        }
    }
} catch {}
try {
    $guest = Get-LocalUser -Name 'Guest'
    if ($guest) { $out.guest_enabled = [bool]$guest.Enabled }
} catch {}
try {
    $hf = Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 1 HotFixID, InstalledOn
    if ($hf) {
        $out.latest_hotfix = @{
            HotFixID = [string]$hf.HotFixID
            InstalledOn = if ($hf.InstalledOn) { $hf.InstalledOn.ToString('yyyy-MM-dd') } else { '' }
        }
    }
} catch {}
$out | ConvertTo-Json -Depth 5 -Compress
""".strip()

    try:
        kwargs: dict[str, Any] = {}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            **kwargs,
        )
        raw = (proc.stdout or "").strip()
        if proc.returncode == 0 and raw.startswith("{"):
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
    return {}


def collect_system_snapshot(domains: tuple[str, ...] | list[str] | None = None) -> dict[str, Any]:
    """Collect a pure read-only Windows security snapshot across requested domains."""
    selected = set(domains or SECURITY_DOMAINS)
    hklm = winreg.HKEY_LOCAL_MACHINE if winreg is not None else 0
    hkcu = winreg.HKEY_CURRENT_USER if winreg is not None else 0

    os_caption = platform.platform()
    if winreg is not None:
        prod, _ = _read_reg_value(hklm, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "ProductName")
        disp, _ = _read_reg_value(hklm, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "DisplayVersion")
        build, _ = _read_reg_value(hklm, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "CurrentBuildNumber")
        ubr, _ = _read_reg_value(hklm, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "UBR")
        if prod or build:
            prod_str = str(prod or "Windows")
            try:
                if build and int(str(build)) >= 22000 and "Windows 10" in prod_str:
                    prod_str = prod_str.replace("Windows 10", "Windows 11", 1)
            except ValueError:
                pass
            os_caption = f"{prod_str} {disp or ''} (Build {build or '?'}.{ubr or '0'})".strip()

    ps_data = _collect_powershell_readonly(selected)

    reg: dict[str, Any] = {}
    if "defense" in selected:
        reg["hvci_enabled"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity", "Enabled"
        )
        reg["fw_domain"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\DomainProfile", "EnableFirewall"
        )
        reg["fw_private"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\StandardProfile", "EnableFirewall"
        )
        reg["fw_public"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\PublicProfile", "EnableFirewall"
        )

    if "network" in selected:
        reg["tls10_server"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Control\SecurityProviders\SCHANNEL\Protocols\TLS 1.0\Server", "Enabled"
        )
        reg["tls11_server"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Control\SecurityProviders\SCHANNEL\Protocols\TLS 1.1\Server", "Enabled"
        )
        reg["tls12_client"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Control\SecurityProviders\SCHANNEL\Protocols\TLS 1.2\Client", "Enabled"
        )
        reg["smb1_server"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Services\LanmanServer\Parameters", "SMB1"
        )
        reg["smb_require_sig"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Services\LanmanWorkstation\Parameters", "RequireSecuritySignature"
        )
        reg["smb_insecure_guest"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Services\LanmanWorkstation\Parameters", "AllowInsecureGuestAuth"
        )
        reg["netbios_options"] = _read_netbios_options()

    if "account" in selected:
        reg["uac_enable_lua"] = _read_reg_value(
            hklm, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System", "EnableLUA"
        )
        reg["uac_consent_admin"] = _read_reg_value(
            hklm, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System", "ConsentPromptBehaviorAdmin"
        )
        reg["uac_secure_desktop"] = _read_reg_value(
            hklm, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System", "PromptOnSecureDesktop"
        )
        reg["limit_blank_pwd"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Control\Lsa", "LimitBlankPasswordUse"
        )
        reg["rdp_deny"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Control\Terminal Server", "fDenyTSConnections"
        )
        reg["rdp_nla"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp", "UserAuthentication"
        )

    if "asr" in selected:
        reg["ie11_com_block"] = _read_reg_value(
            hklm, r"SOFTWARE\Policies\Microsoft\Internet Explorer\Main", "DisableIE11LaunchViaCOM"
        )
        reg["motw_disable_policy"] = _read_reg_value(
            hkcu, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Attachments", "SaveZoneInformation"
        )
        reg["motw_hklm_policy"] = _read_reg_value(
            hklm, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Attachments", "SaveZoneInformation"
        )

    if "audit" in selected:
        reg["proc_cmdline_audit"] = _read_reg_value(
            hklm, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System\Audit", "ProcessCreationIncludeCmdLine_Enabled"
        )
        reg["ntlm_audit_in"] = _read_reg_value(
            hklm, r"SYSTEM\CurrentControlSet\Control\Lsa\MSV1_0", "AuditReceivingNTLMTraffic"
        )
        reg["reboot_pending"] = _read_reg_value(
            hklm, r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired", ""
        )

    startup_hkcu: dict[str, str] = {}
    startup_hklm: dict[str, str] = {}
    if "workstation" in selected:
        startup_hkcu, _ = _enum_reg_values(hkcu, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run")
        startup_hklm, _ = _enum_reg_values(hklm, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run")
        reg["advertising_id"] = _read_reg_value(
            hkcu, r"SOFTWARE\Microsoft\Windows\CurrentVersion\AdvertisingInfo", "Enabled"
        )
        reg["telemetry_level"] = _read_reg_value(
            hklm, r"SOFTWARE\Policies\Microsoft\Windows\DataCollection", "AllowTelemetry"
        )

    return {
        "os_version": os_caption,
        "is_admin": is_process_elevated(),
        "reg": reg,
        "ps": ps_data,
        "listening_ports": _collect_listening_ports() if "network" in selected else [],
        "startup_hkcu": startup_hkcu,
        "startup_hklm": startup_hklm,
        "daemon_state": _collect_daemon_state() if "workstation" in selected else {},
    }
