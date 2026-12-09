"""The audit chain is durable: it verifies across a restart and detects tampering."""

from __future__ import annotations

import dataclasses

from app.observability.chain import (
    DurableAuditChain,
    ExecutionAuditChain,
    GENESIS_DIGEST,
    verify_chain,
)


def _append(chain: DurableAuditChain, count: int = 3) -> list:
    for index in range(count):
        chain.append(
            "execution",
            {"stage": "risk", "outcome": "ok", "index": index},
        )
    return chain.records("execution")


def test_the_chain_is_durable_and_links_to_genesis(durable_audit_db):
    rows = _append(DurableAuditChain(), 3)

    assert [row.seq for row in rows] == [1, 2, 3]
    assert rows[0].prev_sha256 == GENESIS_DIGEST
    assert rows[1].prev_sha256 == rows[0].record_sha256
    assert rows[2].prev_sha256 == rows[1].record_sha256
    assert verify_chain(rows, "execution").ok is True


def test_integrity_survives_a_restart(durable_audit_db):
    written = _append(DurableAuditChain(), 3)
    original_head = written[-1]

    # A new process objects only to the table; this is the restart.
    restarted = DurableAuditChain()
    loaded = restarted.records("execution")
    verification = verify_chain(loaded, "execution")

    assert len(loaded) == 3
    assert verification.ok is True
    assert restarted.head("execution") == original_head
    assert loaded[-1].record_sha256 == original_head.record_sha256


def test_appending_after_a_restart_continues_the_chain(durable_audit_db):
    _append(DurableAuditChain(), 2)

    restarted = DurableAuditChain()
    fourth = restarted.append("execution", {"stage": "submission", "outcome": "ok"})
    rows = restarted.records("execution")

    assert fourth.seq == 3
    assert fourth.prev_sha256 == rows[1].record_sha256
    assert verify_chain(rows, "execution").ok is True


def test_an_edited_row_fails_verification_after_reload(durable_audit_db, session):
    from app.db.models import AuditChainRecord

    _append(DurableAuditChain(), 3)
    row = session.query(AuditChainRecord).filter_by(seq=2).one()
    row.payload = {"stage": "risk", "outcome": "ok"}  # content changed, hashes not
    session.commit()

    verification = verify_chain(DurableAuditChain().records("execution"), "execution")

    assert verification.ok is False
    assert verification.broken_seq == 2
    assert "altered" in verification.reason


def test_a_deleted_row_is_detected_after_reload(durable_audit_db, session):
    from app.db.models import AuditChainRecord

    _append(DurableAuditChain(), 3)
    session.query(AuditChainRecord).filter_by(seq=2).delete()
    session.commit()

    verification = verify_chain(DurableAuditChain().records("execution"), "execution")

    assert verification.ok is False
    assert verification.broken_seq == 3
    assert "gap" in verification.reason


def test_streams_keep_independent_sequences(durable_audit_db):
    chain = DurableAuditChain()
    chain.append("execution", {"stage": "risk"})
    chain.append("settings", {"section": "risk"})

    execution = chain.records("execution")
    settings = chain.records("settings")

    assert [row.seq for row in execution] == [1]
    assert [row.seq for row in settings] == [1]
    assert verify_chain(execution, "execution").ok is True
    assert verify_chain(settings, "settings").ok is True


def test_missing_table_is_reported_not_silently_kept_in_memory():
    from app.db.database import Base, engine
    from app.db.models import AuditChainRecord

    table = AuditChainRecord.__table__
    Base.metadata.drop_all(bind=engine, tables=[table])
    try:
        wrapped = ExecutionAuditChain(DurableAuditChain())
        assert wrapped.record("risk", "ok") is None
    finally:
        Base.metadata.create_all(bind=engine, tables=[table])


def test_a_rewritten_record_cannot_be_moved_to_another_stream(durable_audit_db):
    rows = _append(DurableAuditChain(), 2)
    moved = dataclasses.replace(rows[0], stream="settings")

    assert verify_chain([moved], "execution").ok is False
