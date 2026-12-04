"""engine supervision fields

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-04 14:10:00.000000+00:00

M1 registered an engine; M4 supervises it.  These columns are the durable
control surface: what the operator asked for (``desired_state``), who is running
it (``owner``), when it last ticked, and the counters an operator needs to see
without reading a log.

Every column is nullable or carries a server default, so the development boot
path can add them in place instead of quarantining a table with real rows.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: Union[str, None] = "0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (
    ("desired_state", sa.Column("desired_state", sa.String(16), nullable=False, server_default="STOPPED")),
    ("owner", sa.Column("owner", sa.String(96), nullable=False, server_default="")),
    ("pause_reason", sa.Column("pause_reason", sa.String(200), nullable=False, server_default="")),
    ("started_at", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True)),
    ("stopped_at", sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True)),
    ("last_tick_at", sa.Column("last_tick_at", sa.DateTime(timezone=True), nullable=True)),
    ("ticks", sa.Column("ticks", sa.Integer(), nullable=False, server_default="0")),
    ("orders_submitted", sa.Column("orders_submitted", sa.Integer(), nullable=False, server_default="0")),
    ("orders_rejected", sa.Column("orders_rejected", sa.Integer(), nullable=False, server_default="0")),
    ("last_error", sa.Column("last_error", sa.String(240), nullable=False, server_default="")),
    ("reconcile_status", sa.Column("reconcile_status", sa.String(240), nullable=False, server_default="")),
    ("reconciled_at", sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True)),
    ("peak_equity", sa.Column("peak_equity", sa.Float(), nullable=True)),
    ("interval_seconds", sa.Column("interval_seconds", sa.Integer(), nullable=False, server_default="60")),
)


def upgrade() -> None:
    for _name, column in _COLUMNS:
        op.add_column("trading_engine_records", column)
    op.create_index(
        "ix_engine_desired_state", "trading_engine_records", ["desired_state"]
    )
    op.create_index("ix_engine_owner", "trading_engine_records", ["owner"])


def downgrade() -> None:
    op.drop_index("ix_engine_owner", table_name="trading_engine_records")
    op.drop_index("ix_engine_desired_state", table_name="trading_engine_records")
    for name, _column in reversed(_COLUMNS):
        op.drop_column("trading_engine_records", name)
