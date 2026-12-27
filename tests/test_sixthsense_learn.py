"""Tests for M3-01 SixthSense local self-learning lesson store."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from sixthsense_learn import (
    BUILTIN_LESSONS,
    Lesson,
    LessonStore,
    default_db_path,
    seed_builtin_lessons,
)

ROOT = Path(__file__).resolve().parents[1]


def _payload(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "app": "davinci_resolve",
        "task_type": "export",
        "outcome": "success",
        "summary": "MP4 导出经验",
        "steps": ["step one"],
        "pitfall": "pitfall one",
        "tags": ["davinci", "export"],
        "confidence": 0.7,
    }
    data.update(overrides)
    return data


def test_default_path_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIXTHSENSE_LESSONS_DB", raising=False)
    assert default_db_path().name == "lessons.db"
    target = tmp_path / "custom" / "lessons.db"
    monkeypatch.setenv("SIXTHSENSE_LESSONS_DB", str(target))
    assert default_db_path() == target
    store = LessonStore()
    assert store.db_path == target and target.is_file()


def test_record_list_get_delete_and_wal(tmp_path: Path) -> None:
    db = tmp_path / "nested" / "learn.db"
    store = LessonStore(db)
    assert db.is_file()
    assert store.list_all() == []

    lesson = store.record(_payload())
    assert lesson.id is not None and lesson.use_count == 0
    assert lesson.created_at and lesson.updated_at
    loaded = store.list_all()
    assert [item.id for item in loaded] == [lesson.id]
    assert loaded[0].model_dump() == lesson.model_dump()

    conn = sqlite3.connect(db)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()

    assert store.delete(lesson.id) is True
    assert store.delete(lesson.id) is False
    assert store.list_all() == []


def test_record_deduplicates_key_and_merges_fields(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "learn.db")
    first = store.record(
        _payload(
            app="DaVinci_Resolve", task_type="Export", summary="  MP4 Export Bug  ",
            steps=["old"], pitfall="old pit", tags=["old"], confidence=0.4,
        )
    )
    second = store.record(
        {
            "app": "davinci_resolve", "task_type": "export", "outcome": "gotcha",
            "summary": "mp4 export bug", "steps": ["new 1", "new 2"],
            "pitfall": "new pit", "tags": ["new", "fresh"], "confidence": 0.92,
        }
    )
    assert second.id == first.id
    assert len(store.list_all()) == 1
    assert second.outcome == "gotcha"
    assert second.steps == ["new 1", "new 2"]
    assert second.pitfall == "new pit"
    assert second.tags == ["new", "fresh"]
    assert second.confidence == pytest.approx(0.92)
    assert second.use_count == 1
    assert second.created_at == first.created_at
    assert second.updated_at >= first.updated_at


def test_search_scoring_filters_limit_and_mark_used(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "learn.db")
    summary_hit = store.record(_payload(
        app="app_a", task_type="edit", summary="alpha keyword in summary", tags=["other"],
    ))
    tag_hit = store.record(_payload(
        app="app_b", task_type="edit", summary="another lesson", tags=["alpha", "keyword"],
    ))
    app_hit = store.record(_payload(
        app="alpha_tool", task_type="render", outcome="failure", summary="unrelated", tags=[],
    ))
    no_hit = store.record(_payload(
        app="other", task_type="edit", summary="nothing relevant", tags=["misc"],
    ))

    results = store.search("alpha keyword", limit=10)
    assert results and results[0].id == summary_hit.id
    assert {item.id for item in results} >= {summary_hit.id, tag_hit.id}
    assert no_hit.id not in {item.id for item in results}

    app_results = store.search("", app="app_a", limit=10)
    assert [item.id for item in app_results] == [summary_hit.id]
    type_results = store.search("", task_type="render", limit=10)
    assert type_results[0].id == app_hit.id
    failure_results = store.search("", outcome="failure", limit=10)
    assert [item.id for item in failure_results] == [app_hit.id]
    assert store.search("zzz_definitely_missing_zzz") == []
    assert len(store.search("", limit=2)) == 2

    used = store.mark_used(summary_hit.id)
    assert used.use_count == 1
    assert store.mark_used(summary_hit.id).use_count == 2
    assert next(item for item in store.list_all() if item.id == summary_hit.id).use_count == 2
    with pytest.raises(KeyError):
        store.mark_used(99999)


def test_seed_builtin_lessons_idempotent_and_export_markdown(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "learn.db")
    assert len(BUILTIN_LESSONS) == 4
    assert seed_builtin_lessons(store) == 4
    first = store.list_all()
    assert len(first) == 4
    assert all(item.outcome == "gotcha" for item in first)
    assert all(item.use_count == 0 for item in first)
    assert seed_builtin_lessons(store) == 4
    second = store.list_all()
    assert [item.id for item in second] == [item.id for item in first]
    assert all(item.use_count == 0 for item in second)

    assert len(store.search("H.265")) >= 1
    assert len(store.search("Lua")) >= 1
    assert len(store.search(app="davinci_resolve")) == 3
    assert len(store.search("qtrle argb")) >= 1

    md = store.export_markdown()
    assert "# SixthSense Lessons" in md and "Total: 4" in md
    for lesson in second:
        assert lesson.summary in md
    assert "Pitfall:" in md and "Steps:" in md and "Tags:" in md


def test_validation_strict_and_corrupt_or_missing_db_recovery(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Lesson(app="x", task_type="y", outcome="success", summary="z", unknown=True)
    with pytest.raises(ValidationError):
        Lesson(app="x", task_type="y", outcome="success", summary="z", confidence=1.5)
    with pytest.raises(ValidationError):
        Lesson(app="x", task_type="y", outcome="bogus", summary="z")  # type: ignore[arg-type]

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is definitely not a sqlite database")
    store = LessonStore(corrupt)
    assert store.list_all() == []
    assert store.record(_payload(app="recovered", task_type="db", summary="works")).id is not None
    backups = list(tmp_path.glob("corrupt.db.corrupt-*"))
    assert backups, "corrupt database should be quarantined rather than crashing"


def _run_cli(db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-m", "sixthsense_learn", "--db", str(db), *args],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )


def test_cli_seed_list_search_record_export(tmp_path: Path) -> None:
    db = tmp_path / "cli.db"
    seeded = _run_cli(db, "seed")
    assert seeded.returncode == 0, seeded.stderr
    assert "seeded 4 builtin lessons" in seeded.stdout

    listed = _run_cli(db, "list")
    assert listed.returncode == 0 and listed.stdout.count("\n") >= 4
    assert "H.265" in listed.stdout

    searched = _run_cli(db, "search", "Resolve", "Lua")
    assert searched.returncode == 0 and "Lua" in searched.stdout

    recorded = _run_cli(
        db, "record", "--app", "ffmpeg", "--task-type", "encoding", "--outcome", "success",
        "--summary", "CLI 记录测试", "--steps", "one", "two", "--pitfall", "none",
        "--tags", "cli", "test", "--confidence", "0.88",
    )
    assert recorded.returncode == 0, recorded.stderr
    assert "recorded lesson id=" in recorded.stdout

    positional = _run_cli(db, "record", "cli_app", "general", "success", "位置参数记录", "s1", "s2")
    assert positional.returncode == 0, positional.stderr

    exported = _run_cli(db, "export")
    assert exported.returncode == 0, exported.stderr
    assert "CLI 记录测试" in exported.stdout and "位置参数记录" in exported.stdout

    missing_payload = _run_cli(db, "record", "only-one")
    assert missing_payload.returncode != 0