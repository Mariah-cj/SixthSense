"""MCP tools for the SixthSense local lesson library."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from . import LessonStore

LEARN_TOOL_NAMES = ("sixthsense_search_lessons", "sixthsense_record_lesson")


def register_learn_tools(server: FastMCP) -> list[str]:
    """Register read/write local lesson store tools."""
    ro = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    rw = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @server.tool(annotations=ro)
    async def sixthsense_search_lessons(
        query: Annotated[str, Field(description="Search keywords matching app workflow, pitfall, or UI path.")] = "",
        app: Annotated[str | None, Field(description="Optional app filter (e.g. 'davinci_resolve', 'msedge').")] = None,
        limit: Annotated[int, Field(description="Maximum number of lessons to return (default 8).")] = 8,
    ) -> list[dict[str, Any]]:
        """Search local learned experiences by keywords, app filter and weighted score."""
        if limit < 0:
            raise ValueError("limit 必须 >= 0；请传入正整数（例如 limit=8）")

        def run() -> list[dict[str, Any]]:
            store = LessonStore()
            return [lesson.model_dump(mode="json") for lesson in store.search(query, app=app, limit=limit)]

        return await asyncio.to_thread(run)

    @server.tool(annotations=rw)
    async def sixthsense_record_lesson(
        app: Annotated[str, Field(description="Normalized application name (e.g. 'davinci_resolve', 'msedge').")],
        task_type: Annotated[str, Field(description="Task category (e.g. 'export', 'navigation', 'color_grade').")],
        outcome: Annotated[str, Field(description="Lesson outcome: 'success', 'gotcha', or 'failure'.")],
        summary: Annotated[str, Field(description="Concise one-line takeaway summarizing the verified UI workflow or pitfall.")],
        steps: Annotated[list[str] | None, Field(description="Ordered reproducible steps that worked or failed.")] = None,
        pitfall: Annotated[str, Field(description="Optional pitfall or error condition to avoid next time.")] = "",
        tags: Annotated[list[str] | None, Field(description="Optional search tags for faster retrieval.")] = None,
    ) -> dict[str, Any]:
        """Record or deduplicate-merge one local lesson in ~/.sixthsense/lessons.db."""
        payload: dict[str, Any] = {
            "app": app, "task_type": task_type, "outcome": outcome, "summary": summary,
            "steps": list(steps) if steps is not None else [], "pitfall": pitfall,
            "tags": list(tags) if tags is not None else [],
        }

        def run() -> dict[str, Any]:
            try:
                store = LessonStore()
                lesson = store.record(payload)
                return lesson.model_dump(mode="json")
            except ValidationError as exc:
                detail = exc.errors()[0].get("msg", str(exc)) if exc.errors() else str(exc)
                raise ValueError(f"invalid lesson fields: {detail}") from None

        return await asyncio.to_thread(run)

    return list(LEARN_TOOL_NAMES)
