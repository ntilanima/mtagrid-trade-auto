"""self-registration and Telegram verification

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-06 12:30:00.000000+00:00

M1b lets a person create their own account and prove it with a one-time code
delivered to their Telegram chat. Two changes and nothing else:

* four columns on ``users`` — the Telegram address, whether the account has been
  verified, and when;
* one new table, ``auth_verifications``, that stores only a SHA-256 of each
  code. The code itself is never persisted.

An account created before this migration is grandfathered as verified: it was
made by an operator, and locking those out on upgrade would be a regression, not
a security improvement. No existing column is altered, so an upgraded database
keeps every row it had.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: Union[str, None] = "0017"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(inspector, table: str) -> set[str]:  # noqa: ANN001
    return {column["name"] for column in inspector.get_columns(table)}


def _indexes(inspector, table: str) -> set[str]:  # noqa: ANN001
    return {
        index["name"]
        for index in inspector.get_indexes(table)
        if index.get("name")
    }


def upgrade() -> None:
    """Add the M1b schema, skipping anything a boot-time bootstrap already added.

    The development bootstrap (``app.db.bootstrap.prepare_database``) runs on
    every boot -- including a PostgreSQL deployment -- and adds missing columns
    itself. That means this migration can meet a database where some of these
    objects already exist. Each step is therefore idempotent: it adds only what is
    absent, so ``alembic upgrade head`` stamps the revision instead of failing on
    a duplicate column.
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)

    additions = [
        (
            "telegram_chat_id",
            sa.Column(
                "telegram_chat_id", sa.String(64), nullable=False, server_default=""
            ),
        ),
        (
            "telegram_username",
            sa.Column(
                "telegram_username", sa.String(64), nullable=False, server_default=""
            ),
        ),
        (
            "is_verified",
            sa.Column(
                "is_verified", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
        ),
        (
            "verified_at",
            sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        ),
    ]
    present = _columns(inspector, "users")
    missing = [column for name, column in additions if name not in present]
    if missing:
        with op.batch_alter_table("users", schema=None) as batch_op:
            for column in missing:
                batch_op.add_column(column)

    if "auth_verifications" not in inspector.get_table_names():
        op.create_table(
            "auth_verifications",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "user_id",
                sa.String(36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "purpose", sa.String(24), nullable=False, server_default="registration"
            ),
            sa.Column(
                "channel", sa.String(16), nullable=False, server_default="telegram"
            ),
            sa.Column(
                "destination", sa.String(64), nullable=False, server_default=""
            ),
            sa.Column("code_hash", sa.String(64), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )

    # Re-inspect: the indexes may already exist on a bootstrap-created table.
    inspector = sa.inspect(bind)
    existing_indexes = _indexes(inspector, "auth_verifications")
    wanted = [
        ("ix_auth_verifications_user_id", ["user_id"]),
        ("ix_auth_verifications_code_hash", ["code_hash"]),
        ("ix_auth_verification_user", ["user_id", "consumed_at"]),
        ("ix_auth_verification_expiry", ["expires_at"]),
    ]
    for name, columns in wanted:
        if name not in existing_indexes:
            op.create_index(name, "auth_verifications", columns)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "auth_verifications" in inspector.get_table_names():
        existing_indexes = _indexes(inspector, "auth_verifications")
        for name in (
            "ix_auth_verification_expiry",
            "ix_auth_verification_user",
            "ix_auth_verifications_code_hash",
            "ix_auth_verifications_user_id",
        ):
            if name in existing_indexes:
                op.drop_index(name, table_name="auth_verifications")
        op.drop_table("auth_verifications")

    present = _columns(sa.inspect(op.get_bind()), "users")
    removable = [
        name
        for name in ("verified_at", "is_verified", "telegram_username", "telegram_chat_id")
        if name in present
    ]
    if removable:
        with op.batch_alter_table("users", schema=None) as batch_op:
            for name in removable:
                batch_op.drop_column(name)

