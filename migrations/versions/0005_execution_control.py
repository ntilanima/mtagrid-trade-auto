"""durable execution control (kill switch + daily counter)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-03 04:00:00.000000+00:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0005'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'execution_control',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('scope', sa.String(length=32), nullable=False),
        sa.Column('halted', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('halt_reason', sa.String(length=200), nullable=False, server_default=''),
        sa.Column('halted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('trades_today', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('day', sa.Date(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('scope', name='uq_execution_control_scope'),
    )
    with op.batch_alter_table('execution_control', schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f('ix_execution_control_scope'), ['scope'], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table('execution_control', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_execution_control_scope'))
    op.drop_table('execution_control')
