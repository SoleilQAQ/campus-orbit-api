"""grade row unique constraint

Revision ID: c8d9e0f1a2b3
Revises: b7c8d9e0f1a2
Create Date: 2026-12-07 00:00:01.000000

必须先在 b7c8d9e0f1a2 上跑过去重，再执行本版，否则旧重复行会让建约束失败：
    1) alembic upgrade b7c8d9e0f1a2
    2) python scripts/backfill_grade_rows.py --execute --yes
    3) alembic upgrade c8d9e0f1a2b3
空库（无历史重复）可直接 alembic upgrade head。
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c8d9e0f1a2b3'
down_revision: Union[str, None] = 'b7c8d9e0f1a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD_CONSTRAINT = "uq_academic_grade_student_semester_hash"
_NEW_CONSTRAINT = "uq_academic_grade_student_raw_hash"


def upgrade() -> None:
    op.drop_constraint(_OLD_CONSTRAINT, 'academic_grade', type_='unique')
    op.create_unique_constraint(_NEW_CONSTRAINT, 'academic_grade', ['student_id', 'raw_hash'])


def downgrade() -> None:
    # 结构可回滚；数据不可逆：为满足新唯一键而删掉的重复行不会还原。
    op.drop_constraint(_NEW_CONSTRAINT, 'academic_grade', type_='unique')
    op.create_unique_constraint(
        _OLD_CONSTRAINT,
        'academic_grade',
        ['student_id', 'semester', 'raw_hash'],
    )
