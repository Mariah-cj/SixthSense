"""MCP tools for planning and safely rendering SixthSense media edits."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from .mcp_tools import _validate_args
from .orchestrator import EditPlan, plan_highlight_montage, render_edit_plan

EDIT_TOOL_NAMES = ("sixthsense_plan_edit", "sixthsense_render_plan")


def register_edit_tools(server: FastMCP) -> list[str]:
    """Register the two edit orchestration tools (safe dry-run default)."""
    ro = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    rw = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)

    @server.tool(annotations=ro)
    async def sixthsense_plan_edit(
        path: Annotated[str, Field(description="Local video/audio file path to analyze and plan.")],
        start_s: Annotated[float | None, Field(description="Optional start offset in seconds (>= 0).")] = None,
        duration_s: Annotated[float | None, Field(description="Optional window duration in seconds (> 0).")] = None,
        target_total_s: Annotated[float, Field(description="Target montage duration in seconds (default 15.0).")] = 15.0,
        style: Annotated[str, Field(description="Editing style preset (e.g. 'concert_hype', 'smooth_story').")] = "concert_hype",
    ) -> dict[str, Any]:
        """Read-only planning: analyze local media with lessons and return a beat-snapped EditPlan JSON."""
        p = _validate_args(path, start_s, duration_s)
        plan = await asyncio.to_thread(
            plan_highlight_montage, p, start_s=start_s, duration_s=duration_s,
            target_total_s=target_total_s, style=style,
        )
        return plan.model_dump(mode="json")

    @server.tool(annotations=rw)
    async def sixthsense_render_plan(
        plan_json: Annotated[str, Field(description="Serialized EditPlan JSON string returned by sixthsense_plan_edit.")],
        output_path: Annotated[str, Field(description="Destination MP4 file path for the rendered video.")],
        dry_run: Annotated[bool, Field(description="If true (default), validate and return the FFmpeg command without writing files.")] = True,
        loudnorm: Annotated[bool, Field(description="If true, normalize output audio to -14 LUFS during render.")] = False,
    ) -> dict[str, Any]:
        """Validate an EditPlan JSON and optionally render it; dry_run=True by default never writes media."""
        if not isinstance(plan_json, str) or not plan_json.strip():
            raise ValueError("plan_json 不能为空；请传入 EditPlan JSON 字符串")
        try:
            plan = EditPlan.model_validate(json.loads(plan_json))
        except (json.JSONDecodeError, ValidationError, TypeError) as exc:
            raise ValueError(f"plan_json 不是合法的 EditPlan JSON：{str(exc)[:240]}") from None
        if not isinstance(output_path, str) or not output_path.strip():
            raise ValueError("output_path 不能为空；请传入输出 MP4 文件路径")
        result = await asyncio.to_thread(
            render_edit_plan, plan, output_path, dry_run=dry_run, loudnorm=loudnorm,
        )
        return result.model_dump(mode="json")

    return list(EDIT_TOOL_NAMES)
