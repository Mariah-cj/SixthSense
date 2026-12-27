"""Shared pytest setup for SixthSense v2 (isolates live home state per test)."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_home_state(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Ensure tests default to temporary state/lessons dirs instead of ~/.sixthsense."""
    monkeypatch.setenv("SIXTHSENSE_STATE_DIR", str(tmp_path_factory.mktemp("ss_state")))
    monkeypatch.setenv("SIXTHSENSE_LESSONS_DB", str(tmp_path_factory.mktemp("ss_learn") / "lessons.db"))
