from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.broker.ctrader_execution import (
    CTraderExecutionAdapter,
    SimulatedCTraderExecutionBackend,
)
from app.broker.ctrader_orders import (
    decode_execution_event,
    encode_new_order,
    lots_to_volume_units,
)
from app.broker.ctrader_protocol import CTraderProtocolError
from app.broker.errors import BrokerNotConfigured, BrokerRejected, ExecutionDisabled
from app.broker.models import (
    Environment,
    ExecutionMode,
    InstrumentSpec,
    OrderRequest,
    OrderResult,
    OrderSide,
    OrderStatus,
    OrderType,
    RoutingMode,
)
from app.broker.mt5 import MT5Adapter, SimulatedMT5Backend
from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE, Settings
from app.db.database import Base
from app.db.models import ExecutionRecord  # noqa: F401 - registers the table
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.engine import ExecutionEngine, ManagementRules
from app.execution.state import (
    DatabaseExecutionStore,
    InMemoryExecutionStore,
    LedgerEntry,
)
from app.safety import validate_safety
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _schema(clean_db):
    """Every test in this module gets the full schema, including audit_chain.

    The execution engine refuses a new entry when its audit trail cannot be
    written, which is correct.  Running this module alone used to create only the
    models it imported, so the durable chain table was missing and the suite
    passed only because an earlier module had created it.
    """

    yield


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
        min_lot_size=0.01,
        lot_step=0.01,
        max_lot_size=5.0,
        execution_layer_enabled=True,
        execution_environment="demo",
        broker_routing="mt5_only",
        mt5_simulated=True,
        # A simulated cTrader session names its own account; nothing is invented.
        ctrader_account_id="99000123",
    )
    values.update(overrides)
    return Settings(**values)


def make_signal(direction: str = "BUY") -> TradeSignal:
    entry = 1.10000
    if direction == "BUY":
        stop = entry - 0.0045
        target = entry + 0.0090
    else:
        stop = entry + 0.0045
        target = entry - 0.0090
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction=direction,
        bar_time=BAR_TIME,
        entry_price=entry,
        stop_price=stop,
        target_price=target,
        atr=0.0030,
        rsi=55.0,
        adx=28.0,
        reasons=("unit-test",),
    )


def make_engine(
    config: Settings | None = None,
    *,
    adapters=None,
    store=None,
) -> ExecutionEngine:
    config = config or make_config()
    if adapters is None:
        adapters = {"mt5": MT5Adapter(config)}
    for adapter in adapters.values():
        adapter.connect()
    return ExecutionEngine(
        adapters,
        store=store or InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
    )


# --- models ---------------------------------------------------------
def test_buy_stop_must_be_below_the_entry_price():
    with pytest.raises(ValueError):
        OrderRequest(
            client_order_id="abc",
            signal_id="sig",
            symbol="EURUSD",
            side=OrderSide.BUY,
            volume=0.1,
            stop_price=1.1050,
            target_price=1.1100,
            reference_price=1.1000,
        )


def test_a_market_order_cannot_carry_a_limit_price():
    with pytest.raises(ValueError):
        OrderRequest(
            client_order_id="abc",
            signal_id="sig",
            symbol="EURUSD",
            side=OrderSide.BUY,
            volume=0.1,
            stop_price=1.0950,
            price=1.0990,
            reference_price=1.1000,
        )


def test_volume_is_floored_to_the_broker_step():
    spec = InstrumentSpec(
        broker="mt5",
        symbol="EURUSD",
        broker_symbol="EURUSD",
        digits=5,
        pip_size=0.0001,
        contract_size=100_000,
        volume_min=0.01,
        volume_max=5.0,
        volume_step=0.01,
    )
    assert spec.normalise_volume(0.107) == pytest.approx(0.1)
    assert spec.normalise_volume(0.004) == 0.0
    assert spec.volume_min == pytest.approx(0.01)


