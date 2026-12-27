"""Local SQLite-backed lesson store for SixthSense self-learning."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .models import Lesson, LessonOutcome, utc_now

BUILTIN_LESSONS: tuple[dict[str, Any], ...] = (
    {
        "app": "davinci_resolve",
        "task_type": "export",
        "outcome": "gotcha",
        "summary": "DaVinci Resolve 切换 MP4 会重置 H.264，必须重选 H.265 Main",
        "steps": [
            "在 Deliver 页面把编码从 H.264 手动改为 H.265 Main",
            "切换容器或导出预设后复核编码设置，避免被重置",
        ],
        "pitfall": "选择 MP4 容器后 Resolve 默认重置为 H.264，导致体积与画质目标失效",
        "tags": ["davinci", "resolve", "mp4", "h.265", "h264", "export"],
        "confidence": 0.95,
    },
    {
        "app": "davinci_resolve",
        "task_type": "compositing",
        "outcome": "gotcha",
        "summary": "2560x120 裁切叠加受限于 Y ±5760，必须离线补齐 2560x1440 qtrle argb",
        "steps": [
            "用 ffmpeg 离线补齐为 2560x1440 qtrle argb 素材",
            "将补齐后的素材作为叠加层导入 Resolve，避开超长 Y 坐标限制",
        ],
        "pitfall": "2560x120 裁切叠加的 Y 范围受 ±5760 限制，超出后会失效或被截断",
        "tags": ["davinci", "resolve", "overlay", "crop", "qtrle", "2560x1440"],
        "confidence": 0.95,
    },
    {
        "app": "davinci_resolve",
        "task_type": "timeline",
        "outcome": "gotcha",
        "summary": "长片禁用每帧 Lua 表达式，改用静态 PNG + 2 关键帧或预渲染叠加",
        "steps": [
            "将每帧 Lua 表达式替换为静态 PNG 或预渲染叠加素材",
            "仅在叠加层首尾设置 2 个关键帧控制动画",
        ],
        "pitfall": "长片逐帧执行 Lua 表达式会使提交内存暴涨到约 80GB 并崩溃",
        "tags": ["davinci", "resolve", "lua", "timeline", "memory", "overlay"],
        "confidence": 0.95,
    },
    {
        "app": "ffmpeg",
        "task_type": "encoding",
        "outcome": "gotcha",
        "summary": "FFmpeg H.265 Rate Control 质量模式对爆闪演唱会动态分配码率，控体积应使用受限 VBR",
        "steps": [
            "改用受限 VBR 并设置明确的码率上限",
            "对比静场与爆闪片段码率，确认平均体积符合预算",
        ],
        "pitfall": "Rate Control: 质量模式会因爆闪画面动态拉高码率，均值远高于静场片段",
        "tags": ["ffmpeg", "h.265", "rate-control", "vbr", "concert", "encoding"],
        "confidence": 0.95,
    },
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app TEXT NOT NULL,
    task_type TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('success', 'failure', 'gotcha')),
    summary TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    pitfall TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    confidence REAL NOT NULL,
    use_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    dedup_key TEXT NOT NULL UNIQUE
)
"""


def default_db_path() -> Path:
    override = os.environ.get("SIXTHSENSE_LESSONS_DB", "").strip()
    if override:
        return Path(override).expanduser()
    return (Path.home() / ".sixthsense" / "lessons.db").expanduser()


def _text_key(value: str) -> str:
    return " ".join(value.strip().lower().replace("_", " ").replace("-", " ").split())


def _dedup_key(app: str, task_type: str, summary: str) -> str:
    return "\x1f".join((app.strip().lower(), task_type.strip().lower(), summary.strip().lower()))


def _dump_list(items: list[str]) -> str:
    return json.dumps(items, ensure_ascii=False)


def _load_list(raw: str) -> list[str]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(x) for x in value] if isinstance(value, list) else []


