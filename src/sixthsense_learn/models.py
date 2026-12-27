"""Strongly typed models for the local SixthSense lesson store."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

LessonOutcome = Literal["success", "failure", "gotcha"]


def utc_now() -> str:
    """Return the current UTC timestamp as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


class Lesson(BaseModel):
    """One reusable local experience entry."""

    model_config = ConfigDict(extra="forbid")

    id: int | None = None
    app: str = Field(min_length=1)
    task_type: str = Field(min_length=1)
    outcome: LessonOutcome
    summary: str = Field(min_length=1)
    steps: list[str] = Field(default_factory=list)
    pitfall: str = ""
    tags: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    use_count: int = Field(default=0, ge=0)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)