"""position tracking and daily state

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02 11:20:00.000000+00:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0003'
down_revision: Union[str, None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'tracked_positions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('broker', sa.String(length=16), nullable=False),
        sa.Column('position_id', sa.String(length=32), nullable=False),
        sa.Column('symbol', sa.String(length=16), nullable=False),
        sa.Column('side', sa.String(length=8), nullable=False),
        sa.Column('volume_initial', sa.Float(), nullable=False),
        sa.Column('volume_open', sa.Float(), nullable=False),
        sa.Column('entry_price', sa.Float(), nullable=False),
        sa.Column('stop_price', sa.Float(), nullable=True),
        sa.Column('target_price', sa.Float(), nullable=True),
        sa.Column('opened_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('closed_volume', sa.Float(), nullable=False),
        sa.Column('exit_price', sa.Float(), nullable=True),
        sa.Column('realised_pnl', sa.Float(), nullable=True),
        sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('broker', 'position_id', name='uq_tracked_position'),
    )
    with op.batch_alter_table('tracked_positions', schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f('ix_tracked_positions_broker'), ['broker'], unique=False
        )
        batch_op.create_index(
            batch_op.f('ix_tracked_positions_position_id'),
            ['position_id'],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f('ix_tracked_positions_symbol'), ['symbol'], unique=False
        )
        batch_op.create_index(
            'ix_tracked_open', ['broker', 'status'], unique=False
        )

    op.create_table(
        'broker_daily_state',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('broker', sa.String(length=16), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('opening_balance', sa.Float(), nullable=False),
        sa.Column('opening_equity', sa.Float(), nullable=False),
        sa.Column('realised_pnl', sa.Float(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('broker', 'day', name='uq_broker_daily'),
    )
    with op.batch_alter_table('broker_daily_state', schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f('ix_broker_daily_state_broker'), ['broker'], unique=False
        )
        batch_op.create_index(
            batch_op.f('ix_broker_daily_state_day'), ['day'], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table('broker_daily_state', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_broker_daily_state_day'))
        batch_op.drop_index(batch_op.f('ix_broker_daily_state_broker'))
    op.drop_table('broker_daily_state')

    with op.batch_alter_table('tracked_positions', schema=None) as batch_op:
        batch_op.drop_index('ix_tracked_open')
        batch_op.drop_index(batch_op.f('ix_tracked_positions_symbol'))
        batch_op.drop_index(batch_op.f('ix_tracked_positions_position_id'))
        batch_op.drop_index(batch_op.f('ix_tracked_positions_broker'))
    op.drop_table('tracked_positions')