def _row_to_lesson(row: sqlite3.Row) -> Lesson:
    return Lesson(
        id=int(row["id"]),
        app=str(row["app"]),
        task_type=str(row["task_type"]),
        outcome=str(row["outcome"]),  # type: ignore[arg-type]
        summary=str(row["summary"]),
        steps=_load_list(row["steps_json"]),
        pitfall=str(row["pitfall"]),
        tags=_load_list(row["tags_json"]),
        confidence=float(row["confidence"]),
        use_count=int(row["use_count"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _query_score(lesson: Lesson, query: str) -> float:
    phrase = " ".join(query.lower().split())
    if not phrase:
        return lesson.confidence * 2.0 + min(lesson.use_count, 20) * 0.25
    summary = lesson.summary.lower()
    pitfall = lesson.pitfall.lower()
    steps = "\n".join(lesson.steps).lower()
    app = _text_key(lesson.app)
    task_type = _text_key(lesson.task_type)
    tags = [tag.lower() for tag in lesson.tags]
    tokens = [part for part in re.split(r"[\s,;，；/|]+", phrase) if part]
    score = 0.0
    if phrase in summary:
        score += 5.0
    if phrase in pitfall:
        score += 2.0
    if phrase in steps:
        score += 1.0
    if phrase in app:
        score += 1.5
    if phrase in task_type:
        score += 1.0
    if any(phrase in tag for tag in tags):
        score += 3.0
    for token in tokens:
        if token in summary:
            score += 3.0
        if token in pitfall:
            score += 1.5
        if token in steps:
            score += 0.8
        if token in app:
            score += 1.5
        if token in task_type:
            score += 1.0
        if any(token in tag for tag in tags):
            score += 2.0
    return score


class LessonStore:
    """Small local SQLite lesson store with WAL and deduplicating upserts."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        path = Path(db_path).expanduser() if db_path is not None else default_db_path()
        if path.exists() and path.is_dir():
            raise ValueError(f"lessons db path is a directory: {path}")
        self.db_path = path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            yield conn
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def _quarantine_corrupt_db(self) -> None:
        backup = self.db_path.with_name(f"{self.db_path.name}.corrupt-{time.time_ns()}")
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(self.db_path) + suffix)
            if src.exists():
                src.replace(Path(str(backup) + suffix))

    def _init_schema(self) -> None:
        for attempt in range(2):
            try:
                with self._connect() as conn:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute(_SCHEMA)
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_lessons_app ON lessons(app)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_lessons_task ON lessons(task_type)")
                return
            except sqlite3.DatabaseError:
                if attempt == 0 and self.db_path.exists() and self.db_path.is_file():
                    self._quarantine_corrupt_db()
                    continue
                raise

    def close(self) -> None:
        """Connections are per-operation; kept for API symmetry."""
        return None

    def record(self, lesson_or_fields: Lesson | Mapping[str, Any], **overrides: Any) -> Lesson:
        if isinstance(lesson_or_fields, Lesson):
            payload = lesson_or_fields.model_dump()
        elif isinstance(lesson_or_fields, Mapping):
            payload = dict(lesson_or_fields)
        else:
            raise TypeError("record expects a Lesson or a mapping of lesson fields")
        if overrides:
            payload.update(overrides)
        lesson = Lesson.model_validate(payload)
        app = lesson.app.strip()
        task_type = lesson.task_type.strip()
        summary = lesson.summary.strip()
        if not app or not task_type or not summary:
            raise ValueError("app, task_type and summary must not be blank")
        steps = [str(step).strip() for step in lesson.steps if str(step).strip()]
        pitfall = lesson.pitfall.strip()
        tags = list(dict.fromkeys(str(tag).strip() for tag in lesson.tags if str(tag).strip()))
        now = utc_now()
        key = _dedup_key(app, task_type, summary)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM lessons WHERE dedup_key = ?", (key,)).fetchone()
            if row is not None:
                use_count = int(row["use_count"]) + 1
                conn.execute(
                    "UPDATE lessons SET outcome = ?, steps_json = ?, pitfall = ?, tags_json = ?, "
                    "confidence = ?, use_count = ?, updated_at = ? WHERE id = ?",
                    (lesson.outcome, _dump_list(steps), pitfall, _dump_list(tags),
                     float(lesson.confidence), use_count, now, int(row["id"])),
                )
                merged = conn.execute("SELECT * FROM lessons WHERE id = ?", (int(row["id"]),)).fetchone()
                return _row_to_lesson(merged)
            cur = conn.execute(
                "INSERT INTO lessons (app, task_type, outcome, summary, steps_json, pitfall, tags_json, "
                "confidence, use_count, created_at, updated_at, dedup_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (app, task_type, lesson.outcome, summary, _dump_list(steps), pitfall, _dump_list(tags),
                 float(lesson.confidence), 0, now, now, key),
            )
            created = conn.execute("SELECT * FROM lessons WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            return _row_to_lesson(created)

    def search(
        self,
        query: str = "",
        app: str | None = None,
        task_type: str | None = None,
        outcome: LessonOutcome | str | None = None,
        limit: int = 8,
    ) -> list[Lesson]:
        if limit <= 0:
            return []
        app_key = _text_key(app) if app else ""
        type_key = _text_key(task_type) if task_type else ""
        outcome_key = outcome.strip().lower() if isinstance(outcome, str) else None
        query_text = query.strip() if isinstance(query, str) else str(query).strip()
        scored: list[tuple[float, Lesson]] = []
        for lesson in self.list_all():
            if app_key and app_key not in _text_key(lesson.app):
                continue
            if type_key and type_key not in _text_key(lesson.task_type):
                continue
            if outcome_key and lesson.outcome != outcome_key:
                continue
            score = _query_score(lesson, query_text)
            if query_text and score <= 0:
                continue
            scored.append((score, lesson))
        scored.sort(key=lambda item: (-item[0], -item[1].use_count, -item[1].confidence, item[1].id or 0))
        return [lesson for _, lesson in scored[: int(limit)]]

    def mark_used(self, lesson_id: int) -> Lesson:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE lessons SET use_count = use_count + 1, updated_at = ? WHERE id = ?",
                (utc_now(), int(lesson_id)),
            )
            if cur.rowcount == 0:
                raise KeyError(f"lesson id {lesson_id} not found")
            row = conn.execute("SELECT * FROM lessons WHERE id = ?", (int(lesson_id),)).fetchone()
            return _row_to_lesson(row)

    def delete(self, lesson_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM lessons WHERE id = ?", (int(lesson_id),))
            return cur.rowcount > 0

    def list_all(self) -> list[Lesson]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM lessons ORDER BY id ASC").fetchall()
            return [_row_to_lesson(row) for row in rows]

    def export_markdown(self) -> str:
        lessons = self.list_all()
        lines = ["# SixthSense Lessons", "", f"Total: {len(lessons)}", ""]
        for lesson in lessons:
            lines.append(f"## [{lesson.id}] {lesson.summary}")
            lines.append(
                f"- App: {lesson.app} | Task: {lesson.task_type} | Outcome: {lesson.outcome} | "
                f"Confidence: {lesson.confidence:.2f} | Used: {lesson.use_count}"
            )
            if lesson.pitfall:
                lines.append(f"- Pitfall: {lesson.pitfall}")
            if lesson.tags:
                lines.append(f"- Tags: {', '.join(lesson.tags)}")
            if lesson.steps:
                lines.append("- Steps:")
                lines.extend(f"  {i}. {step}" for i, step in enumerate(lesson.steps, 1))
            lines.append(f"- Updated: {lesson.updated_at}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"


def seed_builtin_lessons(store: LessonStore) -> int:
    """Idempotently insert the four curated built-in lessons."""
    existing = {_dedup_key(item.app, item.task_type, item.summary) for item in store.list_all()}
    for payload in BUILTIN_LESSONS:
        key = _dedup_key(payload["app"], payload["task_type"], payload["summary"])
        if key not in existing:
            store.record(payload)
            existing.add(key)
    return len(BUILTIN_LESSONS)