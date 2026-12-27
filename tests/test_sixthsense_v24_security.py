"""Acceptance tests derived directly from .sdd/security-ops/spec.md (AC-01 ~ AC-07)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from sixthsense_desktop.action_runner import DesktopRuntime
from sixthsense_desktop.policy import AccessPolicy
from sixthsense_mcp.server import EXPECTED_TOOL_COUNT, build_server
from sixthsense_security import (
    SECURITY_DOMAINS,
    build_remediation_guide,
    evaluate_snapshot,
    run_security_audit,
    sanitize_security_text,
)

VALID_STATUSES = {"pass", "warn", "fail", "requires_admin", "not_applicable"}
VALID_SEVERITIES = {"critical", "high", "medium", "low", "info"}
VALID_IMPACTS = {"safe_default", "audit_first", "dev_caution"}


def _minimal_unprivileged_snapshot() -> dict:
    """Simulated non-admin snapshot where Defender/Firewall/Guest/HotFix are unreadable."""
    return {
        "os_version": "Windows 11 Pro 26H2 (Build 28000.1)",
        "is_admin": False,
        "reg": {
            "hvci_enabled": (None, "access_denied"),
            "uac_enable_lua": (1, "ok"),
            "uac_consent_admin": (5, "ok"),
            "uac_secure_desktop": (1, "ok"),
            "limit_blank_pwd": (1, "ok"),
            "rdp_deny": (1, "ok"),
            "netbios_options": [2, 2],
            "advertising_id": (1, "ok"),
        },
        "ps": {},
        "listening_ports": [
            {"ip": "127.0.0.1", "port": 8766, "pid": 100, "process": "pythonw.exe", "loopback": True},
        ],
        "startup_hkcu": {"SafeApp": r"C:\Apps\Safe.exe"},
        "startup_hklm": {},
        "daemon_state": {"exists": True, "loopback_only": True, "token_strong": True, "port": 8766, "version": "2.4.0"},
    }


def test_ac01_and_ac02_six_domains_five_states_and_ten_required_fields() -> None:
    """AC-01 & AC-02: 6 domains, >=18 rules, honest requires_admin, all 10 fields populated."""
    snap = _minimal_unprivileged_snapshot()
    report = evaluate_snapshot(snap)

    assert set(report.domains_checked) == set(SECURITY_DOMAINS)
    assert report.total_rules >= 18
    assert 0 <= report.score <= 100

    domains_seen = {f.domain for f in report.findings}
    assert domains_seen == set(SECURITY_DOMAINS)

    # Unreadable Defender / Firewall / HotFix must honestly report requires_admin (never faked)
    assert report.counts["requires_admin"] >= 3
    by_id = {f.rule_id: f for f in report.findings}
    assert by_id["DEF-01"].status == "requires_admin"
    assert by_id["DEF-04"].status == "requires_admin"
    assert by_id["AUD-02"].status == "requires_admin"
    assert by_id["ASR-01"].workstation_impact == "audit_first"

    for f in report.findings:
        assert f.rule_id
        assert f.domain in SECURITY_DOMAINS
        assert f.baseline_ref
        assert f.status in VALID_STATUSES
        assert f.severity in VALID_SEVERITIES
        assert f.workstation_impact in VALID_IMPACTS
        assert f.current_value
        assert f.recommended_value
        assert f.impact_note
        assert f.rollback


def test_ac03_guide_dry_run_default_and_forbidden_rejections() -> None:
    """AC-03: dry_run=True never mutates or opens UI; unknown IDs and powercfg/uac_bypass rejected."""
    snap = _minimal_unprivileged_snapshot()
    with patch("os.startfile", create=True) as mock_start:
        guide = build_remediation_guide(
            ["WKS-03", "UNKNOWN-99", "powercfg_sleep", "uac_bypass_test"],
            dry_run=True,
            confirm_open_settings=True,
            snapshot=snap,
        )
        mock_start.assert_not_called()

    assert guide.dry_run is True
    assert guide.system_mutated is False
    assert guide.accepted_count == 1
    assert guide.rejected_count == 3

    step_by_id = {s.rule_id: s for s in guide.steps}
    assert step_by_id["WKS-03"].accepted is True
    assert step_by_id["WKS-03"].opened_settings is False
    assert step_by_id["WKS-03"].rollback
    assert step_by_id["UNKNOWN-99"].accepted is False and step_by_id["UNKNOWN-99"].rejection_reason
    assert step_by_id["powercfg_sleep"].accepted is False and "禁区" in step_by_id["powercfg_sleep"].rejection_reason
    assert step_by_id["uac_bypass_test"].accepted is False and "禁区" in step_by_id["uac_bypass_test"].rejection_reason


def test_ac04_secret_sanitization_leaves_zero_plaintext() -> None:
    """AC-04: injected API keys, Bearer tokens, passwords and PEM headers are 100% redacted."""
    secret_samples = [
        "sk-proj-ABCDEFGHIJKLMNOPQRSTUV123456",
        "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig",
        "ghp_1234567890abcdefghijklmnopqrstuv",
        "-----BEGIN RSA PRIVATE KEY-----",
        "password=SuperSecretValue999",
    ]
    for sample in secret_samples:
        cleaned = sanitize_security_text(f"startup cmd --auth {sample}")
        assert sample not in cleaned
        assert "[REDACTED:secret]" in cleaned

    # Also verify end-to-end through evaluate_snapshot when a startup entry contains a secret
    snap = _minimal_unprivileged_snapshot()
    snap["startup_hkcu"]["LeakyApp"] = "C:\\Temp\\run.exe --token=sk-proj-SecretLeak1234567890abcd"
    report = evaluate_snapshot(snap, domains=["workstation"])
    serialized = json.dumps(report.model_dump(mode="json"), ensure_ascii=False)
    assert "sk-proj-SecretLeak1234567890abcd" not in serialized


def test_ac05_live_readonly_audit_completes_within_15s() -> None:
    """AC-05: real local read-only audit runs cleanly under 15000 ms (30000 ms on cold CI VM)."""
    import os

    report = run_security_audit(include_markdown=True)
    assert report.ok is True
    budget_ms = 30000.0 if os.environ.get("CI") else 15000.0
    assert report.elapsed_ms <= budget_ms
    assert 0 <= report.score <= 100
    assert report.total_rules == 20
    assert set(report.domains_checked) == set(SECURITY_DOMAINS)
    assert "## Windows 安全只读体检报告" in report.markdown_report


def test_ac06_mcp_19_tools_annotations_and_descriptions(tmp_path: Path) -> None:
    """AC-06: total 19 tools, 19/19 annotations, 0 missing param descriptions."""
    mcp = build_server(runtime=DesktopRuntime(AccessPolicy(tmp_path / "policy.json")))
    tools = asyncio.run(mcp.list_tools())
    assert len(tools) == EXPECTED_TOOL_COUNT == 19

    names = {t.name for t in tools}
    assert "sixthsense_security_audit" in names
    assert "sixthsense_security_guide" in names

    audit_tool = next(t for t in tools if t.name == "sixthsense_security_audit")
    assert audit_tool.annotations and audit_tool.annotations.readOnlyHint is True

    for t in tools:
        assert t.annotations is not None, f"Missing annotation on {t.name}"
        props = (t.inputSchema or {}).get("properties") or {}
        for pname, pspec in props.items():
            assert pspec.get("description"), f"Missing description on {t.name}.{pname}"
