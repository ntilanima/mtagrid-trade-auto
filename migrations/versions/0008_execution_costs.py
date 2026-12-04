"""realised commission, swap and profit on execution records

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-04 07:00:00.000000+00:00

Nullable on purpose. NULL means "the broker did not report it"; 0.0 would mean
"the broker charged nothing", and the console must be able to tell those apart.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0008'
down_revision: Union[str, None] = '0007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('execution_records', schema=None) as batch_op:
        batch_op.add_column(sa.Column('commission', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('swap', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('profit', sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('execution_records', schema=None) as batch_op:
        batch_op.drop_column('profit')
        batch_op.drop_column('swap')
        batch_op.drop_column('commission')
