"""Strongly-typed Pydantic models & constants for SixthSense M4 Windows Security Ops."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SECURITY_DOMAINS: tuple[str, ...] = (
    "defense",
    "network",
    "account",
    "asr",
    "audit",
    "workstation",
)

DomainName = Literal["defense", "network", "account", "asr", "audit", "workstation"]
FindingStatus = Literal["pass", "warn", "fail", "requires_admin", "not_applicable"]
FindingSeverity = Literal["critical", "high", "medium", "low", "info"]
WorkstationImpact = Literal["safe_default", "audit_first", "dev_caution"]

FORBIDDEN_TOPICS: tuple[str, ...] = (
    "powercfg",
    "power_plan",
    "power",
    "hiberfil",
    "hibernation",
    "sleep",
    "uac_bypass",
    "credential",
    "password_dump",
)

SAFE_SETTINGS_URIS: frozenset[str] = frozenset(
    {
        "ms-settings:windowsdefender",
        "ms-settings:windowsupdate",
        "ms-settings:privacy-general",
        "ms-settings:privacy-feedback",
        "ms-settings:appsfeatures-app",
        "ms-settings:startupapps",
        "ms-settings:remotedesktop",
        "ms-settings:network-status",
        "ms-settings:deviceencryption",
    }
)


class SecurityFinding(BaseModel):
    """Single deterministic rule evaluation result (all 10 AC-02 fields required)."""

    rule_id: str = Field(description="Unique rule identifier, e.g. 'DEF-01'.")
    title: str = Field(description="Concise human-readable rule title.")
    domain: DomainName = Field(description="Security domain bucket.")
    baseline_ref: str = Field(description="Authoritative Win11 25H2/26H2 or CIS v4.0 L1 reference.")
    status: FindingStatus = Field(description="Honest 5-state audit outcome.")
    severity: FindingSeverity = Field(description="Risk severity when non-compliant.")
    workstation_impact: WorkstationImpact = Field(description="Dev/creator workstation compatibility class.")
    current_value: str = Field(description="Sanitized observed state on this machine.")
    recommended_value: str = Field(description="Target security baseline setting.")
    impact_note: str = Field(description="Potential side-effect note for dev/media workflows.")
    rollback: str = Field(description="Exact step or command to restore previous state.")
    settings_uri: str = Field(default="", description="Optional whitelisted ms-settings: URI for manual verification.")
    requires_admin_to_fix: bool = Field(default=True, description="Whether changing this setting requires elevation.")


class SecurityAuditReport(BaseModel):
    """Complete read-only local Windows security audit summary."""

    ok: bool = True
    baseline_profile: str = "Windows 11 25H2/26H2 Security Baseline + CIS v4.0 L1 (Workstation)"
    os_version: str = ""
    is_admin: bool = False
    score: int = Field(ge=0, le=100)
    elapsed_ms: float = Field(ge=0.0)
    domains_checked: list[DomainName] = Field(default_factory=list)
    total_rules: int = 0
    counts: dict[str, int] = Field(default_factory=dict)
    findings: list[SecurityFinding] = Field(default_factory=list)
    markdown_report: str = ""


class RemediationStep(BaseModel):
    """One reviewable, reversible remediation plan item (never silently mutates system)."""

    rule_id: str
    title: str
    accepted: bool
    status_before: str
    workstation_impact: str
    requires_admin: bool
    before_value: str
    recommended_value: str
    manual_steps: list[str] = Field(default_factory=list)
    rollback: str = ""
    settings_uri: str = ""
    opened_settings: bool = False
    rejection_reason: str = ""


class SecurityGuideReport(BaseModel):
    """Controlled dry-run-first remediation plan and optional whitelisted settings navigation."""

    ok: bool = True
    dry_run: bool = True
    system_mutated: bool = False
    requested_rule_ids: list[str] = Field(default_factory=list)
    accepted_count: int = 0
    rejected_count: int = 0
    steps: list[RemediationStep] = Field(default_factory=list)
    notice: str = ""
