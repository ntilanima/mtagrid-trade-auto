"""monitoring event history

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-04 22:10:00.000000+00:00

A notification used to be a log line: no history, no answer to "what happened at
03:14", and nothing for a phone to fetch. This table records every event *before*
delivery is attempted, so an event that could not be delivered is still visible.

Additive only: one new table, no column touched on an existing one.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: Union[str, None] = "0015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "notification_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("event", sa.String(48), nullable=False),
        sa.Column("severity", sa.String(12), nullable=False, server_default="info"),
        sa.Column("category", sa.String(16), nullable=False, server_default="system"),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("fields", sa.JSON(), nullable=True),
        sa.Column("account_id", sa.String(36), nullable=True),
        sa.Column("engine_id", sa.String(36), nullable=True),
        sa.Column("environment", sa.String(8), nullable=False, server_default=""),
        sa.Column(
            "delivery_status", sa.String(12), nullable=False, server_default="pending"
        ),
        sa.Column("delivery_channel", sa.String(16), nullable=False, server_default=""),
        sa.Column("delivery_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("delivery_error", sa.String(200), nullable=False, server_default=""),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source", sa.String(32), nullable=False, server_default="server"),
    )
    op.create_index("ix_notification_events_occurred_at", "notification_events", ["occurred_at"])
    op.create_index("ix_notification_events_event", "notification_events", ["event"])
    op.create_index("ix_notification_events_severity", "notification_events", ["severity"])
    op.create_index("ix_notification_events_category", "notification_events", ["category"])
    op.create_index(
        "ix_notification_events_delivery_status", "notification_events", ["delivery_status"]
    )
    op.create_index("ix_notification_events_account_id", "notification_events", ["account_id"])
    op.create_index("ix_notification_events_engine_id", "notification_events", ["engine_id"])
    op.create_index("ix_notification_when", "notification_events", ["occurred_at"])
    op.create_index("ix_notification_event", "notification_events", ["event", "occurred_at"])
    op.create_index(
        "ix_notification_account", "notification_events", ["account_id", "occurred_at"]
    )
    op.create_index(
        "ix_notification_severity", "notification_events", ["severity", "occurred_at"]
    )


def downgrade() -> None:
    op.drop_table("notification_events")
