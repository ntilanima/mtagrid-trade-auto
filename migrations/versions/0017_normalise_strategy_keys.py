"""normalise legacy strategy keys

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-05 10:40:00.000000+00:00

``strategy_key`` was seeded with the placeholder ``ema_trend``, which the strategy
registry has never known — its keys are ``ema_trend_rsi_adx`` and ``ema_cross``. The
value only reaches a decision when an engine is built, and then it raises
``StrategyError: no strategy is registered as 'ema_trend'``, so a registered engine
carrying the placeholder could never start.

This rewrites the placeholder on both tables and moves the server default onto the
registered default. Nothing else is touched: a key that is already registered, or
deliberately unknown, is left exactly as it is.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: Union[str, None] = "0016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

LEGACY = "ema_trend"
REGISTERED_DEFAULT = "ema_trend_rsi_adx"


def upgrade() -> None:
    for table in ("trading_accounts", "trading_engine_records"):
        op.execute(
            sa.text(f"UPDATE {table} SET strategy_key = :new WHERE strategy_key = :old").bindparams(
                new=REGISTERED_DEFAULT, old=LEGACY
            )
        )
        #: ``batch_alter_table``, not a bare ``alter_column``: SQLite has no
        #: ``ALTER COLUMN``, so the direct call raised "near ALTER: syntax error" and the
        #: whole upgrade failed at 0016 -> 0017. Batch mode rebuilds the table on SQLite
        #: and issues a plain ALTER on Postgres, which is what the deployment will use.
        with op.batch_alter_table(table, recreate="auto") as batch:
            batch.alter_column(
                "strategy_key",
                server_default=REGISTERED_DEFAULT,
                existing_type=sa.String(length=64),
                existing_nullable=False,
            )


def downgrade() -> None:
    #: Deliberately one-way: the placeholder names no strategy, so restoring it would
    #: put rows back into a state that cannot start an engine.
    for table in ("trading_accounts", "trading_engine_records"):
        with op.batch_alter_table(table, recreate="auto") as batch:
            batch.alter_column(
                "strategy_key",
                server_default=LEGACY,
                existing_type=sa.String(length=64),
                existing_nullable=False,
            )