def test_a_stop_inside_the_broker_minimum_is_reported():
    spec = InstrumentSpec(
        broker="mt5",
        symbol="EURUSD",
        broker_symbol="EURUSD",
        digits=5,
        pip_size=0.0001,
        contract_size=100_000,
        volume_min=0.01,
        volume_max=5.0,
        volume_step=0.01,
        min_stop_distance=0.0010,
    )
    assert spec.stop_distance_violation(1.1000, 1.0995) is not None
    assert spec.stop_distance_violation(1.1000, 1.0950) is None


# --- authorisation --------------------------------------------------
def test_the_layer_is_off_by_default():
    config = Settings(_env_file=None)
    authorisation = ExecutionAuthorisation.from_settings(config)
    assert authorisation.permits(ExecutionMode.DEMO) is False
    assert authorisation.demo_allowed is False
    assert authorisation.live_allowed is False


def test_live_needs_the_exact_acknowledgement_phrase():
    with pytest.raises(ValidationError):
        make_config(execution_environment="live")
    with pytest.raises(ValidationError):
        make_config(
            execution_environment="live",
            live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE.lower(),
        )
    # AM-1: the layer's own gates are necessary but no longer sufficient. The
    # full deployment conjunction (live flag + production env + authenticated
    # API) must also hold, so a layer-only live config is *not* permitted.
    layer_only = make_config(
        execution_environment="live",
        live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE,
    )
    assert ExecutionAuthorisation.from_settings(layer_only).live_allowed is False

    from pydantic import SecretStr

    config = layer_only.model_copy(
        update=dict(
            live_trading_enabled=True,
            app_env="production",
            api_auth_enabled=True,
            api_key=SecretStr("k" * 32),
        )
    )
    authorisation = ExecutionAuthorisation.from_settings(config)
    assert authorisation.live_permitted is True
    assert authorisation.live_allowed is True


def test_live_environment_requires_the_layer_switch():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            execution_layer_enabled=False,
            execution_environment="live",
            live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE,
        )


def test_dual_execution_requires_hybrid_routing():
    with pytest.raises(ValidationError):
        make_config(hybrid_dual_execution=True, broker_routing="mt5_only")


def test_ctrader_execution_requires_the_orders_approval():
    with pytest.raises(ValidationError):
        make_config(ctrader_execution_enabled=True)


def test_a_disabled_layer_keeps_the_safety_contract_unchanged():
    status = validate_safety(make_config(execution_layer_enabled=False))
    assert status["order_placement_available"] is False
    assert status["simulated_only"] is True

    enabled = validate_safety(make_config())
    assert enabled["order_placement_available"] is True
    assert enabled["simulated_only"] is False
    assert enabled["execution_layer"]["live_allowed"] is False


# --- engine ---------------------------------------------------------
def test_engine_submits_one_order_sized_by_the_risk_budget():
    engine = make_engine()
    report = engine.submit(make_signal())

    assert report.accepted is True
    assert report.mode == "demo"
    assert len(report.results) == 1
    result = report.results[0]
    assert result.broker == "mt5"
    assert result.status is OrderStatus.FILLED
    # 0.5% of 10,000 is 50; a 45-pip stop at 10 USD/pip plus costs fits
    # exactly one 0.10 lot position.
    assert result.filled_volume == pytest.approx(0.1)
    assert len(engine.positions()) == 1
    assert engine.positions()[0].protected is True


def test_the_same_signal_is_never_submitted_twice():
    engine = make_engine()
    first = engine.submit(make_signal())
    second = engine.submit(make_signal())

    assert first.accepted is True
    assert second.duplicates == ("mt5",)
    assert len(engine.positions()) == 1


def test_a_retry_after_a_broker_failure_does_not_resend():
    config = make_config()
    adapter = MT5Adapter(config)
    backend = adapter._backend
    assert isinstance(backend, SimulatedMT5Backend)
    engine = make_engine(config, adapters={"mt5": adapter})

    backend.fail_next = "send"
    failed = engine.submit(make_signal())
    assert failed.accepted is False
    assert failed.rejections[0].code == "BROKER_CONNECTION_ERROR"

    retried = engine.submit(make_signal())
    assert retried.duplicates == ("mt5",)
    assert retried.results == ()
    assert engine.positions() == []


