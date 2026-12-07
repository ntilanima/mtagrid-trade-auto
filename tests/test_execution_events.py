"""The execution lifecycle log, and the Execution Centre endpoint.

The log is the evidence behind the Execution Centre: the ledger says what an
order *is*, these events say what *happened*. The tests therefore assert the
stage sequence the console renders, the "never blocks trading" guarantee, and
that a ledger row with no events is reported as exactly that instead of being
dressed up with an inferred history.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.broker.mt5 import MT5Adapter, SimulatedMT5Backend
from app.config import Settings
from app.db.database import Base
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.engine import ExecutionEngine
from app.execution.events import (
    DatabaseExecutionEventStore,
    ExecutionEvent,
    InMemoryExecutionEventStore,
    build_timeline,
    summarise,
)
from app.execution.state import DatabaseExecutionStore
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        daily_loss_limit_pct=1.0,
        max_daily_trades=10,
        max_open_positions=3,
        max_open_risk_pct=2.0,
        min_reward_risk=1.5,
        max_spread_pips=2.0,
        execution_layer_enabled=True,
        execution_environment="demo",
        broker_routing="mt5_only",
        mt5_simulated=True,
    )
    values.update(overrides)
    return Settings(**values)


def signal(minute: int = 0, **overrides) -> TradeSignal:
    values = dict(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME.replace(minute=minute),
        entry_price=1.1,
        stop_price=1.0955,
        target_price=1.109,
        atr=0.003,
        rsi=55.0,
        adx=28.0,
        reasons=("lifecycle-test",),
    )
    values.update(overrides)
    return TradeSignal(**values)


def build_engine(config=None, *, store=None, events=None, backend=None):
    config = config or make_config()
    adapter = (
        MT5Adapter(config, backend=backend) if backend is not None else MT5Adapter(config)
    )
    adapter.connect()
    return ExecutionEngine(
        {"mt5": adapter},
        store=store or DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        events=events,
    )


def _sqlite_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


# --- the vocabulary -----------------------------------------------------
def test_an_unknown_stage_or_outcome_is_refused() -> None:
    with pytest.raises(ValueError):
        ExecutionEvent(
            client_order_id="sg-1", broker="mt5", stage="teleported", outcome="ok"
        )
    with pytest.raises(ValueError):
        ExecutionEvent(
            client_order_id="sg-1", broker="mt5", stage="signal", outcome="probably"
        )
    with pytest.raises(ValueError):
        ExecutionEvent(client_order_id="", broker="mt5", stage="signal", outcome="ok")


# --- the stores ---------------------------------------------------------
def test_the_in_memory_store_keeps_order_and_is_queryable() -> None:
    store = InMemoryExecutionEventStore()
    for stage in ("signal", "submission", "position"):
        store.append(
            ExecutionEvent(
                client_order_id="sg-1", broker="mt5", stage=stage, outcome="ok"
            )
        )
    store.append(
        ExecutionEvent(
            client_order_id="sg-2", broker="ctrader", stage="signal", outcome="info"
        )
    )

    assert [event.stage for event in store.for_order("mt5", "sg-1")] == [
        "signal",
        "submission",
        "position",
    ]
    assert store.for_order("ctrader", "sg-1") == []
    assert len(store.recent()) == 4
    store.clear()
    assert store.recent() == []


def test_the_database_store_survives_a_new_instance() -> None:
    factory = _sqlite_factory()
    store = DatabaseExecutionEventStore(factory)
    store.append(
        ExecutionEvent(
            client_order_id="sg-1",
            broker="mt5",
            stage="signal",
            outcome="info",
            code="SIGNAL",
            detail={"a": 1},
        )
    )
    store.append(
        ExecutionEvent(
            client_order_id="sg-1", broker="mt5", stage="position", outcome="ok"
        )
    )

    # A new instance is a new process after a restart.
    restarted = DatabaseExecutionEventStore(factory)
    events = restarted.for_order("mt5", "sg-1")
    assert [event.stage for event in events] == ["signal", "position"]
    assert events[0].detail == {"a": 1}
    assert events[0].code == "SIGNAL"
    assert [event.stage for event in restarted.recent(1)] == ["position"]
    assert [
        event.stage for event in restarted.for_orders(["sg-1", "sg-missing"])
    ] == ["signal", "position"]


# --- the engine records the path ----------------------------------------
def test_a_filled_order_records_its_whole_path(clean_db) -> None:
    engine = build_engine()
    report = engine.submit(signal())

    assert report.accepted is True
    client_order_id = report.results[0].client_order_id
    events = engine.events.for_order("mt5", client_order_id)

    assert [event.stage for event in events] == [
        # Chronological: the reservation is committed before the risk gate runs,
        # so that a crash mid-decision cannot duplicate the order.
        "signal",
        "submission",
        "risk",
        "acknowledgement",
        "position",
    ]
    assert [event.outcome for event in events] == [
        "info",
        "pending",
        "ok",
        "ok",
        "ok",
    ]
    assert events[0].code == "SIGNAL"
    assert events[1].code == "RESERVED"
    assert events[2].code == "RISK_APPROVED"
    assert events[4].code == "POSITION_OPENED"
    assert events[4].detail["stop"] > 0
    # The log is durable because the ledger is durable.
    assert engine.events.durable is True


def test_the_timeline_is_computed_from_the_two_durable_records(clean_db) -> None:
    engine = build_engine()
    report = engine.submit(signal())
    client_order_id = report.results[0].client_order_id
    entry = engine.store.get("mt5", client_order_id)

    timeline = build_timeline(
        entry.to_dict(), engine.events.for_order("mt5", client_order_id)
    )

    assert timeline["status"] == "filled"
    assert timeline["derived_from_ledger"] is False
    assert timeline["has_ledger"] is True
    assert timeline["stages_seen"] == [
        "signal",
        "risk",
        "submission",
        "acknowledgement",
        "position",
    ]
    assert timeline["stages"]["risk"] == "ok"
    assert timeline["signal"]["strategy"] == "ema_trend_rsi_adx"
    assert timeline["signal"]["timeframe"] == "H1"
    assert timeline["latency_ms"] is not None
    assert timeline["client_order_id"] == client_order_id
    assert len(timeline["events"]) == 5


def test_a_risk_rejection_is_recorded_at_the_risk_stage(clean_db) -> None:
    # A one-pip simulated spread against a 0.1-pip limit: the gate must refuse.
    engine = build_engine(make_config(max_spread_pips=0.1))
    report = engine.submit(signal())

    assert report.accepted is False
    assert report.rejections[0].code  # the broker-facing refusal is unchanged

    entry = engine.store.recent(1)[0]
    assert entry.status == "rejected"
    events = engine.events.for_order("mt5", entry.client_order_id)
    assert [event.stage for event in events] == ["signal", "submission", "risk"]
    assert events[-1].outcome == "rejected"
    assert events[-1].code == "RISK_LIMIT"
    # No acknowledgement, because no order was ever sent.
    assert "acknowledgement" not in [event.stage for event in events]


def test_a_halted_submit_is_recorded_without_inventing_an_order(clean_db) -> None:
    engine = build_engine()
    engine.kill_switch("operator stop")

    report = engine.submit(signal())

    assert report.accepted is False
    assert report.rejections[0].code == "KILL_SWITCH"
    # No reservation exists, so the timeline has no ledger row.
    assert engine.store.recent(10) == []

    events = engine.events.recent(10)
    assert len(events) == 1
    assert events[0].stage == "risk"
    assert events[0].code == "KILL_SWITCH"
    assert events[0].client_order_id.startswith("signal:")
    assert events[0].detail["halt_reason"] == "operator stop"

    timeline = build_timeline(None, events)
    assert timeline["status"] == "rejected"
    assert timeline["has_ledger"] is False
    assert timeline["derived_from_ledger"] is False
    assert timeline["symbol"] == "EURUSD"


def test_an_audit_failure_blocks_a_new_entry_and_says_why(clean_db) -> None:
    """M2 reverses this test's original assertion, deliberately.

    It used to assert ``an audit outage must not stop a valid order``. That reasoning
    protected the *protective close* case and, by applying it to entries too, allowed an
    unattributable position to be opened. M2 splits the two: an entry is refused with
    ``AUDIT_UNAVAILABLE`` (and still leaves a durable rejected row), while a close keeps
    working — asserted in ``test_a_close_still_works_while_the_trail_is_down`` below.
    """

    class BrokenStore(InMemoryExecutionEventStore):
        durable = False

        def append(self, event):  # noqa: ANN001 - test double
            raise RuntimeError("audit table unreachable")

    engine = build_engine(events=BrokenStore())
    report = engine.submit(signal())

    assert report.accepted is False, "an unattributable entry must not be sent"
    assert report.rejections[0].code == "AUDIT_UNAVAILABLE"
    assert engine.event_error == "RuntimeError"
    # The refusal is durable even though the lifecycle log is the thing that failed.
    assert engine.store.recent(1)[0].status == "rejected"
    # No position was opened.
    assert engine.positions("mt5") == []


def test_a_close_still_works_while_the_trail_is_down(clean_db) -> None:
    """Risk must remain reducible when the audit trail is unavailable."""

    class BrokenStore(InMemoryExecutionEventStore):
        durable = False

        def append(self, event):  # noqa: ANN001 - test double
            raise RuntimeError("audit table unreachable")

    engine = build_engine()
    result = engine.submit(signal()).results[0]
    position_id = result.broker_order_id

    # The trail fails *after* the position exists, which is the real incident shape.
    engine.events = BrokenStore()
    closed = engine.close_position("mt5", position_id)

    assert engine.event_error == "RuntimeError"
    assert closed.accepted is True, "a protective close must never be blocked by the log"
    assert engine.positions("mt5") == []



def test_a_close_records_a_closure_event_on_the_original_order(clean_db) -> None:
    engine = build_engine()
    report = engine.submit(signal())
    result = report.results[0]

    closed = engine.close_position("mt5", result.broker_order_id)

    assert closed.accepted is True
    events = engine.events.for_order("mt5", result.client_order_id)
    assert events[-1].stage == "closure"
    assert events[-1].outcome == "ok"
    assert events[-1].detail["position_id"] == result.broker_order_id
    assert engine.store.get("mt5", result.client_order_id).status == "closed"


def test_a_protective_modification_is_recorded(clean_db) -> None:
    backend = SimulatedMT5Backend(make_config())
    engine = build_engine(backend=backend)
    report = engine.submit(signal())
    client_order_id = report.results[0].client_order_id

    backend.set_price("EURUSD", 1.1060)  # about +1.3R on the long
    actions = engine.manage("mt5")

    assert actions, "the manager should have protected the position"
    events = engine.events.for_order("mt5", client_order_id)
    assert any(
        event.stage == "modification" and event.code == "BREAK_EVEN" for event in events
    )


def test_a_reconciliation_mismatch_is_recorded_once(clean_db) -> None:
    backend = SimulatedMT5Backend(make_config())
    engine = build_engine(backend=backend)
    # A position the ledger never reserved: the broker holds it, we do not.
    ticket = backend._take_ticket()
    backend._positions[ticket] = {
        "ticket": ticket,
        "symbol": "EURUSD",
        "type": 0,
        "volume": 0.1,
        "price_open": 1.1,
        "sl": 1.0955,
        "tp": None,
        "time": 1_764_000_000,
        "profit": 0.0,
        "comment": "",
    }

    first = engine.reconcile("mt5")
    assert first.clean is False
    recorded = [
        event for event in engine.events.recent(50) if event.stage == "reconciliation"
    ]
    assert len(recorded) == 1
    assert recorded[0].code == "UNTRACKED_BROKER_POSITION"
    assert recorded[0].outcome == "uncertain"

    # Reconciling again with the same finding must not duplicate the history.
    engine.reconcile("mt5")
    again = [
        event for event in engine.events.recent(50) if event.stage == "reconciliation"
    ]
    assert len(again) == 1


def test_a_repeated_signal_refusal_is_recorded_once(clean_db) -> None:
    """Polling a halted engine must not append the same refusal every cycle."""

    engine = build_engine()
    engine.kill_switch("operator stop")

    for _ in range(5):
        engine.submit(signal())

    events = engine.events.recent(50)
    assert len(events) == 1
    assert events[0].code == "KILL_SWITCH"

    # A different signal on a later bar is a genuinely different refusal.
    engine.submit(signal(minute=5))
    assert len(engine.events.recent(50)) == 2


def test_a_repeated_duplicate_is_recorded_once(clean_db) -> None:
    """Re-evaluating the same bar must not append a signal + duplicate pair each time."""

    engine = build_engine()
    first = engine.submit(signal())
    assert first.accepted is True
    client_order_id = first.results[0].client_order_id

    for _ in range(4):
        again = engine.submit(signal())
        # A duplicate reconciles with the original result instead of resending.
        assert again.duplicates == ("mt5",)
        # Still one ledger row and one broker position.
        assert len(engine.store.recent(10)) == 1
        assert len(engine.adapters["mt5"].positions()) == 1

    events = engine.events.for_order("mt5", client_order_id)
    assert [event.stage for event in events] == [
        "signal",
        "submission",
        "risk",
        "acknowledgement",
        "position",
        "submission",
    ]
    assert events[-1].code == "DUPLICATE"
    assert len([event for event in events if event.stage == "signal"]) == 1


def test_the_dedupe_guard_survives_a_restart(clean_db) -> None:
    """A standing refusal written before a restart is not written again after it."""

    first = build_engine()
    first.kill_switch("operator stop")
    for _ in range(3):
        first.submit(signal())
    assert len(first.events.recent(50)) == 1

    # A new engine is a restarted process: fresh in-memory state, same database.
    restarted = build_engine()
    assert restarted.halted is True  # the kill switch is durable too
    restarted.submit(signal())

    events = restarted.events.recent(50)
    assert len(events) == 1, "the restart must not duplicate the standing refusal"
    assert events[0].code == "KILL_SWITCH"

    # A different signal is still a genuinely new refusal.
    restarted.submit(signal(minute=30))
    assert len(restarted.events.recent(50)) == 2


def test_an_in_memory_store_dedupes_on_its_own() -> None:
    store = InMemoryExecutionEventStore()
    store.append(
        ExecutionEvent(
            client_order_id="signal:abc",
            broker="",
            stage="risk",
            outcome="rejected",
            code="KILL_SWITCH",
        )
    )
    assert store.has("signal:abc", "risk", "KILL_SWITCH") is True
    assert store.has("signal:abc", "risk", "RISK_LIMIT") is False
    assert store.has("signal:other", "risk", "KILL_SWITCH") is False


def test_the_database_store_answers_has_from_the_index() -> None:
    factory = _sqlite_factory()
    store = DatabaseExecutionEventStore(factory)
    store.append(
        ExecutionEvent(
            client_order_id="signal:abc",
            broker="mt5",
            stage="risk",
            outcome="rejected",
            code="KILL_SWITCH",
        )
    )
    restarted = DatabaseExecutionEventStore(factory)
    assert restarted.has("signal:abc", "risk", "KILL_SWITCH") is True
    assert restarted.has("signal:abc", "submission", "KILL_SWITCH") is False


def test_a_new_event_sorts_a_row_above_its_older_ledger_update() -> None:
    """A reconciliation recorded today outranks a ledger written yesterday."""

    ledger = {
        "client_order_id": "sg-1",
        "broker": "ctrader",
        "status": "submitted",
        "created_at": "2026-12-03T15:44:00",
        "updated_at": "2026-12-03T15:44:10",
    }
    event = ExecutionEvent(
        client_order_id="sg-1",
        broker="ctrader",
        stage="reconciliation",
        outcome="uncertain",
        code="BROKER_POSITION_MISSING",
        created_at=datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc),
    )

    timeline = build_timeline(ledger, [event])

    assert timeline["updated_at"] == "2026-12-03T15:44:10"  # the ledger's own stamp
    assert timeline["last_at"] == "2026-12-04T06:00:00+00:00"
    assert timeline["stages_seen"] == ["reconciliation"]
    assert timeline["derived_from_ledger"] is False


def test_summarise_counts_what_the_console_shows() -> None:
    summary = summarise(
        [
            {"status": "filled", "broker": "mt5", "events": [1]},
            {"status": "rejected", "broker": "mt5", "events": []},
            {"status": "closed", "broker": "ctrader", "events": [1, 2]},
            {"status": "submitted", "broker": "ctrader", "events": [1]},
            {"status": "uncertain", "broker": "ctrader", "events": []},
        ]
    )
    assert summary["total"] == 5
    assert summary["filled"] == 1
    assert summary["rejected"] == 1
    assert summary["closed"] == 1
    assert summary["uncertain"] == 1
    assert summary["open"] == 1
    assert summary["with_events"] == 3
    assert summary["by_broker"] == {"mt5": 2, "ctrader": 3}




# --- the API the console reads -----------------------------------------
@pytest.fixture()
def panel(clean_db):
    """Point the panel runtime at a simulated engine with durable stores."""

    from app.api import routes_autotrader

    routes_autotrader.reset_runtime()
    engine = build_engine()
    routes_autotrader._RUNTIME.engine = engine
    routes_autotrader._RUNTIME.store = engine.store
    yield engine
    routes_autotrader.reset_runtime()


def test_the_executions_endpoint_returns_the_recorded_path(client, panel) -> None:
    report = panel.submit(signal())
    client_order_id = report.results[0].client_order_id

    body = client.get("/api/autotrader/executions").json()

    assert body["ledger_available"] is True
    assert body["events_available"] is True
    assert body["events_durable"] is True
    assert body["count"] >= 1

    row = next(
        item for item in body["executions"] if item["client_order_id"] == client_order_id
    )
    assert row["status"] == "filled"
    assert row["broker"] == "mt5"
    assert row["symbol"] == "EURUSD"
    assert row["side"] == "buy"
    assert row["derived_from_ledger"] is False
    assert row["has_ledger"] is True
    assert row["stages_seen"] == [
        "signal",
        "risk",
        "submission",
        "acknowledgement",
        "position",
    ]
    assert [event["stage"] for event in row["events"]] == [
        "signal",
        "submission",
        "risk",
        "acknowledgement",
        "position",
    ]
    assert row["signal"]["strategy"] == "ema_trend_rsi_adx"
    assert body["summary"]["filled"] == 1


def test_a_legacy_ledger_row_is_reported_as_ledger_only(client, panel) -> None:
    """A row written before the event log existed must not gain a fake history."""

    from app.execution.state import LedgerEntry

    now = datetime.now(timezone.utc)
    panel.store.reserve(
        LedgerEntry(
            client_order_id="sg-legacy-1",
            broker="mt5",
            symbol="EURUSD",
            side="buy",
            status="submitted",
            volume=0.1,
            created_at=now,
            updated_at=now,
        )
    )

    body = client.get("/api/autotrader/executions").json()
    row = next(
        item for item in body["executions"] if item["client_order_id"] == "sg-legacy-1"
    )
    assert row["derived_from_ledger"] is True
    assert row["events"] == []
    assert row["stages_seen"] == []

def test_a_refused_signal_appears_without_an_invented_order(client, panel) -> None:
    panel.kill_switch("operator stop")
    panel.submit(signal())

    body = client.get("/api/autotrader/executions").json()
    row = next(
        item
        for item in body["executions"]
        if item["client_order_id"].startswith("signal:")
    )
    assert row["has_ledger"] is False
    assert row["status"] == "rejected"
    assert row["code"] == "KILL_SWITCH"
    assert row["stages_seen"] == ["risk"]
    assert row["events"][-1]["detail"]["halt_reason"] == "operator stop"


def test_the_endpoint_filters_and_never_writes(client, panel) -> None:
    panel.submit(signal())
    before = len(panel.events.recent(500))

    everything = client.get("/api/autotrader/executions").json()
    assert everything["count"] >= 1

    other_broker = client.get("/api/autotrader/executions?broker=ctrader").json()
    assert other_broker["executions"] == []

    matched = client.get("/api/autotrader/executions?broker=mt5&status=filled").json()
    assert matched["count"] >= 1

    capped = client.get("/api/autotrader/executions?limit=1").json()
    assert capped["count"] == 1

    # A read must never append to the audit trail.
    assert len(panel.events.recent(500)) == before


def test_the_endpoint_declares_a_missing_event_table(client, monkeypatch) -> None:
    """If the log cannot be read, say so instead of showing an empty timeline."""

    from app.api import routes_autotrader
    from app.execution import events as events_module

    class Broken(DatabaseExecutionEventStore):
        def recent(self, limit: int = 200):  # noqa: ANN001 - test double
            raise RuntimeError("table missing")

    monkeypatch.setattr(events_module, "DatabaseExecutionEventStore", Broken)
    routes_autotrader._RUNTIME.engine = None

    body = client.get("/api/autotrader/executions").json()
    assert body["events_available"] is False
    assert body["executions"] == []



def test_the_status_filter_offers_only_statuses_that_exist(client, panel) -> None:
    """The console's dropdown was hand-written: it offered accepted/pending/timeout,
    which nothing emits, and omitted reserved/partial/unknown, which are real."""

    panel.submit(signal())

    body = client.get("/api/autotrader/executions").json()
    present = {str(item["status"]) for item in body["executions"]}

    assert body["status_options"] == sorted(present)
    for invented in ("accepted", "pending", "timeout", "partially_filled"):
        assert invented not in body["status_options"]


def test_every_status_option_can_be_filtered_to(client, panel) -> None:
    panel.submit(signal())

    options = client.get("/api/autotrader/executions").json()["status_options"]
    assert options, "this case needs at least one execution"

    for status in options:
        filtered = client.get(f"/api/autotrader/executions?status={status}").json()
        assert filtered["count"] >= 1, status
        assert {str(item["status"]) for item in filtered["executions"]} == {status}


def test_the_options_do_not_collapse_while_a_filter_is_applied(client, panel) -> None:
    """Derived before filtering, or the dropdown would show only its own selection."""

    panel.submit(signal())
    everything = client.get("/api/autotrader/executions").json()
    first = everything["status_options"][0]

    filtered = client.get(f"/api/autotrader/executions?status={first}").json()

    assert filtered["status_options"] == everything["status_options"]


def test_a_reconciled_uncertain_order_is_counted_as_uncertain() -> None:
    """The measured defect: five rows read ``submitted`` while every event they had was
    ``reconciliation / uncertain / BROKER_POSITION_MISSING``, and the summary reported
    zero uncertain because it classified by ``status`` alone."""

    from app.execution.events import reconciliation_disputed

    disputed = {
        "status": "submitted",
        "stages": {"reconciliation": "uncertain"},
        "events": [],
    }
    assert reconciliation_disputed(disputed) is True

    summary = summarise([disputed, {"status": "submitted", "stages": {}, "events": []}])
    assert summary["uncertain"] == 1
    assert summary["open"] == 1


def test_an_uncertain_event_disputes_an_execution_without_stages() -> None:
    from app.execution.events import ExecutionEvent, reconciliation_disputed

    event = ExecutionEvent(
        client_order_id="x",
        broker="ctrader",
        stage="reconciliation",
        outcome="uncertain",
        code="BROKER_POSITION_MISSING",
        message="no position",
        symbol="EURUSD",
        side="buy",
    )

    assert reconciliation_disputed({"status": "submitted", "events": [event]}) is True


def test_an_ordinary_submission_is_not_disputed() -> None:
    from app.execution.events import reconciliation_disputed

    assert reconciliation_disputed(
        {"status": "submitted", "stages": {"submission": "ok", "risk": "ok"}, "events": []}
    ) is False


def test_the_endpoint_marks_disputed_rows_and_counts_them(client, panel) -> None:
    """The flag has to reach the console, not just the summary."""

    panel.submit(signal())
    body = client.get("/api/autotrader/executions").json()

    assert all("disputed" in row for row in body["executions"])
    assert body["summary"]["uncertain"] == sum(1 for row in body["executions"] if row["disputed"])
