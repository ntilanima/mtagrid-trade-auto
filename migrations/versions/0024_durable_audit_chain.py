"""durable hash-linked audit chain

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-08 16:00:00.000000+00:00

Additive. The chain was in process memory, so a restart forgot which records had been
linked and integrity could not be verified across boots. ``seq`` is unique per stream;
``payload`` is the exact canonical body the digest was computed from.

The downgrade drops only this table. It does not touch the execution ledger or the
notification store, which remain the durable operational records.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: Union[str, None] = "0023"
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
        "audit_chain",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("stream", sa.String(32), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("prev_sha256", sa.String(64), nullable=False),
        sa.Column("record_sha256", sa.String(64), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("stream", "seq", name="uq_audit_chain_stream_seq"),
    )
    _create_index("ix_audit_chain_stream", "audit_chain", ["stream"])
    _create_index("ix_audit_chain_record_sha256", "audit_chain", ["record_sha256"])
    _create_index("ix_audit_chain_recorded_at", "audit_chain", ["recorded_at"])
    _create_index("ix_audit_chain_stream_seq", "audit_chain", ["stream", "seq"])
    _create_index("ix_audit_chain_recorded", "audit_chain", ["recorded_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_chain_recorded", table_name="audit_chain")
    op.drop_index("ix_audit_chain_stream_seq", table_name="audit_chain")
    op.drop_index("ix_audit_chain_recorded_at", table_name="audit_chain")
    op.drop_index("ix_audit_chain_record_sha256", table_name="audit_chain")
    op.drop_index("ix_audit_chain_stream", table_name="audit_chain")
    op.drop_table("audit_chain")