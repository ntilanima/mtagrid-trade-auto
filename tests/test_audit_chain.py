"""M2 — a tamper-evident trail, and a failure policy that protects the right thing.

Two properties are asserted here, and they are deliberately different:

1. **Integrity.** A hash-linked chain detects an altered record, a deleted one and a
   reordered one, and names the first record that disagrees.
2. **Policy.** A failed audit write refuses **new entries** while a **protective close**
   still goes through. The pre-M2 behaviour was "record the failure and keep trading",
   which protected closes correctly and entries incorrectly.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

import pytest

from app.broker.models import ExecutionMode
from app.broker.mt5 import MT5Adapter
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.control import InMemoryExecutionControl
from app.execution.engine import ExecutionEngine
from app.execution.state import InMemoryExecutionStore
from app.observability.chain import (
    GENESIS_DIGEST,
    InMemoryAuditChain,
    verify_chain,
)
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)


def make_signal(bar_time: datetime | None = None) -> TradeSignal:
    entry = 1.0850
    risk = 0.0020
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=bar_time or BAR_TIME,

        entry_price=entry,
        stop_price=entry - risk,
        target_price=entry + 2 * risk,
        atr=0.003,
        rsi=55.0,
        adx=28.0,
        reasons=("m2-audit-test",),
    )


def chain_of(count: int = 3) -> list:
    chain = InMemoryAuditChain()
    for index in range(count):
        chain.append("execution", {"stage": "risk", "outcome": "ok", "index": index})
    return chain.records("execution")


# --- 1: integrity ----------------------------------------------------------
def test_an_untouched_chain_verifies():
    verification = verify_chain(chain_of(3), "execution")

    assert verification.ok is True
    assert verification.length == 3
    assert verification.broken_seq is None


def test_an_empty_chain_is_vacuously_valid():
    assert verify_chain([], "execution").ok is True


def test_the_first_record_links_to_genesis():
    first = chain_of(1)[0]

    assert first.seq == 1
    assert first.prev_sha256 == GENESIS_DIGEST
    assert len(first.record_sha256) == 64


def test_each_record_links_to_its_predecessor():
    rows = chain_of(3)

    assert rows[1].prev_sha256 == rows[0].record_sha256
    assert rows[2].prev_sha256 == rows[1].record_sha256


def test_an_altered_record_is_detected_and_named():
    rows = chain_of(3)
    rows[1] = dataclasses.replace(rows[1], payload={"stage": "risk", "outcome": "ok"})

    verification = verify_chain(rows, "execution")

    assert verification.ok is False
    assert verification.broken_seq == 2
    assert "altered" in verification.reason


def test_a_deleted_record_is_detected():
    rows = chain_of(3)

    verification = verify_chain([rows[0], rows[2]], "execution")

    assert verification.ok is False
    assert verification.broken_seq == 3
    assert "gap" in verification.reason


def test_a_reordered_chain_is_detected():
    rows = chain_of(3)

    verification = verify_chain([rows[1], rows[0], rows[2]], "execution")

    assert verification.ok is False
    assert verification.broken_seq == 2


def test_a_record_cannot_be_moved_to_another_stream():
    """``stream`` is inside the digest, so a record cannot be relocated."""

    rows = chain_of(2)
    moved = dataclasses.replace(rows[0], stream="settings")

    assert verify_chain([moved], "execution").ok is False


def test_the_head_is_published_for_external_anchoring():
    """An external copy of the head makes a wholesale rewrite detectable."""

    chain = InMemoryAuditChain()
    chain.append("execution", {"stage": "risk"})
    chain.append("execution", {"stage": "submission"})

    head = chain.head("execution")

    assert head is not None
    assert head.seq == 2
    assert head.record_sha256 == chain.records("execution")[-1].record_sha256



def test_streams_are_independent():
    chain = InMemoryAuditChain()
    chain.append("execution", {"stage": "risk"})
    chain.append("settings", {"section": "risk"})

    assert len(chain.records("execution")) == 1
    assert len(chain.records("settings")) == 1
    assert chain.records("settings")[0].seq == 1


# --- 2: policy -------------------------------------------------------------
def engine_with_a_position(clean_db) -> ExecutionEngine:
    """A demo engine that has filled one order on the simulated terminal."""

    from app.config import Settings

    config = Settings(_env_file=None, execution_layer_enabled=True)
    adapter = MT5Adapter(config)
    adapter.connect()
    engine = ExecutionEngine(
        {"mt5": adapter},
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=InMemoryExecutionControl(),
        mode=ExecutionMode.DEMO,
    )
    engine.submit(make_signal())
    return engine


def test_a_failed_lifecycle_log_blocks_a_new_entry(clean_db):
    engine = engine_with_a_position(clean_db)
    before = len(engine.positions("mt5"))
    engine._event_error = "OperationalError"

    report = engine.submit(make_signal(BAR_TIME.replace(hour=11)))

    assert report.accepted is False
    assert "AUDIT_UNAVAILABLE" in {rejection.code for rejection in report.rejections}
    assert len(engine.positions("mt5")) == before, "the refusal must not open a position"


def test_a_failed_hash_chain_blocks_a_new_entry(clean_db):
    engine = engine_with_a_position(clean_db)
    engine._chain_error = "audit chain append failed"

    report = engine.submit(make_signal(BAR_TIME.replace(hour=11)))

    assert report.accepted is False
    assert "AUDIT_UNAVAILABLE" in {rejection.code for rejection in report.rejections}


def test_a_protective_close_still_works_while_the_trail_is_down(clean_db):
    """The whole point of splitting the policy: risk must still be reducible."""

    engine = engine_with_a_position(clean_db)
    positions = engine.positions("mt5")
    assert positions, "the fixture must have filled one order"
    engine._event_error = "OperationalError"
    engine._chain_error = "audit chain append failed"

    result = engine.close_position("mt5", positions[0].position_id)

    assert result.accepted is True
    assert engine.positions("mt5") == []


def test_the_refusal_is_auditable_even_when_the_store_is_the_problem(clean_db):
    """The refusal is still written to the ledger, which is a different store."""

    engine = engine_with_a_position(clean_db)
    engine._event_error = "OperationalError"

    engine.submit(make_signal(BAR_TIME.replace(hour=11)))

    # ``open_entries`` only returns live reservations, so read the ledger's recent
    # history: the refusal must be durably recorded *and* terminal.
    recent = engine.store.recent(10)
    refused = [row for row in recent if (row.status or "") == "rejected"]
    assert refused, "a refused entry must leave a durable row"
    assert refused[0].broker == "mt5"


