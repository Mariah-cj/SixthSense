"""Unit & open-source hygiene tests for SixthSense v2.5 (Cloud VLM, 2-stage crop zoom, safety & portability)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from sixthsense_desktop.safety import contains_secret_literal
from sixthsense_desktop.visual_grounder import (
    _extract_openai_text,
    locate_visual_target,
    resolve_visual_provider,
)
from sixthsense_desktop.win32_input import CaptureMeta

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_safety_blocks_modern_secret_prefixes() -> None:
    for sample in (
        "sk-proj-TestFakeKey1234567890abcdef",
        "sk-ant-api03-FakeKey1234567890abcdef",
        "ghp_1234567890abcdefghijklmnopqrstuvwxyz",
        "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.fake.sig",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
    ):
        assert contains_secret_literal(sample) is True, f"Failed to block: {sample[:16]}"
    assert contains_secret_literal("SixthSense-v2.5-normal-text") is False


def test_visual_provider_auto_fallback_to_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIXTHSENSE_VISUAL_PROVIDER", raising=False)
    monkeypatch.setattr("sixthsense_desktop.visual_grounder._tcp_open", lambda *a, **kw: False)
    monkeypatch.setattr("sixthsense_desktop.visual_grounder._find_ollama_exe", lambda: None)
    monkeypatch.setenv("SIXTHSENSE_VISUAL_API_BASE", "https://api.example.test/v1")
    monkeypatch.setenv("SIXTHSENSE_VISUAL_API_KEY", "test-ephemeral-token")
    assert resolve_visual_provider("auto") == "openai_compat"
    assert resolve_visual_provider("ollama") == "ollama"


def test_cloud_vlm_chat_completions_and_responses_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_img = Image.new("RGB", (640, 360), (20, 24, 30))
    fake_meta = CaptureMeta(display_index=1, origin_x=0, origin_y=0, phys_width=1920, phys_height=1080, img_width=640, img_height=360)
    monkeypatch.setattr(
        "sixthsense_desktop.visual_grounder._prepare_grounding_image",
        lambda **kw: (b"\xff\xd8\xff\xe0jpg", fake_meta, fake_img, "screen"),
    )
    monkeypatch.setenv("SIXTHSENSE_VISUAL_API_BASE", "https://relay.example.test/v1")
    monkeypatch.setenv("SIXTHSENSE_VISUAL_API_KEY", "ephemeral-secret-not-in-output")
    monkeypatch.setenv("SIXTHSENSE_VISUAL_CLOUD_MODEL", "gpt-4o-mini")

    calls: list[str] = []

    class _FakeCloudClient:
        def post(self, url: str, headers: dict, json: dict):  # noqa: A002
            calls.append(url)
            if url.endswith("/chat/completions"):
                return SimpleNamespace(status_code=404, text="use /responses", json=lambda: {})
            return SimpleNamespace(
                status_code=200,
                text="",
                json=lambda: {
                    "output_text": '{"found": true, "x": 500, "y": 500, "bbox": [480, 480, 520, 520], "label": "center icon"}'
                },
            )

    monkeypatch.setattr("sixthsense_desktop.visual_grounder._get_cloud_http_client", lambda: _FakeCloudClient())
    res = locate_visual_target("center icon", provider="openai_compat", refine_crop=False)

    assert res["ok"] is True and res["found"] is True
    assert res["provider"] == "openai_compat"
    assert res["screen_point"] == [960, 540]
    assert len(calls) == 2 and calls[0].endswith("/chat/completions") and calls[1].endswith("/responses")
    assert "ephemeral-secret-not-in-output" not in json.dumps(res, ensure_ascii=False)


def test_two_stage_crop_zoom_refinement(monkeypatch: pytest.MonkeyPatch) -> None:
    stage1_meta = CaptureMeta(display_index=1, origin_x=0, origin_y=0, phys_width=1920, phys_height=1080, img_width=1024, img_height=576)
    stage2_meta = CaptureMeta(display_index=1, origin_x=640, origin_y=330, phys_width=640, phys_height=420, img_width=640, img_height=420)
    fake_img = Image.new("RGB", (1024, 576), (16, 18, 24))

    def _fake_prepare(**kw):
        if kw.get("region") is not None:
            return b"\xff\xd8\xff\xe0crop", stage2_meta, fake_img, "region"
        return b"\xff\xd8\xff\xe0full", stage1_meta, fake_img, "screen"

    monkeypatch.setattr("sixthsense_desktop.visual_grounder._prepare_grounding_image", _fake_prepare)
    monkeypatch.setattr("sixthsense_desktop.visual_grounder.ensure_ollama_ready", lambda **kw: {"ok": True, "warmed_now": False})

    answers = iter([
        '{"found": true, "x": 500, "y": 500, "label": "coarse"}',
        '{"found": true, "x": 750, "y": 250, "bbox": [700, 200, 800, 300], "label": "refined"}',
    ])
    monkeypatch.setattr("sixthsense_desktop.visual_grounder._query_ollama_vlm", lambda **kw: next(answers))

    res = locate_visual_target("tiny toolbar button", provider="ollama", refine_crop=True)
    assert res["ok"] is True
    assert res["refined"] is True
    assert res["coarse_screen_point"] == [960, 540]
    # Stage-2: origin (640, 330) + 0.75*640=480 -> 1120; 0.25*420=105 -> 435
    assert res["screen_point"] == [1120, 435]
    assert res["label"] == "refined"


def test_extract_openai_text_variants() -> None:
    assert _extract_openai_text({"choices": [{"message": {"content": "hello"}}]}) == "hello"
    assert _extract_openai_text({"choices": [{"message": {"content": [{"type": "text", "text": "ok"}]}}]}) == "ok"
    assert _extract_openai_text({"output": [{"content": [{"text": "resp"}]}]}) == "resp"


def test_repo_has_zero_private_hardcoded_paths() -> None:
    """Permanent OSS hygiene guard: no personal machine paths in src/, plugin/, scripts/, connectors/."""
    forbidden = re.compile(
        r"(C:[\\/]+Users[\\/]+[^\\/\s]+[\\/]+\.sixthsense|D:[\\/]+Caches[\\/]+ollama|D:[\\/]+Media[\\/]+DVC|D:[\\/]+Tools[\\/]+bin|D:[\\/]+Projects[\\/]+SixthSense)",
        re.IGNORECASE,
    )
    hits: list[str] = []
    for folder in ("src", "plugin", "scripts", "connectors"):
        base = REPO_ROOT / folder
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in (".py", ".ps1", ".json", ".md", ".toml", ".yml", ".yaml"):
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            m = forbidden.search(text)
            if m:
                hits.append(f"{p.relative_to(REPO_ROOT)} -> {m.group(0)}")
    assert hits == [], f"Found hardcoded personal paths in OSS tree: {hits}"