def test_the_engine_refuses_when_the_layer_is_disabled():
    config = make_config(execution_layer_enabled=False)
    adapter = MT5Adapter(config)
    adapter.connect()
    engine = ExecutionEngine(
        {"mt5": adapter},
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
    )
    with pytest.raises(ExecutionDisabled):
        engine.submit(make_signal())
    assert engine.positions() == []


def test_the_kill_switch_blocks_new_orders_only():
    engine = make_engine()
    engine.submit(make_signal())
    engine.kill_switch("operator")

    blocked = engine.submit(make_signal())
    assert blocked.halted is True
    assert blocked.accepted is False
    assert blocked.rejections[0].code == "KILL_SWITCH"
    assert len(engine.positions()) == 1

    # Protective management still runs while trading is halted.
    actions = engine.manage("mt5")
    assert isinstance(actions, list)


def test_hybrid_routing_sends_to_the_primary_only():
    config = make_config(broker_routing="hybrid", hybrid_primary="mt5")
    adapters = {
        "mt5": MT5Adapter(config),
        "ctrader": CTraderExecutionAdapter(
            make_config(
                ctrader_execution_enabled=True,
                ctrader_api_approved=True,
                broker_routing="hybrid",
            )
        ),
    }
    engine = make_engine(config, adapters=adapters)
    report = engine.submit(make_signal())

    assert [result.broker for result in report.results] == ["mt5"]
    assert engine.positions("ctrader") == []


def test_dual_execution_is_opt_in():
    # One process, one configuration: the engine and both adapters read the same
    # settings, which is what a real deployment does.  cTrader additionally
    # needs its own orders-scope approval.
    config = make_config(
        broker_routing="hybrid",
        hybrid_primary="mt5",
        hybrid_dual_execution=True,
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
    )
    adapters = {
        "mt5": MT5Adapter(config),
        "ctrader": CTraderExecutionAdapter(config),
    }
    engine = make_engine(config, adapters=adapters)
    report = engine.submit(make_signal())

    assert sorted(result.broker for result in report.results) == ["ctrader", "mt5"]
    assert len(engine.positions("mt5")) == 1
    assert len(engine.positions("ctrader")) == 1


def test_the_risk_gate_blocks_a_wide_spread_without_an_order():
    config = make_config(max_spread_pips=0.5)
    engine = make_engine(config)
    report = engine.submit(make_signal())

    assert report.accepted is False
    assert report.rejections[0].code == "RISK_LIMIT_BREACHED"
    assert engine.positions() == []


def test_management_breaks_even_trails_and_takes_partial_profit():
    config = make_config()
    adapter = MT5Adapter(config)
    backend = adapter._backend
    engine = make_engine(config, adapters={"mt5": adapter})
    engine.submit(make_signal())

    position = engine.positions()[0]
    backend.set_price("EURUSD", 1.1100)
    actions = engine.manage("mt5", ManagementRules())

    names = [action.action for action in actions]
    assert "BREAK_EVEN" in names
    assert "TRAILING_STOP" in names
    assert "PARTIAL_PROFIT" in names

    remaining = engine.positions()
    assert len(remaining) == 1
    assert remaining[0].volume == pytest.approx(0.05)
    assert remaining[0].stop_price >= position.entry_price


def test_reconciliation_reports_a_position_the_ledger_lost():
    engine = make_engine()
    report = engine.submit(make_signal())
    position = engine.positions()[0]
    engine.adapters["mt5"].close_position(position.position_id)

    reconciliation = engine.reconcile("mt5")
    assert reconciliation.clean is False
    assert report.results[0].client_order_id in reconciliation.local_only


def test_reconciliation_sees_a_position_the_ledger_never_reserved():
    engine = make_engine()
    engine.adapters["mt5"]._backend.send(
        {
            "action": "deal",
            "symbol": "EURUSD",
            "side": "buy",
            "volume": 0.1,
            "sl": 1.0950,
            "tp": 1.1090,
            "client_order_id": "manual-ticket",
        }
    )

    reconciliation = engine.reconcile("mt5")
    assert reconciliation.clean is False
    assert reconciliation.broker_only != ()


