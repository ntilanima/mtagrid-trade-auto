"""peak equity for the drawdown readout

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-02 11:45:00.000000+00:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0004'
down_revision: Union[str, None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('broker_daily_state', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'peak_equity', sa.Float(), nullable=False, server_default='0'
            )
        )


def downgrade() -> None:
    with op.batch_alter_table('broker_daily_state', schema=None) as batch_op:
        batch_op.drop_column('peak_equity')
