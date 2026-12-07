"""grade row semantics

Revision ID: b7c8d9e0f1a2
Revises: d1a2b3c4d5e6
Create Date: 2026-12-07 00:00:00.000000

本版只加列，不改约束，避免旧库里 (student_id, raw_hash) 已有重复时建约束失败。
上线顺序：
    1) alembic upgrade b7c8d9e0f1a2
    2) python scripts/backfill_grade_rows.py --execute --yes   # 按 (student_id, raw_hash) 去重
    3) alembic upgrade c8d9e0f1a2b3                            # 建唯一约束
空库（无历史重复）可直接 alembic upgrade head。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7c8d9e0f1a2'
down_revision: Union[str, None] = 'd1a2b3c4d5e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('academic_grade', sa.Column('row_semester', sa.String(length=32), nullable=True))
    op.add_column('academic_grade', sa.Column('makeup_semester', sa.String(length=32), nullable=True))
    op.add_column('academic_grade', sa.Column('attempt_type', sa.String(length=16), nullable=True))
    op.add_column('academic_grade', sa.Column('grade_flag', sa.String(length=32), nullable=True))
    op.add_column('academic_grade', sa.Column('score_value', sa.Numeric(precision=6, scale=2), nullable=True))
    op.add_column('academic_grade', sa.Column('gpa_value', sa.Numeric(precision=4, scale=2), nullable=True))


def downgrade() -> None:
    # 只回滚列结构；回填进去的新列值不保留。
    op.drop_column('academic_grade', 'gpa_value')
    op.drop_column('academic_grade', 'score_value')
    op.drop_column('academic_grade', 'grade_flag')
    op.drop_column('academic_grade', 'attempt_type')
    op.drop_column('academic_grade', 'makeup_semester')
    op.drop_column('academic_grade', 'row_semester')
