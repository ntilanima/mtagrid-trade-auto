"""durable agent runs

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-08 15:10:00.000000+00:00

Additive only: one new table. The run record was previously kept in process memory, so
Intelligence Desk history disappeared on restart. ``payload`` carries the complete
validated ``AgentRun`` (evidence, observations, structured output) and is revalidated
through the contract when read back.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: Union[str, None] = "0022"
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
        "agent_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent", sa.String(16), nullable=False),
        sa.Column("cycle_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("code", sa.String(64), nullable=False, server_default=""),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "timed_out", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("prompt_hash", sa.String(128), nullable=True),
        sa.Column(
            "deterministic", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    _create_index("ix_agent_runs_agent", "agent_runs", ["agent"])
    _create_index("ix_agent_runs_cycle_id", "agent_runs", ["cycle_id"])
    _create_index("ix_agent_runs_status", "agent_runs", ["status"])
    _create_index("ix_agent_runs_started_at", "agent_runs", ["started_at"])
    _create_index("ix_agent_runs_created_at", "agent_runs", ["created_at"])
    _create_index("ix_agent_run_cycle", "agent_runs", ["cycle_id", "started_at"])
    _create_index(
        "ix_agent_run_agent_started", "agent_runs", ["agent", "started_at"]
    )
    _create_index("ix_agent_run_status", "agent_runs", ["status"])


def downgrade() -> None:
    op.drop_index("ix_agent_run_status", table_name="agent_runs")
    op.drop_index("ix_agent_run_agent_started", table_name="agent_runs")
    op.drop_index("ix_agent_run_cycle", table_name="agent_runs")
    op.drop_index("ix_agent_runs_created_at", table_name="agent_runs")
    op.drop_index("ix_agent_runs_started_at", table_name="agent_runs")
    op.drop_index("ix_agent_runs_status", table_name="agent_runs")
    op.drop_index("ix_agent_runs_cycle_id", table_name="agent_runs")
    op.drop_index("ix_agent_runs_agent", table_name="agent_runs")
    op.drop_table("agent_runs")