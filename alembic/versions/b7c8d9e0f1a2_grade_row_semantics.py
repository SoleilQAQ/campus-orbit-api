"""grade row semantics

Revision ID: b7c8d9e0f1a2
Revises: d1a2b3c4d5e6
Create Date: 2026-12-07 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7c8d9e0f1a2'
down_revision: Union[str, None] = 'd1a2b3c4d5e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD_CONSTRAINT = "uq_academic_grade_student_semester_hash"
_NEW_CONSTRAINT = "uq_academic_grade_student_raw_hash"


def upgrade() -> None:
    op.add_column('academic_grade', sa.Column('row_semester', sa.String(length=32), nullable=True))
    op.add_column('academic_grade', sa.Column('makeup_semester', sa.String(length=32), nullable=True))
    op.add_column('academic_grade', sa.Column('attempt_type', sa.String(length=16), nullable=True))
    op.add_column('academic_grade', sa.Column('grade_flag', sa.String(length=32), nullable=True))
    op.add_column('academic_grade', sa.Column('score_value', sa.Numeric(precision=6, scale=2), nullable=True))
    op.add_column('academic_grade', sa.Column('gpa_value', sa.Numeric(precision=4, scale=2), nullable=True))
    op.drop_constraint(_OLD_CONSTRAINT, 'academic_grade', type_='unique')
    op.create_unique_constraint(_NEW_CONSTRAINT, 'academic_grade', ['student_id', 'raw_hash'])


def downgrade() -> None:
    # 结构可回滚；数据不可逆：升级后按 (student_id, raw_hash) 去重删掉的行不会还原，
    # 新列里回填的值也不会保留。
    op.drop_constraint(_NEW_CONSTRAINT, 'academic_grade', type_='unique')
    op.create_unique_constraint(
        _OLD_CONSTRAINT,
        'academic_grade',
        ['student_id', 'semester', 'raw_hash'],
    )
    op.drop_column('academic_grade', 'gpa_value')
    op.drop_column('academic_grade', 'score_value')
    op.drop_column('academic_grade', 'grade_flag')
    op.drop_column('academic_grade', 'attempt_type')
    op.drop_column('academic_grade', 'makeup_semester')
    op.drop_column('academic_grade', 'row_semester')
