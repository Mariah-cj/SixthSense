"""MCP tool registration for SixthSense M4 Windows Security Ops (2 tools)."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from sixthsense_desktop.action_log import ACTION_LOG

from .guide import build_remediation_guide
from .rules import run_security_audit

SECURITY_TOOL_NAMES: tuple[str, ...] = (
    "sixthsense_security_audit",
    "sixthsense_security_guide",
)


def register_security_tools(server: FastMCP) -> list[str]:
    """Register local-only Windows 11 security audit and dry-run remediation planner tools."""
    ro = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    guide_rw = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @server.tool(annotations=ro)
    async def sixthsense_security_audit(
        domains: Annotated[
            list[str] | None,
            Field(
                description=(
                    "Optional subset of security domains to audit: 'defense', 'network', 'account', "
                    "'asr', 'audit', 'workstation'. Omit or pass null to audit all 6 domains."
                )
            ),
        ] = None,
        include_markdown: Annotated[
            bool,
            Field(description="If true (default), include a formatted Chinese Markdown summary report."),
        ] = True,
    ) -> str:
        """Read-only local Windows 11 (25H2/26H2) & CIS v4.0 L1 security baseline audit (20 rules, zero mutations, secret-redacted)."""

        def _run() -> dict[str, Any]:
            from sixthsense_desktop.overlay import OVERLAY

            OVERLAY.set_observing("安全基线只读体检")
            try:
                report = run_security_audit(domains=domains, include_markdown=include_markdown)
                ACTION_LOG.record(
                    state="observing",
                    mode="security_audit",
                    app="WindowsSecurity",
                    action="security_audit",
                    target=",".join(report.domains_checked),
                    elapsed_ms=report.elapsed_ms,
                    ok=report.ok,
                    detail=f"score={report.score} fail={report.counts.get('fail', 0)} warn={report.counts.get('warn', 0)}",
                )
                return report.model_dump(mode="json")
            finally:
                OVERLAY.end_observing()

        res = await asyncio.to_thread(_run)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @server.tool(annotations=guide_rw)
    async def sixthsense_security_guide(
        rule_ids: Annotated[
            list[str],
            Field(description="Explicit list of rule IDs from sixthsense_security_audit to plan remediation for (e.g. ['WKS-03', 'NET-03'])."),
        ],
        dry_run: Annotated[
            bool,
            Field(description="If true (default), return reviewable before-values, manual steps, and rollback instructions without opening any UI or changing settings."),
        ] = True,
        confirm_open_settings: Annotated[
            bool,
            Field(description="Only when dry_run=False and explicitly approved by the user, allow opening whitelisted non-admin ms-settings: pages for manual review."),
        ] = False,
    ) -> str:
        """Build a reversible, item-by-item Windows security remediation & rollback plan (dry_run=True default, never bypasses UAC or touches power plans)."""

        def _run() -> dict[str, Any]:
            report = build_remediation_guide(
                rule_ids,
                dry_run=dry_run,
                confirm_open_settings=confirm_open_settings,
            )
            ACTION_LOG.record(
                state="observing",
                mode="security_guide",
                app="WindowsSecurity",
                action="security_guide",
                target=",".join(rule_ids[:6]),
                elapsed_ms=0.0,
                ok=report.ok,
                detail=f"dry_run={dry_run} accepted={report.accepted_count} rejected={report.rejected_count}",
            )
            return report.model_dump(mode="json")

        res = await asyncio.to_thread(_run)
        return json.dumps(res, ensure_ascii=False, indent=2)

    return list(SECURITY_TOOL_NAMES)
