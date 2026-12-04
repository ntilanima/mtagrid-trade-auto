"""broker equity snapshots

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-04 08:05:00.000000+00:00

A broker equity curve cannot be derived from closed trades: deposits,
withdrawals and deals placed in the terminal move the balance without leaving a
row in ``execution_records``. So equity is recorded as it is observed, one row
per reconciliation, and the console charts readings rather than a reconstruction.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0009'
down_revision: Union[str, None] = '0008'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'broker_equity_snapshots',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('broker', sa.String(length=16), nullable=False),
        sa.Column('environment', sa.String(length=8), nullable=False),
        sa.Column('captured_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('balance', sa.Float(), nullable=False),
        sa.Column('equity', sa.Float(), nullable=False),
        sa.Column('margin_used', sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_broker_equity_snapshots_broker',
        'broker_equity_snapshots',
        ['broker'],
    )
    op.create_index(
        'ix_broker_equity_snapshots_captured_at',
        'broker_equity_snapshots',
        ['captured_at'],
    )
    op.create_index(
        'ix_broker_equity_lookup',
        'broker_equity_snapshots',
        ['broker', 'environment', 'captured_at'],
    )


def downgrade() -> None:
    op.drop_index('ix_broker_equity_lookup', table_name='broker_equity_snapshots')
    op.drop_index(
        'ix_broker_equity_snapshots_captured_at', table_name='broker_equity_snapshots'
    )
    op.drop_index('ix_broker_equity_snapshots_broker', table_name='broker_equity_snapshots')
    op.drop_table('broker_equity_snapshots')
