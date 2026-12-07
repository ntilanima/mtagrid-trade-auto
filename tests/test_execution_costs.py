"""Realised commission, swap and profit — and where "unknown" must stay unknown.

The rule under test: an amount the broker did not report is ``None`` from the
adapter, ``NULL`` in the database and ``—`` in the console. A zero is only ever
shown when the broker said zero.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.broker.ctrader_execution import CTraderExecutionAdapter
from app.broker.ctrader_orders import decode_execution_event
from app.broker.errors import BrokerUnavailable
from app.broker.mt5 import MT5Adapter, MT5BridgeBackend, SimulatedMT5Backend
from app.broker.models import OrderSide, TradeRecord
from app.config import Settings
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.engine import ExecutionEngine
from app.execution.events import build_timeline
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
        ctrader_account_id="99000123",
    )
    values.update(overrides)
    return Settings(**values)


def signal() -> TradeSignal:
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME,
        entry_price=1.1,
        stop_price=1.0955,
        target_price=1.109,
        atr=0.003,
        rsi=55.0,
        adx=28.0,
        reasons=("costs-test",),
    )


def build_engine(config=None, *, backend=None):
    config = config or make_config()
    adapter = (
        MT5Adapter(config, backend=backend) if backend is not None else MT5Adapter(config)
    )
    adapter.connect()
    return ExecutionEngine(
        {"mt5": adapter},
        store=DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
    )


# --- the model ----------------------------------------------------------
def test_a_trade_record_never_aggregates_an_unknown_profit() -> None:
    record = TradeRecord(
        broker="mt5",
        position_id="1",
        symbol="EURUSD",
        side=OrderSide.BUY,
        volume=0.1,
        price=1.1,
        profit=None,
        commission=-1.5,
        swap=-0.2,
    )
    assert record.net is None  # a total without the profit is not a total

    known = TradeRecord(
        broker="mt5",
        position_id="1",
        symbol="EURUSD",
        side=OrderSide.BUY,
        volume=0.1,
        price=1.1,
        profit=12.5,
        commission=-1.5,
        swap=-0.2,
        fee=0.0,
    )
    assert known.net == pytest.approx(10.8)
    assert known.to_dict()["net"] == pytest.approx(10.8)


# --- cTrader decoding ---------------------------------------------------
def test_ctrader_commission_is_scaled_only_when_the_scale_is_known() -> None:
    payload = {
        "executionType": "ORDER_FILLED",
        "moneyDigits": 2,
        "order": {"orderId": 1, "executedVolume": 1_000_000},
        "deal": {"executionPrice": 1.1001, "commission": -350},
    }
    decoded = decode_execution_event(payload, lot_size_cents=10_000_000)
    assert decoded["commission"] == pytest.approx(-3.50)

    unscaled = dict(payload)
    unscaled.pop("moneyDigits")
    assert decode_execution_event(unscaled)["commission"] is None


def test_the_ctrader_adapter_refuses_to_invent_costs_without_a_session() -> None:
    """No session means no history — never a fabricated zero."""

    from app.broker.errors import BrokerConnectionError

    adapter = CTraderExecutionAdapter(
        make_config(
            broker_routing="ctrader_only",
            ctrader_execution_enabled=True,
            ctrader_api_approved=True,
        )
    )
    with pytest.raises(BrokerConnectionError):
        adapter.trade_history()


# --- MT5 ----------------------------------------------------------------
def test_positions_carry_the_costs_the_terminal_reports() -> None:
    adapter = MT5Adapter(make_config())
    adapter.connect()
    backend = adapter._backend
    backend._positions[1] = {
        "ticket": 1,
        "symbol": "EURUSD",
        "type": 0,
        "volume": 0.1,
        "price_open": 1.1,
        "sl": 1.095,
        "tp": None,
        "time": 1_764_000_000,
        "profit": 4.0,
        "swap": -0.35,
        "commission": -0.70,
        "comment": "",
    }
    position = adapter.positions()[0]
    assert position.commission == pytest.approx(-0.70)
    assert position.swap == pytest.approx(-0.35)
    assert position.to_dict()["commission"] == pytest.approx(-0.70)

    # A terminal that says nothing leaves them unknown, not zero.
    backend._positions[1].pop("commission")
    backend._positions[1].pop("swap")
    bare = adapter.positions()[0]
    assert bare.commission is None
    assert bare.swap is None
    assert bare.to_dict()["commission"] is None


def test_the_bridge_history_reaches_the_adapter_as_trade_records(monkeypatch) -> None:
    config = make_config(
        mt5_simulated=False,
        mt5_bridge_url="http://bridge.internal:8765",
        mt5_bridge_token="bridge-token",
        mt5_timeout_seconds=2.0,
        mt5_max_retries=0,
    )
    deals = [
        {
            "ticket": 11,
            "position_id": 4_711,
            "symbol": "EURUSD",
            "type": 1,  # a sell deal
            "volume": 0.1,
            "price": 1.1042,
            "profit": 12.5,
            "commission": -0.7,
            "swap": -0.2,
            "fee": 0.0,
            "time": 1_764_000_000,
            "comment": "bridge-close",
        }
    ]

    monkeypatch.setattr(httpx, "request", lambda *a, **k: httpx.Response(200, json=deals))
    adapter = MT5Adapter(config)
    adapter._account = adapter._account_from(
        {"login": 1, "balance": 1000, "equity": 1000, "currency": "USD", "is_demo": True}
    )
    records = adapter.trade_history(days=3)

    assert len(records) == 1
    record = records[0]
    assert record.position_id == "4711"
    assert record.side is OrderSide.SELL
    assert record.volume == pytest.approx(0.1)
    assert record.profit == pytest.approx(12.5)
    assert record.commission == pytest.approx(-0.7)
    assert record.swap == pytest.approx(-0.2)
    assert record.net == pytest.approx(11.6)


def test_a_bridge_that_cannot_report_history_is_not_invented(monkeypatch) -> None:
    config = make_config(
        mt5_simulated=False,
        mt5_bridge_url="http://bridge.internal:8765",
        mt5_bridge_token="bridge-token",
        mt5_timeout_seconds=1.0,
        mt5_max_retries=0,
    )
    monkeypatch.setattr(
        httpx, "request", lambda *a, **k: httpx.Response(500, json={"detail": "down"})
    )
    adapter = MT5Adapter(config)
    with pytest.raises(BrokerUnavailable):
        adapter.trade_history(days=1)


# --- the engine persists what the broker said ---------------------------
def test_a_close_persists_the_realised_costs(clean_db) -> None:
    backend = SimulatedMT5Backend(make_config())
    engine = build_engine(backend=backend)
    report = engine.submit(signal())
    result = report.results[0]

    # Move the simulated market so the close realises a profit.
    backend.set_price("EURUSD", 1.1060)
    engine.close_position("mt5", result.broker_order_id)

    entry = engine.store.get("mt5", result.client_order_id)
    assert entry.status == "closed"
    assert entry.profit is not None and entry.profit > 0
    assert entry.commission is not None and entry.commission < 0
    assert entry.swap is not None

    events = engine.events.for_order("mt5", result.client_order_id)
    closure = events[-1]
    assert closure.stage == "closure"
    assert closure.detail["profit"] == pytest.approx(entry.profit)
    assert closure.detail["commission"] == pytest.approx(entry.commission)


def test_an_adapter_that_cannot_report_costs_leaves_them_null(clean_db) -> None:
    engine = build_engine()
    # A terminal whose history says nothing (cTrader, or an MT5 deal not yet
    # visible) must not be turned into a zero.
    engine.adapters["mt5"].trade_history = lambda days=7: []

    report = engine.submit(signal())
    result = report.results[0]
    engine.close_position("mt5", result.broker_order_id)

    entry = engine.store.get("mt5", result.client_order_id)
    assert entry.status == "closed"
    assert entry.profit is None
    assert entry.commission is None
    assert entry.swap is None


def test_a_history_failure_does_not_fail_the_close(clean_db) -> None:
    engine = build_engine()

    def boom(days=7):
        raise RuntimeError("history endpoint down")

    engine.adapters["mt5"].trade_history = boom

    report = engine.submit(signal())
    result = report.results[0]
    closed = engine.close_position("mt5", result.broker_order_id)

    assert closed.accepted is True
    assert engine.store.get("mt5", result.client_order_id).status == "closed"


def test_the_timeline_exposes_the_realised_costs(clean_db) -> None:
    backend = SimulatedMT5Backend(make_config())
    engine = build_engine(backend=backend)
    report = engine.submit(signal())
    result = report.results[0]
    backend.set_price("EURUSD", 1.1060)
    engine.close_position("mt5", result.broker_order_id)

    entry = engine.store.get("mt5", result.client_order_id)
    timeline = build_timeline(
        entry.to_dict(), engine.events.for_order("mt5", result.client_order_id)
    )

    assert timeline["commission"] == pytest.approx(entry.commission)
    assert timeline["swap"] == pytest.approx(entry.swap)
    assert timeline["profit"] == pytest.approx(entry.profit)
    assert timeline["status"] == "closed"


def test_a_legacy_row_reports_unknown_costs_as_null(clean_db) -> None:
    from app.execution.state import LedgerEntry

    now = datetime.now(timezone.utc)
    entry = LedgerEntry(
        client_order_id="sg-legacy-costs",
        broker="mt5",
        symbol="EURUSD",
        side="buy",
        status="filled",
        volume=0.1,
        created_at=now,
        updated_at=now,
    )
    engine = build_engine()
    engine.store.reserve(entry)

    timeline = build_timeline(
        engine.store.get("mt5", "sg-legacy-costs").to_dict(), []
    )
    assert timeline["commission"] is None
    assert timeline["swap"] is None
    assert timeline["profit"] is None
    assert timeline["derived_from_ledger"] is True