# --- cTrader --------------------------------------------------------
def test_ctrader_order_encodes_volume_units_and_a_protective_stop():
    request = OrderRequest(
        client_order_id="sg-1",
        signal_id="sig",
        symbol="EURUSD",
        side=OrderSide.BUY,
        volume=0.1,
        stop_price=1.0950,
        target_price=1.1090,
        reference_price=1.1000,
    )
    payload = encode_new_order(request, account_id=42, symbol_id=7)

    # Volume is lots x the broker's lotSize (cents per lot), never lots x 100.
    assert lots_to_volume_units(0.1, 10_000_000) == 1_000_000
    assert payload["volume"] == 1_000_000
    # A MARKET order carries relative stops: cTrader documents absolute
    # stopLoss/takeProfit as unsupported for market orders.
    assert "stopLoss" not in payload
    assert payload["relativeStopLoss"] == 500
    assert payload["relativeTakeProfit"] == 900
    assert payload["timeInForce"] == "IMMEDIATE_OR_CANCEL"
    assert payload["symbolId"] == 7
    assert payload["ctidTraderAccountId"] == 42
    assert payload["orderType"] == "MARKET"
    assert payload["tradeSide"] == "BUY"


def test_ctrader_execution_event_is_decoded():
    decoded = decode_execution_event(
        {
            "ctidTraderAccountId": 42,
            "executionType": "ORDER_FILLED",
            "position": {"positionId": 99},
            "order": {
                "orderId": 99,
                "clientOrderId": "sg-1",
                "executedVolume": 1_000_000,
            },
            "deal": {"executionPrice": 1.1001},
        },
        lot_size_cents=10_000_000,
    )
    assert decoded["status"] is OrderStatus.FILLED
    assert decoded["filled_volume"] == pytest.approx(0.1)
    assert decoded["broker_order_id"] == "99"
    assert decoded["average_price"] == pytest.approx(1.1001)
    assert decoded["client_order_id"] == "sg-1"


def test_ctrader_execution_event_without_the_report_wrapper_is_the_only_shape():
    # The real message has no ``executionReport`` object; a payload that only
    # carries one is not a protocol message and must be refused.
    with pytest.raises(CTraderProtocolError):
        decode_execution_event({"executionReport": {"executionType": "ORDER_FILLED"}})


def test_ctrader_execution_adapter_needs_the_orders_approval():
    with pytest.raises(BrokerNotConfigured):
        CTraderExecutionAdapter(make_config(ctrader_execution_enabled=False))

    adapter = CTraderExecutionAdapter(
        make_config(ctrader_execution_enabled=True, ctrader_api_approved=True)
    )
    engine = make_engine(
        make_config(
            ctrader_execution_enabled=True,
            ctrader_api_approved=True,
            broker_routing="ctrader_only",
        ),
        adapters={"ctrader": adapter},
    )
    report = engine.submit(make_signal())

    assert report.accepted is True
    assert report.results[0].broker == "ctrader"
    positions = engine.positions()
    assert len(positions) == 1
    assert positions[0].volume == pytest.approx(0.1)
    assert positions[0].protected is True


def test_ctrader_simulation_reports_a_demo_account():
    backend = SimulatedCTraderExecutionBackend(
        make_config(ctrader_execution_enabled=True, ctrader_api_approved=True)
    )
    backend.connected = True
    account = backend.account()
    assert account["isLive"] is False

    adapter = CTraderExecutionAdapter(
        make_config(ctrader_execution_enabled=True, ctrader_api_approved=True),
        backend=backend,
    )
    info = adapter.connect()
    assert info.environment is Environment.DEMO
    assert info.is_demo is True


