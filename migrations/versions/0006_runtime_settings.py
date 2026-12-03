"""runtime settings and settings audit

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-03 09:10:00.000000+00:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0006'
down_revision: Union[str, None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'app_settings',
        sa.Column('key', sa.String(length=64), nullable=False),
        sa.Column('value', sa.JSON(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_by', sa.String(length=64), nullable=False, server_default='system'),
        sa.PrimaryKeyConstraint('key'),
    )
    op.create_table(
        'settings_audit',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('setting', sa.String(length=96), nullable=False),
        sa.Column('old_value', sa.JSON(), nullable=True),
        sa.Column('new_value', sa.JSON(), nullable=True),
        sa.Column('actor', sa.String(length=64), nullable=False, server_default='operator'),
        sa.Column('source', sa.String(length=32), nullable=False, server_default='api'),
        sa.Column('validation', sa.String(length=16), nullable=False, server_default='ok'),
        sa.Column('detail', sa.String(length=240), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('settings_audit', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_settings_audit_setting'), ['setting'], unique=False)
        batch_op.create_index('ix_settings_audit_created', ['created_at'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('settings_audit', schema=None) as batch_op:
        batch_op.drop_index('ix_settings_audit_created')
        batch_op.drop_index(batch_op.f('ix_settings_audit_setting'))
    op.drop_table('settings_audit')
    op.drop_table('app_settings')
