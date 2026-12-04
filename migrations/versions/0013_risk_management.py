"""per-account risk state and account-scoped halts

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-04 16:05:00.000000+00:00

M4 sized from deployment defaults and compared realised P&L against the current
balance.  M5 needs the account's own trading-day baseline and its own halt scope:

* ``account_daily_state`` keeps the day's opening balance/equity and the equity
  high-water mark per account (the broker publishes neither), so the daily,
  weekly, monthly and drawdown limits are exact;
* ``execution_control.scope`` grows to 64 characters so ``account:<uuid>`` fits.

The new table is additive.  The scope widening is a no-op on SQLite (which does
not enforce string length) and a cheap ``ALTER`` on PostgreSQL.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: Union[str, None] = "0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "account_daily_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.String(36), nullable=False),
        sa.Column("trading_day", sa.Date(), nullable=False),
        sa.Column("opening_balance", sa.Float(), nullable=False, server_default="0"),
        sa.Column("opening_equity", sa.Float(), nullable=False, server_default="0"),
        sa.Column("high_water_equity", sa.Float(), nullable=False, server_default="0"),
        sa.Column("realised_pnl", sa.Float(), nullable=False, server_default="0"),
        sa.Column("trades_closed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("consecutive_losses", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("policy_state", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("account_id", "trading_day", name="uq_account_daily"),
    )
    op.create_index(
        "ix_account_daily_account", "account_daily_state", ["account_id"]
    )
    op.create_index("ix_account_daily_day", "account_daily_state", ["trading_day"])
    with op.batch_alter_table("execution_control") as batch:
        batch.alter_column(
            "scope",
            existing_type=sa.String(32),
            type_=sa.String(64),
            existing_nullable=False,
        )


def downgrade() -> None:
    op.drop_index("ix_account_daily_day", table_name="account_daily_state")
    op.drop_index("ix_account_daily_account", table_name="account_daily_state")
    op.drop_table("account_daily_state")
    with op.batch_alter_table("execution_control") as batch:
        batch.alter_column(
            "scope",
            existing_type=sa.String(64),
            type_=sa.String(32),
            existing_nullable=False,
        )
