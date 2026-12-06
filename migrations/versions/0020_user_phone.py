"""phone typed at sign-up

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-06 13:30:00.000000+00:00

Sign-up requires a phone number; the Telegram-shared number must match it before
the link completes. Idempotent: the boot-time bootstrap may have added the column
first.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: Union[str, None] = "0019"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(inspector, table: str) -> set[str]:  # noqa: ANN001
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "phone" in _columns(inspector, "users"):
        return
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("phone", sa.String(24), nullable=False, server_default="")
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "phone" not in _columns(inspector, "users"):
        return
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_column("phone")
