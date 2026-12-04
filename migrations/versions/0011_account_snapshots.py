"""account snapshots and account-scoped ledger rows

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-04 13:10:00.000000+00:00

M2 adds a per-account broker session, so the observability and ledger rows need
an account dimension:

* ``trading_accounts`` gains the last *observed* money snapshot.  A broker
  balance is a reading, not an inference, so it is stored with the time it was
  read and is nullable when the broker did not publish it.
* ``tracked_positions``, ``execution_records`` and ``execution_events`` gain a
  nullable ``account_id``.  Existing rows keep NULL (they predate accounts);
  the M4 engine writes it so reconciliation can be scoped to one account
  instead of one broker.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: Union[str, None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- observed account snapshot ------------------------------------
    op.add_column("trading_accounts", sa.Column("last_balance", sa.Float(), nullable=True))
    op.add_column("trading_accounts", sa.Column("last_equity", sa.Float(), nullable=True))
    op.add_column(
        "trading_accounts", sa.Column("last_margin_used", sa.Float(), nullable=True)
    )
    op.add_column(
        "trading_accounts",
        sa.Column("last_snapshot_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "trading_accounts",
        sa.Column(
            "last_snapshot_note",
            sa.String(length=240),
            nullable=False,
            server_default="",
        ),
    )

    # --- account dimension on the execution ledger ---------------------
    for table, index_name in (
        ("tracked_positions", "ix_tracked_positions_account_id"),
        ("execution_records", "ix_execution_records_account_id"),
        ("execution_events", "ix_execution_events_account_id"),
    ):
        op.add_column(table, sa.Column("account_id", sa.String(length=36), nullable=True))
        op.create_index(index_name, table, ["account_id"])


def downgrade() -> None:
    for table, index_name in (
        ("execution_events", "ix_execution_events_account_id"),
        ("execution_records", "ix_execution_records_account_id"),
        ("tracked_positions", "ix_tracked_positions_account_id"),
    ):
        op.drop_index(index_name, table_name=table)
        op.drop_column(table, "account_id")

    op.drop_column("trading_accounts", "last_snapshot_note")
    op.drop_column("trading_accounts", "last_snapshot_at")
    op.drop_column("trading_accounts", "last_margin_used")
    op.drop_column("trading_accounts", "last_equity")
    op.drop_column("trading_accounts", "last_balance")
