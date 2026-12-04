"""Per-account submission: the shared gate, the ledger and idempotency."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

import pytest

from app.broker.base import BrokerAdapter
from app.broker.errors import BrokerRejected
from app.broker.models import (
    AccountInfo,
    Environment,
    InstrumentSpec,
    OrderRequest,
    OrderResult,
    OrderStatus,
    Position,
    Quote,
)
from app.config import Settings
from app.execution.account_engine import (
    AccountExecutionEngine,
    deterministic_client_order_id,
)
from app.execution.control import InMemoryExecutionControl
from app.execution.state import InMemoryExecutionStore
from app.risk.gate import RiskContext
from app.strategies.base import TradeSignal

ACCOUNT = "8f14e45f-ceea-467a-9a2f-1b1c2d3e4f50"


def settings(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        risk_per_trade_pct=0.25,
        min_reward_risk=1.5,
        max_spread_pips=2.0,
        max_open_positions=3,
        max_lot_size=5.0,
        min_lot_size=0.01,
        lot_step=0.01,
    )
    values.update(overrides)
    return Settings(**values)


def signal(*, bar: datetime | None = None, direction: str = "BUY") -> TradeSignal:
    entry = 1.1000
    stop = 1.0950 if direction == "BUY" else 1.1050
    target = 1.1100 if direction == "BUY" else 1.0900
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction=direction,
        bar_time=bar or datetime(2026, 1, 5, 10, tzinfo=timezone.utc),
        entry_price=entry,
        stop_price=stop,
        target_price=target,
        atr=0.0012,
        rsi=58.0,
        adx=27.0,
    )


def context(**overrides) -> RiskContext:
    values = dict(
        equity=10_000.0,
        starting_balance=10_000.0,
        open_positions=0,
        open_risk_amount=0.0,
        day_realized_pnl=0.0,
        trades_today=0,
        symbol_has_open_position=False,
        spread_pips=0.8,
        peak_equity=10_000.0,
        week_realized_pnl=0.0,
        month_realized_pnl=0.0,
        consecutive_losses=0,
        open_symbols=(),
    )
    values.update(overrides)
    return RiskContext(**values)


class FakeAdapter(BrokerAdapter):
    name = "mt5"

    def __init__(self) -> None:
        self.submitted: list[OrderRequest] = []
        self.fail: Exception | None = None

    # --- required interface -------------------------------------------
    @property
    def environment(self) -> Environment:
        return Environment.DEMO

    @property
    def is_connected(self) -> bool:
        return True

    def connect(self) -> AccountInfo:
        return self.account_info()

    def disconnect(self) -> None:
        return None

    def account_info(self) -> AccountInfo:
        return AccountInfo(
            broker="mt5",
            account_id="1234567",
            currency="USD",
            balance=10_000.0,
            equity=10_000.0,
            environment=Environment.DEMO,
            is_demo=True,
        )

    def instruments(self) -> dict[str, InstrumentSpec]:
        return {
            "EURUSD": InstrumentSpec(
                broker="mt5",
                symbol="EURUSD",
                broker_symbol="EURUSD",
                digits=5,
                pip_size=0.0001,
                contract_size=100_000.0,
                volume_min=0.01,
                volume_max=50.0,
                volume_step=0.01,
            )
        }

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        return {"EURUSD": Quote(symbol="EURUSD", bid=1.0999, ask=1.1001)}

    def positions(self) -> list[Position]:
        return []

    def pending_orders(self) -> list[Position]:
        return []

    def _submit(self, request: OrderRequest) -> OrderResult:
        if self.fail is not None:
            raise self.fail
        self.submitted.append(request)
        return OrderResult(
            broker="mt5",
            client_order_id=request.client_order_id,
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id="4321",
            filled_volume=request.volume,
            average_price=request.reference_price,
        )

    def modify_position(self, position_id, *, stop_price=None, target_price=None):
        raise NotImplementedError

    def close_position(self, position_id, volume=None):
        raise NotImplementedError

    def cancel_order(self, order_id):
        raise NotImplementedError

    def order_result(self, client_order_id):
        return None


def engine(*, store=None, control=None, adapter=None, config=None):
    return AccountExecutionEngine(
        adapter or FakeAdapter(),
        ACCOUNT,
        store=store or InMemoryExecutionStore(),
        control=control or InMemoryExecutionControl(),
        config=config or settings(),
    )


def test_an_approved_signal_is_reserved_and_submitted_once():
    adapter = FakeAdapter()
    store = InMemoryExecutionStore()
    execution = engine(store=store, adapter=adapter)

    outcome = execution.execute(signal(), context=context(), timeframe="H1")

    assert outcome.status == "filled"
    assert outcome.order_submitted is True
    assert outcome.decision is not None and outcome.decision.approved is True
    assert len(adapter.submitted) == 1
    # The shared sizer decides the volume; the engine only carries it through.
    assert 0.01 <= adapter.submitted[0].volume <= 0.05
    assert adapter.submitted[0].stop_price == 1.095
    entry = store.get("mt5", outcome.client_order_id)
    assert entry is not None and entry.account_id == ACCOUNT


def test_the_same_bar_cannot_be_submitted_twice():
    adapter = FakeAdapter()
    execution = engine(adapter=adapter)
    one = signal()

    first = execution.execute(one, context=context(), timeframe="H1")
    second = execution.execute(one, context=context(), timeframe="H1")

    assert first.status == "filled"
    assert second.status == "duplicate"
    assert second.code == "DUPLICATE_ORDER"
    assert len(adapter.submitted) == 1


def test_the_client_order_id_is_deterministic_per_account():
    one = signal()
    first_id = deterministic_client_order_id(
        account_id=ACCOUNT, signal=one, timeframe="H1", strategy="ema_trend"
    )
    again = deterministic_client_order_id(
        account_id=ACCOUNT, signal=one, timeframe="H1", strategy="ema_trend"
    )
    other_account = deterministic_client_order_id(
        account_id="00000000-0000-0000-0000-000000000000",
        signal=one,
        timeframe="H1",
        strategy="ema_trend",
    )

    assert first_id == again
    assert other_account != first_id
    assert len(first_id) == len("eng-") + 32


def test_the_risk_gate_blocks_before_the_broker_is_called():
    adapter = FakeAdapter()
    execution = engine(adapter=adapter)

    outcome = execution.execute(
        signal(), context=context(spread_pips=9.9), timeframe="H1"
    )

    assert outcome.status == "blocked"
    assert outcome.decision is not None and outcome.decision.approved is False
    assert "SPREAD" in outcome.decision.codes
    assert adapter.submitted == []


def test_a_wide_open_risk_blocks_the_trade():
    adapter = FakeAdapter()
    execution = engine(adapter=adapter, config=settings(max_open_risk_pct=0.1))

    outcome = execution.execute(
        signal(), context=context(open_risk_amount=100.0), timeframe="H1"
    )

    assert outcome.status == "blocked"
    assert adapter.submitted == []


def test_the_kill_switch_blocks_everything():
    control = InMemoryExecutionControl()
    control.halt("global", "operator halt")
    adapter = FakeAdapter()
    execution = engine(adapter=adapter, control=control)

    outcome = execution.execute(signal(), context=context(), timeframe="H1")

    assert outcome.status == "blocked"
    assert outcome.code == "KILL_SWITCH"
    assert adapter.submitted == []


def test_a_broker_refusal_is_recorded_and_not_retried():
    adapter = FakeAdapter()
    adapter.fail = BrokerRejected("market closed", code="MARKET_CLOSED")
    store = InMemoryExecutionStore()
    execution = engine(store=store, adapter=adapter)
    one = signal()

    first = execution.execute(one, context=context(), timeframe="H1")
    second = execution.execute(one, context=context(), timeframe="H1")

    assert first.status == "rejected"
    assert first.code == "MARKET_CLOSED"
    assert second.status == "duplicate"
    entry = store.get("mt5", first.client_order_id)
    assert entry is not None and entry.status == "rejected"


def test_an_unrepresentable_bracket_is_blocked_before_reservation():
    store = InMemoryExecutionStore()
    adapter = FakeAdapter()
    execution = engine(store=store, adapter=adapter)
    broken = signal()
    broken = TradeSignal(
        strategy=broken.strategy,
        symbol=broken.symbol,
        timeframe=broken.timeframe,
        direction=broken.direction,
        bar_time=broken.bar_time,
        entry_price=1.1,
        stop_price=1.095,
        target_price=1.09,  # a BUY target below the entry is not representable
        atr=0.001,
        rsi=55.0,
        adx=30.0,
    )

    outcome = execution.execute(broken, context=context(), timeframe="H1")

    assert outcome.status == "blocked"
    assert outcome.code == "INVALID_ORDER"
    assert adapter.submitted == []
    assert store.get("mt5", outcome.client_order_id) is None
