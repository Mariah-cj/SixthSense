"""Tests for SixthSense v2 local Qwen3-VL visual grounder."""

from __future__ import annotations

from typing import Any

from PIL import Image

import sixthsense_desktop.visual_grounder as vg
from sixthsense_desktop.win32_input import CaptureMeta


def test_capture_meta_norm1000_mapping_respects_origin_and_scale() -> None:
    meta = CaptureMeta(
        display_index=0,
        origin_x=100,
        origin_y=50,
        phys_width=2000,
        phys_height=1000,
        img_width=1000,
        img_height=500,
    )
    assert meta.norm1000_to_screen(500, 500) == (1100, 550)
    assert meta.norm1000_to_screen(0, 1000) == (100, 1050)
    assert meta.norm1000_to_screen(1500, -10) == (2100, 50)
    assert meta.norm1000_to_image(250, 500) == (250, 250)


def test_parse_grounding_response_formats() -> None:
    p1 = vg.parse_grounding_response('```json\n{"found": true, "x": 495, "y": 447, "bbox": [480, 430, 510, 464], "label": "导出"}\n```')
    assert p1["found"] is True and (p1["x"], p1["y"]) == (495, 447) and p1["bbox"] == [480, 430, 510, 464]

    p2 = vg.parse_grounding_response('{"found": true, "bbox": [100, 200, 300, 400]}')
    assert p2["found"] is True and (p2["x"], p2["y"]) == (200, 300)

    p3 = vg.parse_grounding_response('click 742 660')
    assert p3["found"] is True and (p3["x"], p3["y"]) == (742, 660)

    p4 = vg.parse_grounding_response('{"found": false, "label": "not found"}')
    assert p4["found"] is False


def test_locate_visual_target_with_mocked_ollama(monkeypatch: Any) -> None:
    img = Image.new("RGB", (1024, 576), (25, 30, 40))
    meta = CaptureMeta(1, 0, 0, 2560, 1440, 1024, 576)

    monkeypatch.setattr(
        vg,
        "ensure_ollama_ready",
        lambda **_: {"ok": True, "warmed_now": False, "started_server": False, "elapsed_ms": 1.0},
    )
    monkeypatch.setattr(
        vg,
        "_prepare_grounding_image",
        lambda **_: (b"fakejpg", meta, img, "screen"),
    )

    class _FakeResp:
        status_code = 200

        @staticmethod
        def json() -> dict[str, Any]:
            return {"message": {"content": '{"found": true, "x": 500, "y": 500, "bbox": [450, 450, 550, 550], "label": "PlayButton"}'}}

    class _FakeClient:
        def post(self, *args: Any, **kwargs: Any) -> _FakeResp:
            return _FakeResp()

    monkeypatch.setattr(vg, "_get_http_client", lambda: _FakeClient())

    res = vg.locate_visual_target("蓝色播放按钮", draw_marker=True)
    assert res["ok"] is True and res["found"] is True
    assert res["screen_point"] == [1280, 720]
    assert res["image_point"] == [512, 288]
    assert res["bbox_screen"] == [1152, 648, 1408, 792]
    assert isinstance(res["preview_jpeg"], bytes) and len(res["preview_jpeg"]) > 100
