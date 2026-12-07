# scripts/backfill_grade_rows.py
"""回填 academic_grade 的行语义列并清理重复行。

默认只读（dry-run）：扫描、抽取、按 (student_id, raw_hash) 找出重复，打印对账报告。
--execute 才写库，且必须再给 --yes。

本脚本不负责添加列或改约束。上线顺序：
    1) alembic upgrade b7c8d9e0f1a2                  # 只加列
    2) python scripts/backfill_grade_rows.py --execute --yes   # 去重 + 回填
    3) alembic upgrade c8d9e0f1a2b3                  # 建唯一约束
空库（无历史重复）可直接 alembic upgrade head。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def _load_dotenv_if_exists(dotenv_path: Path) -> None:
    """Minimal .env loader (no dependency); does NOT overwrite existing env vars."""
    if not dotenv_path.exists():
        return

    for line in dotenv_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


def _ensure_env_or_exit(required_keys: list[str]) -> None:
    missing = [k for k in required_keys if not os.getenv(k)]
    if missing:
        print("[ERROR] Missing required environment variables:")
        for k in missing:
            print(f"  - {k}")
        print("\nFix options:")
        print("  1) Create/Update .env at repo root with these keys")
        print("  2) Export them in your shell environment")
        print("  3) Pass DATABASE_URL/OPENWEATHER_API_KEY via env before running\n")
        sys.exit(1)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Backfill academic_grade row columns and dedupe by (student_id, raw_hash)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="read-only scan and report (default)")
    mode.add_argument("--execute", action="store_true", help="write backfilled values and delete duplicates")
    parser.add_argument("--yes", action="store_true", help="required together with --execute")
    return parser.parse_args()


async def _run(*, execute: bool) -> None:
    from sqlalchemy import delete, select, update  # noqa: E402

    from app.db.session import AsyncSessionLocal, engine  # noqa: E402
    from app.models.academic_models import AcademicGrade  # noqa: E402
    from app.repositories.academic_repo import AcademicRepo  # noqa: E402
    from app.services.grade_aggregation import aggregate_grades  # noqa: E402

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(AcademicGrade).order_by(
                AcademicGrade.student_id,
                AcademicGrade.raw_hash,
                AcademicGrade.fetched_at,
            )
        )
        records = list(result.scalars().all())

        kept: dict[tuple[str, str], AcademicGrade] = {}
        kept_fields: dict[tuple[str, str], dict[str, Any]] = {}
        unparseable_scores = 0

        for record in records:
            raw = record.raw_json if isinstance(record.raw_json, dict) else {}
            fields = AcademicRepo._extract_grade_fields(raw)
            if fields["score"] is not None and fields["score_value"] is None:
                unparseable_scores += 1

            key = (record.student_id, record.raw_hash)
            current = kept.get(key)
            if current is None or record.fetched_at > current.fetched_at:
                kept[key] = record
                kept_fields[key] = fields

        kept_ids = {record.id for record in kept.values()}
        duplicate_ids = [record.id for record in records if record.id not in kept_ids]

        print(f"[{'EXECUTE' if execute else 'DRY-RUN'}] academic_grade row backfill")
        print(f"total rows: {len(records)}")
        print(f"duplicate rows to delete by (student_id, raw_hash): {len(duplicate_ids)}")
        print(f"rows whose score cannot be parsed (score_value NULL): {unparseable_scores}")

        by_student: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for key, record in kept.items():
            raw = record.raw_json if isinstance(record.raw_json, dict) else {}
            by_student[key[0]].append(raw)

        print("per student (computed from backfilled rows with caliber=max):")
        for student_id in sorted(by_student):
            stats = aggregate_grades(by_student[student_id], caliber="max")["stats"]
            print(
                f"  {student_id}  totalCredits={stats['totalCredits']}"
                f"  gpa={stats['gpa']}  averageScore={stats['averageScore']}"
            )

        if not execute:
            print("nothing written; use --execute --yes to apply.")
            await engine.dispose()
            return

        if duplicate_ids:
            await db.execute(delete(AcademicGrade).where(AcademicGrade.id.in_(duplicate_ids)))

        for key, record in kept.items():
            await db.execute(
                update(AcademicGrade)
                .where(AcademicGrade.id == record.id)
                .values(**kept_fields[key])
            )

        await db.commit()
        await engine.dispose()
        print(f"updated: {len(kept)} rows; deleted duplicates: {len(duplicate_ids)} rows.")


async def main() -> None:
    script_path = Path(__file__).resolve()
    repo_root = script_path.parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    _load_dotenv_if_exists(repo_root / ".env")
    args = _parse_args()

    if args.execute and not args.yes:
        print("[ERROR] --execute requires --yes.")
        sys.exit(2)

    _ensure_env_or_exit(["DATABASE_URL", "OPENWEATHER_API_KEY"])
    await _run(execute=args.execute)


if __name__ == "__main__":
    asyncio.run(main())
