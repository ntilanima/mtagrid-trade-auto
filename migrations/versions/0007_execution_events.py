"""execution lifecycle events

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-04 06:00:00.000000+00:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0007'
down_revision: Union[str, None] = '0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'execution_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('client_order_id', sa.String(length=64), nullable=False),
        sa.Column('broker', sa.String(length=16), nullable=False),
        sa.Column('stage', sa.String(length=20), nullable=False),
        sa.Column('outcome', sa.String(length=12), nullable=False, server_default='info'),
        sa.Column('symbol', sa.String(length=16), nullable=False, server_default=''),
        sa.Column('side', sa.String(length=8), nullable=False, server_default=''),
        sa.Column('code', sa.String(length=32), nullable=False, server_default=''),
        sa.Column('message', sa.Text(), nullable=False, server_default=''),
        sa.Column('detail', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('execution_events', schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f('ix_execution_events_client_order_id'),
            ['client_order_id'],
            unique=False,
        )
        batch_op.create_index(batch_op.f('ix_execution_events_broker'), ['broker'], unique=False)
        batch_op.create_index(batch_op.f('ix_execution_events_stage'), ['stage'], unique=False)
        batch_op.create_index('ix_execution_events_order', ['broker', 'client_order_id', 'id'])
        batch_op.create_index('ix_execution_events_created', ['created_at'])


def downgrade() -> None:
    with op.batch_alter_table('execution_events', schema=None) as batch_op:
        batch_op.drop_index('ix_execution_events_created')
        batch_op.drop_index('ix_execution_events_order')
        batch_op.drop_index(batch_op.f('ix_execution_events_stage'))
        batch_op.drop_index(batch_op.f('ix_execution_events_broker'))
        batch_op.drop_index(batch_op.f('ix_execution_events_client_order_id'))
    op.drop_table('execution_events')