def test_a_simulated_session_refuses_to_invent_an_account():
    """Article 4.1: no account id is manufactured for a fill.

    The backend used to answer with a shared ``123456`` when nothing was
    configured, which attributed a fill to an account that does not exist.
    """

    config = make_config(
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_account_id="",
    )
    backend = SimulatedCTraderExecutionBackend(config)
    backend.connected = True

    with pytest.raises(BrokerNotConfigured) as refused:
        backend.account()
    assert refused.value.code == "CTRADER_ACCOUNT_ID_MISSING"

    # The order is refused before anything is recorded, so no position is left
    # behind for an account that was never named.
    with pytest.raises(BrokerNotConfigured):
        backend.send_new_order(
            {
                "payload": {
                    "symbolId": 1,
                    "orderType": "MARKET",
                    "tradeSide": "BUY",
                    "volume": 10_000_000,
                    "clientOrderId": "sg-unnamed",
                    "relativeStopLoss": 2000,
                }
            }
        )
    assert backend.positions() == []


def test_every_simulated_event_is_attributed_to_the_configured_account():
    """A fill, an amendment, a close and a cancel all name the same account."""

    config = make_config(
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_account_id="99000123",
    )
    backend = SimulatedCTraderExecutionBackend(config)
    backend.connected = True

    assert backend.account()["ctidTraderAccountId"] == 99000123

    filled = backend.send_new_order(
        {
            "payload": {
                "symbolId": 1,
                "orderType": "MARKET",
                "tradeSide": "BUY",
                "volume": 10_000_000,
                "clientOrderId": "sg-attributed",
                "relativeStopLoss": 2000,
            }
        }
    )
    position_id = filled["position"]["positionId"]
    assert filled["ctidTraderAccountId"] == 99000123

    placed = backend.send_new_order(
        {
            "payload": {
                "symbolId": 1,
                "orderType": "LIMIT",
                "tradeSide": "BUY",
                "volume": 10_000_000,
                "clientOrderId": "sg-pending",
                "stopLoss": 1.0900,
                "limitPrice": 1.0950,
            }
        }
    )
    assert placed["ctidTraderAccountId"] == 99000123

    # The simulator records fills as positions; cancel applies to the order the
    # adapter named, so seed one the way a pending order would appear.
    pending_id = placed["order"]["orderId"]
    backend._orders[pending_id] = {"orderId": pending_id}
    cancelled = backend.cancel_order({"payload": {"orderId": pending_id}})
    assert cancelled["ctidTraderAccountId"] == 99000123

    amended = backend.amend_stop_take_profit(
        {"payload": {"positionId": position_id, "stopLoss": 1.0950}}
    )
    assert amended["ctidTraderAccountId"] == 99000123

    closed = backend.close_position(
        {"payload": {"positionId": position_id, "volume": 10_000_000}}
    )
    assert closed["ctidTraderAccountId"] == 99000123

    # The adapter reports the same identity it opened the session with.
    adapter = CTraderExecutionAdapter(config, backend=backend)
    assert adapter.connect().masked_account.endswith("0123")


