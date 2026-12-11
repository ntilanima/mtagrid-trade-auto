"""durable incidents and recovery actions

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-08 13:30:00.000000+00:00

Additive only: two new tables, no existing column or row is touched.

``incidents`` stores the derived incident as a first-class row, so a resolved
incident survives the pruning of the alert that raised it. ``recovery_actions`` is
append-only and records every acknowledgement or recovery request with its actor,
result, note and whether it changed trading state (these endpoints never do).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: Union[str, None] = "0021"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _create_table(name: str, *args, **kwargs) -> None:
    """Create a table only when the schema does not already have it.

    These revisions are bootstrapped by ``prepare_database`` on a fresh
    database. An unconditional ``create_table`` then makes every later
    ``alembic upgrade`` fail on a schema that is already correct, which is how
    a deployment ends up unable to move its version forward at all.
    """

    if sa.inspect(op.get_bind()).has_table(name):
        return
    op.create_table(name, *args, **kwargs)


def _create_index(name: str, table: str, columns) -> None:
    existing = {item["name"] for item in sa.inspect(op.get_bind()).get_indexes(table)}
    if name in existing:
        return
    op.create_index(name, table, columns)


def upgrade() -> None:
    _create_table(
        "incidents",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("category", sa.String(48), nullable=False),
        sa.Column("severity", sa.String(12), nullable=False, server_default="MEDIUM"),
        sa.Column("component", sa.String(96), nullable=False, server_default=""),
        sa.Column("engine_id", sa.String(36), nullable=True),
        sa.Column("account_id", sa.String(36), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="DETECTED"),
        sa.Column("recovery_status", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("detection_source", sa.String(120), nullable=False, server_default=""),
        sa.Column("suspected_cause", sa.String(240), nullable=False, server_default=""),
        sa.Column("root_cause", sa.String(240), nullable=True),
        sa.Column("first_occurrence", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_occurrence", sa.DateTime(timezone=True), nullable=True),
        sa.Column("evidence_reference", sa.String(160), nullable=False, server_default=""),
        sa.Column("related_cycles", sa.JSON(), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    _create_index("ix_incidents_category", "incidents", ["category"])
    _create_index("ix_incidents_severity", "incidents", ["severity"])
    _create_index("ix_incidents_status", "incidents", ["status", "severity"])
    _create_index("ix_incidents_engine_id", "incidents", ["engine_id"])
    _create_index("ix_incidents_account_id", "incidents", ["account_id"])
    _create_index("ix_incident_occurred", "incidents", ["last_occurrence"])

    _create_table(
        "recovery_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "incident_id",
            sa.String(128),
            sa.ForeignKey("incidents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False, server_default="operator"),
        sa.Column("result", sa.String(24), nullable=False, server_default="recorded"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "changes_trading_state", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    _create_index("ix_recovery_actions_incident_id", "recovery_actions", ["incident_id"])
    _create_index("ix_recovery_actions_action", "recovery_actions", ["action"])
    _create_index("ix_recovery_action_incident", "recovery_actions", ["incident_id", "created_at"])
    _create_index("ix_recovery_action_created", "recovery_actions", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_recovery_action_created", table_name="recovery_actions")
    op.drop_index("ix_recovery_action_incident", table_name="recovery_actions")
    op.drop_index("ix_recovery_actions_action", table_name="recovery_actions")
    op.drop_index("ix_recovery_actions_incident_id", table_name="recovery_actions")
    op.drop_table("recovery_actions")

    op.drop_index("ix_incident_occurred", table_name="incidents")
    op.drop_index("ix_incidents_account_id", table_name="incidents")
    op.drop_index("ix_incidents_engine_id", table_name="incidents")
    op.drop_index("ix_incidents_status", table_name="incidents")
    op.drop_index("ix_incidents_severity", table_name="incidents")
    op.drop_index("ix_incidents_category", table_name="incidents")
    op.drop_table("incidents")
