"""signal strategy version

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-04 21:00:00.000000+00:00

M1a made strategies a registry with versions, so a stored signal can now name the
version that produced it. A later change to a strategy's logic must not silently
rewrite what a historical signal meant.

One nullable column with a server default, so a database with real rows is altered
in place rather than quarantined (see ``app/db/bootstrap.py``).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: Union[str, None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "signals",
        sa.Column(
            "strategy_version",
            sa.String(24),
            nullable=False,
            server_default="",
        ),
    )


def downgrade() -> None:
    with op.batch_alter_table("signals") as batch:
        batch.drop_column("strategy_version")