# --- persistence ----------------------------------------------------
def test_the_database_ledger_refuses_a_duplicate_reservation():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    entry = LedgerEntry(
        client_order_id="sg-duplicate",
        broker="mt5",
        symbol="EURUSD",
        signal_id="sig",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    assert DatabaseExecutionStore(factory).reserve(entry) is True
    # A second store instance is a new process after a restart.
    assert DatabaseExecutionStore(factory).reserve(entry) is False

    stored = DatabaseExecutionStore(factory).get("mt5", "sg-duplicate")
    assert stored is not None
    assert stored.symbol == "EURUSD"


def test_the_database_ledger_persists_the_sized_volume_and_bracket():
    """A reservation has no size yet; the audited row must gain it after sizing.

    The engine reserves the idempotency row *before* the risk gate runs, so the
    row is created with zero volume and no bracket.  If the update dropped the
    sized request the ledger would report every demo order as 0.00 lots while
    the broker held a real position.
    """

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    store = DatabaseExecutionStore(factory)

    now = datetime.now(timezone.utc)
    reserved = LedgerEntry(
        client_order_id="sg-sized",
        broker="ctrader",
        symbol="EURUSD",
        signal_id="sig",
        side="sell",
        status="reserved",
        mode="demo",
        created_at=now,
        updated_at=now,
    )
    assert store.reserve(reserved) is True
    assert store.get("ctrader", "sg-sized").volume == 0.0

    request = OrderRequest(
        client_order_id="sg-sized",
        signal_id="sig",
        symbol="EURUSD",
        side=OrderSide.SELL,
        volume=0.07,
        stop_price=1.08416,
        target_price=1.07914,
        reference_price=1.08216,
    )
    result = OrderResult(
        broker="ctrader",
        client_order_id="sg-sized",
        status=OrderStatus.FILLED,
        accepted=True,
        broker_order_id="53796120",
        filled_volume=0.07,
        average_price=1.08216,
        raw={"position": {"positionId": 44763112}},
    )
    store.update(
        LedgerEntry.from_request(request, broker="ctrader", mode="demo").with_result(
            result
        )
    )

    stored = store.get("ctrader", "sg-sized")
    assert stored is not None
    assert stored.volume == pytest.approx(0.07)
    assert stored.stop_price == pytest.approx(1.08416)
    assert stored.target_price == pytest.approx(1.07914)
    assert stored.status == OrderStatus.FILLED.value
    assert stored.filled_volume == pytest.approx(0.07)
    # The position id is what a later close or reconcile matches on.
    assert stored.request["position_id"] == "44763112"


def test_unknown_instruments_are_refused_not_guessed():
    adapter = MT5Adapter(make_config())
    adapter.connect()
    #: An index is not modelled here, and the adapter refuses rather than
    #: inventing a contract size for it.
    with pytest.raises(BrokerRejected):
        adapter.instrument("US500")

    #: Gold *is* modelled, and the simulated terminal advertises its real lot
    #: size — 100 ounces, not the FX 100,000 — because per-account sizing reads
    #: this contract size back.
    gold = adapter.instrument("XAUUSD")
    assert gold.contract_size == pytest.approx(100.0)
    assert gold.digits == 2


def test_reconciliation_closes_the_ledger_when_the_broker_closed_the_position(
    clean_db, durable_audit_db
):
    """A broker-side stop/target must not leave a phantom open ledger row.

    The tracker is the authority for a position that disappeared: when it reports
    the close, reconciliation closes the matching ledger row instead of logging the
    same ``reconcile_mismatch`` on every poll.
    """

    from app.execution.tracker import PositionTracker

    engine = make_engine()
    engine.tracker = PositionTracker()
    report = engine.submit(make_signal())
    assert report.accepted, report.to_dict()
    position = engine.positions()[0]

    engine.adapters["mt5"].close_position(position.position_id)
    reconciliation = engine.reconcile("mt5")

    entry = engine.store.get("mt5", report.results[0].client_order_id)
    assert entry.status == "closed"
    assert reconciliation.local_only == ()
    assert reconciliation.clean is True
    events = engine.events.for_order("mt5", entry.client_order_id)
    assert any(
        event.stage == "reconciliation" and event.code == "POSITION_CLOSED"
        for event in events
    )


def test_an_expired_signal_is_refused_before_any_reservation():
    from dataclasses import replace

    engine = make_engine()
    expired = replace(
        make_signal(),
        expires_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )

    report = engine.submit(expired)

    assert report.accepted is False
    assert report.rejections[0].code == "SIGNAL_EXPIRED"
    assert engine.store.recent(10) == []
    assert engine.positions() == []


def test_reconcile_closes_a_phantom_ledger_row_absent_from_the_broker(clean_db):
    """The measured incident: rows 21/23 stayed ``submitted`` after the broker
    position was gone, so every scheduler tick reported a mismatch."""

    from datetime import datetime, timezone

    from app.execution.state import LedgerEntry
    from app.execution.tracker import PositionTracker

    engine = make_engine()
    engine.tracker = PositionTracker()
    now = datetime.now(timezone.utc)
    engine.store.reserve(
        LedgerEntry(
            client_order_id="sg-phantom",
            broker="mt5",
            symbol="EURUSD",
            status="submitted",
            broker_order_id="9999",
            request={"position_id": "9999"},
            created_at=now,
            updated_at=now,
        )
    )

    reconciliation = engine.reconcile("mt5")

    assert engine.store.get("mt5", "sg-phantom").status == "closed"
    assert reconciliation.local_only == ()
