"""paper execution book: pending orders, stored costs, margin

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-11 12:00:00.000000+00:00

The paper execution engine previously filled market orders only and recomputed
costs at read time.  This revision makes the book complete and auditable:

* ``paper_orders`` holds simulated limit/stop orders until the ledger sweeps
  them against stored bars;
* positions and trades store the commission, swap and slippage that were
  actually applied;
* positions store the margin reserved for them.

Additive and idempotent: boot-time schema preparation may have created the
table/columns first.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: Union[str, None] = "0024"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(inspector, table: str) -> set[str]:  # noqa: ANN001
    try:
        return {column["name"] for column in inspector.get_columns(table)}
    except Exception:  # noqa: BLE001 - a missing table is handled by its creator
        return set()


def _add_columns(table: str, columns: list[sa.Column]) -> None:
    inspector = sa.inspect(op.get_bind())
    existing = _columns(inspector, table)
    missing = [column for column in columns if column.name not in existing]
    if not missing:
        return
    with op.batch_alter_table(table, schema=None) as batch_op:
        for column in missing:
            batch_op.add_column(column)


def upgrade() -> None:
    _add_columns(
        "paper_positions",
        [
            sa.Column("commission", sa.Float(), nullable=False, server_default="0"),
            sa.Column("swap", sa.Float(), nullable=False, server_default="0"),
            sa.Column("slippage", sa.Float(), nullable=False, server_default="0"),
            sa.Column("margin_used", sa.Float(), nullable=False, server_default="0"),
            sa.Column("initial_lots", sa.Float(), nullable=False, server_default="0"),
        ],
    )
    _add_columns(
        "paper_trades",
        [
            sa.Column("commission", sa.Float(), nullable=False, server_default="0"),
            sa.Column("swap", sa.Float(), nullable=False, server_default="0"),
            sa.Column("slippage", sa.Float(), nullable=False, server_default="0"),
        ],
    )
    if not sa.inspect(op.get_bind()).has_table("paper_orders"):
        op.create_table(
            "paper_orders",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "account_id",
                sa.Integer(),
                sa.ForeignKey("paper_accounts.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("client_order_id", sa.String(128), nullable=False),
            sa.Column("signal_id", sa.String(64), nullable=True),
            sa.Column("strategy", sa.String(64), nullable=False, server_default=""),
            sa.Column("symbol", sa.String(16), nullable=False),
            sa.Column("timeframe", sa.String(8), nullable=False),
            sa.Column("direction", sa.String(8), nullable=False),
            sa.Column("order_type", sa.String(12), nullable=False),
            sa.Column("volume", sa.Float(), nullable=False),
            sa.Column("requested_price", sa.Float(), nullable=False),
            sa.Column("stop_price", sa.Float(), nullable=False, server_default="0"),
            sa.Column("target_price", sa.Float(), nullable=False, server_default="0"),
            sa.Column("risk_amount", sa.Float(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
            sa.Column("position_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("label", sa.String(16), nullable=False, server_default="PAPER"),
            sa.UniqueConstraint(
                "account_id", "client_order_id", name="uq_paper_order_client_id"
            ),
        )
        op.create_index(
            "ix_paper_orders_account_id", "paper_orders", ["account_id"]
        )
        op.create_index(
            "ix_paper_orders_client_order_id", "paper_orders", ["client_order_id"]
        )
        op.create_index("ix_paper_orders_symbol", "paper_orders", ["symbol"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("paper_orders"):
        op.drop_table("paper_orders")
    for table, names in (
        (
            "paper_trades",
            ("commission", "swap", "slippage"),
        ),
        (
            "paper_positions",
            ("commission", "swap", "slippage", "margin_used", "initial_lots"),
        ),
    ):
        existing = _columns(inspector, table)
        with op.batch_alter_table(table, schema=None) as batch_op:
            for name in names:
                if name in existing:
                    batch_op.drop_column(name)
