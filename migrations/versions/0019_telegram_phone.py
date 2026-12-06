"""telegram phone on user

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-06 13:00:00.000000+00:00

Linking is by phone number, not only by chat id. The number is the one Telegram
returns when the person taps the auth bot's "Share phone number" button, so it is
verified by Telegram rather than typed. Idempotent: the boot-time bootstrap may
have added the column first.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: Union[str, None] = "0018"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(inspector, table: str) -> set[str]:  # noqa: ANN001
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "telegram_phone" in _columns(inspector, "users"):
        return
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "telegram_phone", sa.String(32), nullable=False, server_default=""
            )
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "telegram_phone" not in _columns(inspector, "users"):
        return
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_column("telegram_phone")
