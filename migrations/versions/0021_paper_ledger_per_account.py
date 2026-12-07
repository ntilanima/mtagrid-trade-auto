"""a paper ledger per trading account

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-07 06:30:00.000000+00:00

The paper ledger was a single row seeded from ``ACCOUNT_BALANCE`` and driven by
``POST /api/paper/tick``. An account whose ``execution_mode`` is ``paper`` now
trades **its own** ledger, exactly as a demo account trades its own session, so
the row is keyed by ``trading_accounts.id``.

Nullable on purpose, in both directions:

* the deployment sandbox (`/api/paper/*` with no account) keeps working with
  ``trading_account_id IS NULL``;
* a unique index tolerates many NULLs but only one row per real account, so two
  engines can never trade the same money.

Idempotent: the boot-time bootstrap may add the column first.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: Union[str, None] = "0020"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(inspector, table: str) -> set[str]:  # noqa: ANN001
    return {column["name"] for column in inspector.get_columns(table)}


def _indexes(inspector, table: str) -> set[str]:  # noqa: ANN001
    return {index["name"] for index in inspector.get_indexes(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "trading_account_id" not in _columns(inspector, "paper_accounts"):
        with op.batch_alter_table("paper_accounts", schema=None) as batch_op:
            batch_op.add_column(
                sa.Column("trading_account_id", sa.String(36), nullable=True)
            )
    inspector = sa.inspect(op.get_bind())
    if "ix_paper_accounts_trading_account" not in _indexes(inspector, "paper_accounts"):
        op.create_index(
            "ix_paper_accounts_trading_account",
            "paper_accounts",
            ["trading_account_id"],
            unique=True,
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "ix_paper_accounts_trading_account" in _indexes(inspector, "paper_accounts"):
        op.drop_index("ix_paper_accounts_trading_account", table_name="paper_accounts")
    inspector = sa.inspect(op.get_bind())
    if "trading_account_id" in _columns(inspector, "paper_accounts"):
        with op.batch_alter_table("paper_accounts", schema=None) as batch_op:
            batch_op.drop_column("trading_account_id")
