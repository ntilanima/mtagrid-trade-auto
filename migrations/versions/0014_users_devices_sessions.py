"""users, devices and refresh sessions

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-04 19:30:00.000000+00:00

M1a adds identity: an operator, the devices they use, and the refresh-token
lineage behind each login. Three new tables and nothing else — no existing table
is altered, so an upgraded database keeps every row it had.

The API key is untouched. A user token is an *additional* credential for
interactive and mobile clients; it cannot enable live trading, and the platform's
safety gates still read the process environment.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: Union[str, None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_scope", sa.String(64), nullable=False, server_default="default"),
        sa.Column("email", sa.String(190), nullable=False),
        sa.Column("display_name", sa.String(80), nullable=False, server_default=""),
        sa.Column("role", sa.String(16), nullable=False, server_default="viewer"),
        sa.Column("password_hash", sa.Text(), nullable=False, server_default=""),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("failed_logins", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("owner_scope", "email", name="uq_user_email"),
    )
    op.create_index("ix_users_owner_scope", "users", ["owner_scope"])
    op.create_index("ix_users_email", "users", ["email"])
    op.create_index("ix_users_is_active", "users", ["is_active"])
    op.create_index("ix_user_scope", "users", ["owner_scope", "is_active"])

    op.create_table(
        "device_registrations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(80), nullable=False, server_default=""),
        sa.Column("platform", sa.String(16), nullable=False, server_default="web"),
        sa.Column("fingerprint", sa.String(120), nullable=False),
        sa.Column("is_revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("user_id", "fingerprint", name="uq_device_fingerprint"),
    )
    op.create_index("ix_device_registrations_user_id", "device_registrations", ["user_id"])
    op.create_index("ix_device_registrations_is_revoked", "device_registrations", ["is_revoked"])
    op.create_index("ix_device_user", "device_registrations", ["user_id", "is_revoked"])

    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "device_id",
            sa.String(36),
            sa.ForeignKey("device_registrations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("refresh_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("origin", sa.String(24), nullable=False, server_default="login"),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_refresh_hash", "auth_sessions", ["refresh_hash"])
    op.create_index("ix_auth_session_user", "auth_sessions", ["user_id", "revoked_at"])
    op.create_index("ix_auth_session_expiry", "auth_sessions", ["expires_at"])


def downgrade() -> None:
    op.drop_table("auth_sessions")
    op.drop_table("device_registrations")
    op.drop_table("users")
