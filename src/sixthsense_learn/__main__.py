"""Command-line interface for the SixthSense local lesson store."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import LessonStore, seed_builtin_lessons


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sixthsense_learn", description="SixthSense 自学习经验库")
    parser.add_argument("--db", default=None, help="SQLite 数据库路径（默认 ~/.sixthsense/lessons.db）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("seed", help="植入 4 条内置经验（幂等）")
    sub.add_parser("list", help="列出全部经验")

    search = sub.add_parser("search", help="按关键词检索经验")
    search.add_argument("query", nargs="*", help="检索关键词")
    search.add_argument("--app", default=None)
    search.add_argument("--task-type", default=None)
    search.add_argument("--outcome", default=None)
    search.add_argument("--limit", type=int, default=8)

    record = sub.add_parser("record", help="写入或合并一条经验")
    record.add_argument("extra", nargs="*", help="可选：app task_type outcome summary 或 JSON")
    record.add_argument("--app", default=None)
    record.add_argument("--task-type", default=None)
    record.add_argument("--outcome", default=None)
    record.add_argument("--summary", default=None)
    record.add_argument("--steps", nargs="*", default=None)
    record.add_argument("--pitfall", default=None)
    record.add_argument("--tags", nargs="*", default=None)
    record.add_argument("--confidence", type=float, default=None)

    sub.add_parser("export", help="导出 Markdown")
    return parser


def _record_payload(args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    extra = list(args.extra or [])
    if extra:
        if len(extra) == 1 and extra[0].lstrip().startswith("{"):
            try:
                loaded = json.loads(extra[0])
            except json.JSONDecodeError as exc:
                parser.error(f"invalid JSON payload: {exc}")
            if not isinstance(loaded, dict):
                parser.error("JSON payload must be an object")
            payload.update(loaded)
        elif len(extra) >= 4:
            payload.update({
                "app": extra[0], "task_type": extra[1], "outcome": extra[2], "summary": extra[3],
                "steps": extra[4:],
            })
        else:
            parser.error("record expects --app/--task-type/--outcome/--summary or 4+ positional fields")
    for key in ("app", "task_type", "outcome", "summary", "pitfall", "confidence"):
        value = getattr(args, key)
        if value is not None:
            payload[key] = value
    if args.steps is not None:
        payload["steps"] = list(args.steps)
    if args.tags is not None:
        payload["tags"] = list(args.tags)
    missing = [key for key in ("app", "task_type", "outcome", "summary") if not payload.get(key)]
    if missing:
        parser.error(f"record requires: {', '.join(missing)}")
    return payload


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = _build_parser()
    args = parser.parse_args(argv)
    store = LessonStore(args.db)
    if args.command == "seed":
        count = seed_builtin_lessons(store)
        print(f"seeded {count} builtin lessons -> {store.db_path}")
    elif args.command == "list":
        lessons = store.list_all()
        if not lessons:
            print("(no lessons)")
        for lesson in lessons:
            print(f"[{lesson.id}] {lesson.outcome} | {lesson.app}/{lesson.task_type} | {lesson.summary}")
    elif args.command == "search":
        lessons = store.search(
            " ".join(args.query), app=args.app, task_type=args.task_type,
            outcome=args.outcome, limit=args.limit,
        )
        if not lessons:
            print("(no matches)")
        for lesson in lessons:
            print(f"[{lesson.id}] {lesson.outcome} | {lesson.app}/{lesson.task_type} | {lesson.summary}")
    elif args.command == "record":
        lesson = store.record(_record_payload(args, parser))
        print(f"recorded lesson id={lesson.id} use_count={lesson.use_count} summary={lesson.summary}")
    elif args.command == "export":
        print(store.export_markdown(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())