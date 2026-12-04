"""multi-account and configuration foundation

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-04 12:00:00.000000+00:00

Adds the platform identity layer:

* ``broker_connections``   — a broker endpoint per environment (no secrets)
* ``trading_accounts``     — one funded account, UUID identity, soft delete
* ``account_credentials``  — the encrypted secret blob (ciphertext only)
* ``trading_engine_records`` — durable one-engine-per-account registration
* ``configuration_entries``  — partial settings at a scope (inheritance)
* ``configuration_revisions`` — append-only history for audit and rollback

Portable across SQLite (development) and PostgreSQL (production).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: Union[str, None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "broker_connections",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("broker", sa.String(length=16), nullable=False),
        sa.Column("environment", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="configured"),
        sa.Column("server", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("gateway_url", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_broker_connection_name"),
    )
    op.create_index("ix_broker_connections_name", "broker_connections", ["name"])
    op.create_index("ix_broker_connections_broker", "broker_connections", ["broker"])
    op.create_index(
        "ix_broker_connections_environment", "broker_connections", ["environment"]
    )
    op.create_index(
        "ix_broker_connection_env", "broker_connections", ["broker", "environment"]
    )

    op.create_table(
        "trading_accounts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("broker_connection_id", sa.String(length=36), nullable=False),
        sa.Column("owner_scope", sa.String(length=64), nullable=False, server_default="default"),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("broker", sa.String(length=16), nullable=False),
        sa.Column("environment", sa.String(length=8), nullable=False),
        sa.Column("account_number", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default="USD"),
        sa.Column("leverage", sa.Float(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="registered"),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("execution_mode", sa.String(length=8), nullable=False, server_default="disabled"),
        sa.Column(
            "live_authorisation_state",
            sa.String(length=16),
            nullable=False,
            server_default="not_requested",
        ),
        sa.Column(
            "live_trading_authorised",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("live_authorised_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("live_authorised_by", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("strategy_key", sa.String(length=64), nullable=False, server_default="ema_trend"),
        sa.Column("risk_profile", sa.String(length=64), nullable=False, server_default="default"),
        sa.Column("symbols", sa.JSON(), nullable=False),
        sa.Column("timeframes", sa.JSON(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_detail", sa.String(length=240), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["broker_connection_id"], ["broker_connections.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_scope", "name", name="uq_trading_account_name"),
    )
    for column in (
        "broker_connection_id",
        "owner_scope",
        "name",
        "broker",
        "environment",
        "status",
        "is_deleted",
    ):
        op.create_index(f"ix_trading_accounts_{column}", "trading_accounts", [column])
    op.create_index("ix_trading_account_env", "trading_accounts", ["broker", "environment"])
    op.create_index("ix_trading_account_owner", "trading_accounts", ["owner_scope", "status"])

    op.create_table(
        "account_credentials",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("hint", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False, server_default="system"),
        sa.ForeignKeyConstraint(["account_id"], ["trading_accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("account_id", name="uq_account_credential_account"),
    )
    op.create_index(
        "ix_account_credentials_account_id", "account_credentials", ["account_id"]
    )

    op.create_table(
        "trading_engine_records",
        sa.Column("engine_id", sa.String(length=36), nullable=False),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="STOPPED"),
        sa.Column("strategy_key", sa.String(length=64), nullable=False, server_default="ema_trend"),
        sa.Column("risk_profile", sa.String(length=64), nullable=False, server_default="default"),
        sa.Column("symbols", sa.JSON(), nullable=False),
        sa.Column("timeframes", sa.JSON(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_market_data_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_execution_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_state", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["trading_accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("engine_id"),
        sa.UniqueConstraint("account_id", name="uq_engine_account"),
    )
    op.create_index(
        "ix_trading_engine_records_account_id", "trading_engine_records", ["account_id"]
    )
    op.create_index("ix_trading_engine_records_state", "trading_engine_records", ["state"])

    op.create_table(
        "configuration_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("scope_type", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.String(length=64), nullable=False),
        sa.Column("section", sa.String(length=32), nullable=False),
        sa.Column("values", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_by", sa.String(length=64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "scope_type", "scope_id", "section", name="uq_configuration_scope"
        ),
    )
    for column in ("scope_type", "scope_id", "section"):
        op.create_index(
            f"ix_configuration_entries_{column}", "configuration_entries", [column]
        )
    op.create_index(
        "ix_configuration_lookup", "configuration_entries", ["scope_type", "scope_id"]
    )

    op.create_table(
        "configuration_revisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("scope_type", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.String(length=64), nullable=False),
        sa.Column("section", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("values", sa.JSON(), nullable=True),
        sa.Column("action", sa.String(length=16), nullable=False, server_default="update"),
        sa.Column("actor", sa.String(length=64), nullable=False, server_default="operator"),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="api"),
        sa.Column("note", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("scope_type", "scope_id", "section", "created_at"):
        op.create_index(
            f"ix_configuration_revisions_{column}", "configuration_revisions", [column]
        )
    op.create_index(
        "ix_configuration_revision_lookup",
        "configuration_revisions",
        ["scope_type", "scope_id", "section", "version"],
    )


def downgrade() -> None:
    op.drop_table("configuration_revisions")
    op.drop_table("configuration_entries")
    op.drop_table("trading_engine_records")
    op.drop_table("account_credentials")
    op.drop_table("trading_accounts")
    op.drop_table("broker_connections")
