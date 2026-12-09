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


def upgrade() -> None:
    op.create_table(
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
    op.create_index("ix_audit_chain_stream", "audit_chain", ["stream"])
    op.create_index("ix_audit_chain_record_sha256", "audit_chain", ["record_sha256"])
    op.create_index("ix_audit_chain_recorded_at", "audit_chain", ["recorded_at"])
    op.create_index("ix_audit_chain_stream_seq", "audit_chain", ["stream", "seq"])
    op.create_index("ix_audit_chain_recorded", "audit_chain", ["recorded_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_chain_recorded", table_name="audit_chain")
    op.drop_index("ix_audit_chain_stream_seq", table_name="audit_chain")
    op.drop_index("ix_audit_chain_recorded_at", table_name="audit_chain")
    op.drop_index("ix_audit_chain_record_sha256", table_name="audit_chain")
    op.drop_index("ix_audit_chain_stream", table_name="audit_chain")
    op.drop_table("audit_chain")