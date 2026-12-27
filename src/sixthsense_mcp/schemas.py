"""Typed Pydantic schemas & version constants for SixthSense v2.3 MCP tools."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SIXTHSENSE_VERSION = "2.5.1"


class ActionStep(BaseModel):
    """One deterministic desktop interaction step executed by ``sixthsense_act``."""

    model_config = ConfigDict(extra="allow")

    action: Literal[
        "click",
        "left_click",
        "double_click",
        "triple_click",
        "right_click",
        "middle_click",
        "mouse_move",
        "mouse_down",
        "mouse_up",
        "drag",
        "left_click_drag",
        "right_click_drag",
        "middle_click_drag",
        "scroll",
        "type",
        "set_value",
        "hotkey",
        "key",
        "key_down",
        "key_up",
        "wait",
        "invoke",
        "cursor_position",
    ] = Field(
        description=(
            "Action verb: click, double_click, right_click, mouse_move, drag, scroll, "
            "type, set_value, hotkey, key, key_down, key_up, wait, invoke, cursor_position."
        )
    )
    target: str = Field(
        default="",
        description=(
            "Semantic target selector (preferred over raw coordinates): '@eN' from inspect(mode='uia'), "
            "'Button:Save', 'id:AutomationId', 'ocr:VisibleText', 'ocr+visual:TextOrIcon' (auto falls back "
            "to local Qwen3-VL), or 'visual:description of unlabeled icon'."
        ),
    )
    coordinate: list[int] | None = Field(
        default=None,
        description="Optional [x, y] coordinate pair; interpreted according to coord_space ('auto', 'physical'/'screen', or 'image').",
    )
    coord_space: str = Field(
        default="",
        description="Optional per-step override for coordinate space: 'auto', 'physical'/'screen', or 'image'.",
    )
    end_coordinate: list[int] | None = Field(
        default=None,
        description="Optional [x2, y2] destination coordinate pair for drag actions.",
    )
    text: str = Field(
        default="",
        description="Text to type/set_value, or hotkey/key combo when 'key' is omitted (e.g. 'ctrl+s', 'enter').",
    )
    key: str = Field(
        default="",
        description="Key or hotkey combo for key/hotkey/key_down/key_up (e.g. 'ctrl+l', 'enter', 'pagedown').",
    )
    direction: Literal["up", "down", "left", "right"] = Field(
        default="down",
        description="Scroll direction for action='scroll': 'up', 'down', 'left', or 'right'.",
    )
    amount: int = Field(
        default=4,
        description="Scroll wheel notches for action='scroll' (e.g. 5-10 for full webpage scroll).",
    )
    button: Literal["left", "right", "middle"] = Field(
        default="left",
        description="Mouse button for click/mouse_down/mouse_up ('left', 'right', or 'middle').",
    )
    mode: Literal["auto", "paste", "keys"] = Field(
        default="auto",
        description="Typing mode for action='type': 'auto' (recommended), 'paste' (fast UTF-8/CJK), or 'keys'.",
    )
    clear_first: bool = Field(
        default=False,
        description="If true, select-all and clear the focused field before typing.",
    )
    duration_ms: int | None = Field(
        default=None,
        description="Sleep duration in milliseconds for action='wait' when 'until' is empty (e.g. 500).",
    )
    timeout_ms: int | None = Field(
        default=None,
        description="Timeout in milliseconds for action='wait' (used with 'until', default 8000).",
    )
    until: str = Field(
        default="",
        description="Optional wait condition for action='wait': 'screen_stable', 'title:...', 'ocr:...', or 'uia:...'.",
    )
    gone: bool = Field(
        default=False,
        description="If true with action='wait' and 'until', wait until the target disappears.",
    )
