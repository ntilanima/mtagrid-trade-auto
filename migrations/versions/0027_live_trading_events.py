"""durable live trading event stream

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-11 23:00:00.000000+00:00

The Live Trading Room must survive a browser refresh and a process restart. This
table is the durable half: every lifecycle transition writes one row with a
monotonic ``id`` that a reconnecting WebSocket uses as its cursor. It is shared by
all worker processes, so delivery is not limited to the process that happened to
hold a socket.

Additive and idempotent.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: Union[str, None] = "0026"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("live_trading_events"):
        return
    op.create_table(
        "live_trading_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.String(36), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("account_id", sa.String(36), nullable=True),
        sa.Column("engine_id", sa.String(36), nullable=True),
        sa.Column("symbol", sa.String(16), nullable=True),
        sa.Column("timeframe", sa.String(8), nullable=True),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("severity", sa.String(12), nullable=False, server_default="info"),
        sa.Column("source", sa.String(32), nullable=False, server_default="engine"),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.Column("signal_id", sa.String(64), nullable=True),
        sa.Column("plan_id", sa.String(64), nullable=True),
        sa.Column("order_id", sa.String(64), nullable=True),
        sa.Column("position_id", sa.String(64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_live_trading_events_event_id", "live_trading_events", ["event_id"], unique=True
    )
    for name, columns in (
        ("ix_live_trading_events_occurred_at", ["occurred_at"]),
        ("ix_live_trading_events_account_id", ["account_id"]),
        ("ix_live_trading_events_engine_id", ["engine_id"]),
        ("ix_live_trading_events_symbol", ["symbol"]),
        ("ix_live_trading_events_event_type", ["event_type"]),
        ("ix_live_trading_events_severity", ["severity"]),
    ):
        op.create_index(name, "live_trading_events", columns)
    for name, columns in (
        ("ix_live_event_account_id", ["account_id", "id"]),
        ("ix_live_event_engine_id", ["engine_id", "id"]),
        ("ix_live_event_type_id", ["event_type", "id"]),
        ("ix_live_event_symbol_id", ["symbol", "id"]),
        ("ix_live_event_occurred", ["occurred_at"]),
    ):
        op.create_index(name, "live_trading_events", columns)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("live_trading_events"):
        op.drop_table("live_trading_events")
