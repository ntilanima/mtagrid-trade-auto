"""paper account virtual wallet: an immutable financial ledger

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-11 22:00:00.000000+00:00

Adds the part a paper account needs to be a proper virtual account rather than a
displayed balance:

* ``paper_transactions`` is the append-only financial ledger (initial capital,
  deposits, withdrawals, adjustments, trading P&L, commission, swap);
* ``paper_accounts.last_activity_at`` records the last movement.

Every existing ledger is backfilled **once** with its opening capital, and a
balance that no longer equals that capital gets one traceable ``ADJUSTMENT`` for
the difference.  Nothing is deleted or rewritten: trades, positions and the
balance stay exactly where they were.

Legacy *sandbox* adoption into the account registry is done by
``app.paper.wallet.migrate_paper_ledgers`` at boot, because it must also create a
connection, an account row and an engine record; doing it here would duplicate
application rules in SQL.

Additive and idempotent: boot-time schema preparation may have created the table
and column first.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: Union[str, None] = "0025"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(inspector, table: str) -> set[str]:  # noqa: ANN001
    try:
        return {column["name"] for column in inspector.get_columns(table)}
    except Exception:  # noqa: BLE001 - a missing table is handled by its creator
        return set()


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("paper_transactions"):
        op.create_table(
            "paper_transactions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("transaction_id", sa.String(36), nullable=False),
            sa.Column("reference", sa.String(48), nullable=False),
            sa.Column(
                "account_id",
                sa.Integer(),
                sa.ForeignKey("paper_accounts.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column("transaction_type", sa.String(24), nullable=False),
            sa.Column("amount", sa.Float(), nullable=False),
            sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
            sa.Column("previous_balance", sa.Float(), nullable=False),
            sa.Column("resulting_balance", sa.Float(), nullable=False),
            sa.Column(
                "status", sa.String(16), nullable=False, server_default="COMPLETED"
            ),
            sa.Column(
                "initiated_by", sa.String(64), nullable=False, server_default="operator"
            ),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("idempotency_key", sa.String(64), nullable=True),
            sa.Column("group_id", sa.String(36), nullable=True),
            sa.Column("related_position_id", sa.Integer(), nullable=True),
            sa.Column(
                "related_trade_id",
                sa.Integer(),
                sa.ForeignKey("paper_trades.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("detail", sa.JSON(), nullable=True),
            sa.Column("label", sa.String(16), nullable=False, server_default="PAPER"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "account_id", "reference", name="uq_paper_transaction_reference"
            ),
            sa.UniqueConstraint(
                "account_id", "idempotency_key", name="uq_paper_transaction_idempotency"
            ),
        )
        for name, columns, unique in (
            ("ix_paper_transactions_transaction_id", ["transaction_id"], True),
            ("ix_paper_transactions_reference", ["reference"], False),
            ("ix_paper_transactions_account_id", ["account_id"], False),
            ("ix_paper_transactions_transaction_type", ["transaction_type"], False),
            ("ix_paper_transactions_group_id", ["group_id"], False),
            ("ix_paper_transactions_created_at", ["created_at"], False),
        ):
            op.create_index(name, "paper_transactions", columns, unique=unique)
        op.create_index(
            "ix_paper_transactions_lookup",
            "paper_transactions",
            ["account_id", "created_at"],
        )

    if "last_activity_at" not in _columns(inspector, "paper_accounts"):
        with op.batch_alter_table("paper_accounts", schema=None) as batch_op:
            batch_op.add_column(
                sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True)
            )

    _backfill_opening_entries()



def _backfill_opening_entries() -> None:
    """Give each existing ledger its opening evidence, once."""

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, currency, starting_balance, balance FROM paper_accounts "
            "ORDER BY id"
        )
    ).mappings().all()
    now = datetime.now(timezone.utc)
    for row in rows:
        existing = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM paper_transactions WHERE account_id = :id"
            ),
            {"id": row["id"]},
        ).scalar_one()
        if existing:
            continue
        starting = round(float(row["starting_balance"] or 0.0), 2)
        balance = round(float(row["balance"] or 0.0), 2)
        previous = 0.0
        if starting > 0:
            _insert(
                bind,
                row["id"],
                row["currency"],
                "INITIAL_CAPITAL",
                starting,
                previous,
                starting,
                "initial virtual capital recorded during the paper-wallet migration",
                now,
            )
            previous = starting
        difference = round(balance - previous, 2)
        if abs(difference) >= 0.005:
            _insert(
                bind,
                row["id"],
                row["currency"],
                "ADJUSTMENT",
                difference,
                previous,
                balance,
                "retained simulated trading history reconciled to the stored balance",
                now,
            )


def _insert(
    bind,  # noqa: ANN001
    account_id: int,
    currency: str,
    transaction_type: str,
    amount: float,
    previous: float,
    resulting: float,
    description: str,
    created_at: datetime,
) -> None:
    bind.execute(
        sa.text(
            "INSERT INTO paper_transactions ("
            "transaction_id, reference, account_id, transaction_type, amount, currency, "
            "previous_balance, resulting_balance, status, initiated_by, description, "
            "detail, label, created_at"
            ") VALUES ("
            ":transaction_id, :reference, :account_id, :transaction_type, :amount, "
            ":currency, :previous_balance, :resulting_balance, 'COMPLETED', "
            "'migration', :description, '{}', 'PAPER', :created_at)"
        ),
        {
            "transaction_id": str(uuid.uuid4()),
            "reference": f"PTX-{uuid.uuid4().hex[:16].upper()}",
            "account_id": account_id,
            "transaction_type": transaction_type,
            "amount": round(amount, 2),
            "currency": currency or "USD",
            "previous_balance": round(previous, 2),
            "resulting_balance": round(resulting, 2),
            "description": description,
            "created_at": created_at,
        },
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("paper_transactions"):
        op.drop_table("paper_transactions")
    if "last_activity_at" in _columns(inspector, "paper_accounts"):
        with op.batch_alter_table("paper_accounts", schema=None) as batch_op:
            batch_op.drop_column("last_activity_at")

