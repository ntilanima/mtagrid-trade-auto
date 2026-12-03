"""execution records

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02 09:10:00.000000+00:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0002'
down_revision: Union[str, None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'execution_records',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('client_order_id', sa.String(length=64), nullable=False),
        sa.Column('broker', sa.String(length=16), nullable=False),
        sa.Column('signal_id', sa.String(length=64), nullable=False),
        sa.Column('symbol', sa.String(length=16), nullable=False),
        sa.Column('side', sa.String(length=8), nullable=False),
        sa.Column('order_type', sa.String(length=8), nullable=False),
        sa.Column('volume', sa.Float(), nullable=False),
        sa.Column('stop_price', sa.Float(), nullable=False),
        sa.Column('target_price', sa.Float(), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('broker_order_id', sa.String(length=32), nullable=True),
        sa.Column('filled_volume', sa.Float(), nullable=False),
        sa.Column('average_price', sa.Float(), nullable=True),
        sa.Column('code', sa.String(length=32), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('mode', sa.String(length=8), nullable=False),
        sa.Column('request', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('broker', 'client_order_id', name='uq_execution_order'),
    )
    with op.batch_alter_table('execution_records', schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f('ix_execution_records_client_order_id'),
            ['client_order_id'],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f('ix_execution_records_broker'), ['broker'], unique=False
        )
        batch_op.create_index(
            batch_op.f('ix_execution_records_symbol'), ['symbol'], unique=False
        )
        batch_op.create_index(
            batch_op.f('ix_execution_records_status'), ['status'], unique=False
        )
        batch_op.create_index(
            'ix_execution_lookup', ['broker', 'client_order_id'], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table('execution_records', schema=None) as batch_op:
        batch_op.drop_index('ix_execution_lookup')
        batch_op.drop_index(batch_op.f('ix_execution_records_status'))
        batch_op.drop_index(batch_op.f('ix_execution_records_symbol'))
        batch_op.drop_index(batch_op.f('ix_execution_records_broker'))
        batch_op.drop_index(batch_op.f('ix_execution_records_client_order_id'))
    op.drop_table('execution_records')
