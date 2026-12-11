"""The signal-to-order driver: every gate it must refuse on.

The engine, the market-data service and the strategy are injected, so no socket
is opened and no broker is contacted.  These tests pin the contract that a
cycle can only ever reach ``engine.submit`` when the separate autotrade opt-in,
the execution authorisation, a connected broker, a released kill switch and
genuine fresh data all agree.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from app.broker.errors import ExecutionDisabled
from app.config import Settings
from app.execution import autotrade
from app.execution.autotrade import run_cycle


def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        symbols="EURUSD,GBPUSD",
        timeframes="M5,H1",
        default_symbol="EURUSD",
        default_timeframe="H1",
        max_data_age_multiple=3.0,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_client_id="client-id",
        ctrader_client_secret="secret",
        ctrader_access_token="token",
        ctrader_account_id="1234567",
        ctrader_symbol_ids="EURUSD=1,GBPUSD=2",
        ctrader_execution_enabled=True,
        ctrader_execution_simulated=False,
        ctrader_demo_autotrade_enabled=True,
        execution_layer_enabled=True,
        execution_environment="demo",
        broker_routing="ctrader_only",
    )
    values.update(overrides)
    return Settings(**values)


class FakeAuthorisation:
    def __init__(self, permitted: bool = True, code: str = "EXECUTION_LAYER_DISABLED"):
        self.permitted = permitted
        self.code = code

    def require(self, mode) -> None:
        if not self.permitted:
            raise ExecutionDisabled("the layer is off", code=self.code)


class FakeAdapter:
    is_connected = True


class FakeReport:
    def __init__(self, accepted: bool = True):
        self.accepted = accepted
        self.results = (object(),) if accepted else ()

    def to_dict(self) -> dict:
        return {"accepted": self.accepted, "results": [], "rejections": []}


class FakePreview:
    def __init__(self, *, approved: bool = True, lots: float = 0.01, reasons=(), codes=()):
        self.approved = approved
        self.reasons = tuple(reasons)
        self.codes = tuple(codes)
        self.sizing = None if lots is None else type("Sizing", (), {"lots": lots})()


class FakeEngine:
    preview_lots = 0.01

    def __init__(self, *, permitted: bool = True, connected: bool = True, halted: bool = False):
        self.authorisation = FakeAuthorisation(permitted)
        self.adapters = {"ctrader": FakeAdapter() if connected else FakeAdapter()}
        if not connected:
            self.adapters["ctrader"].is_connected = False
        self.halted = halted
        self.halt_reason = "unit-test" if halted else ""
        self.submitted: list = []

    def submit(self, signal):
        self.submitted.append(signal)
        return FakeReport(True)

    def risk_preview(self, signal, broker=None):
        return FakePreview(lots=self.preview_lots)

    def manage(self, broker, rules=None, *, now=None):
        return []

    def reconcile(self, broker, local_positions=None):
        return None


class FakeBundle:
    def __init__(
        self,
        rows: int = 400,
        synthetic: bool = False,
        age: float | None = 30.0,
        source: str = "ctrader",
    ) -> None:
        self.frame = pd.DataFrame(
            {
                "time": pd.date_range(
                    "2025-01-01", periods=rows, freq="h", tz="UTC"
                ),
                "open": 1.1,
                "high": 1.11,
                "low": 1.09,
                "close": 1.1,
                "volume": 1.0,
                "source": source,
            }
        )
        self.is_synthetic = synthetic
        self.source = source
        self.quality = {"last_bar_age_minutes": age, "missing_bars": 0}


class FakeStrategy:
    required_history = 50

    def __init__(self, signal=None):
        self._signal = signal

    def prepare(self, frame):
        return frame

    def evaluate(self, frame):
        return self._signal


def signal():
    from app.strategies.base import TradeSignal

    entry = 1.10000
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=datetime(2025, 6, 2, 10, tzinfo=timezone.utc),
        entry_price=entry,
        stop_price=entry - 0.0045,
        target_price=entry + 0.0090,
        atr=0.0030,
        rsi=55.0,
        adx=28.0,
        reasons=("unit-test",),
    )


def run(engine, monkeypatch, bundle=None, strategy=None, **overrides):
    monkeypatch.setattr(
        autotrade,
        "MarketDataService",
        lambda session, cfg: type(
            "Market", (), {"get_candles": lambda self, *a, **k: bundle or FakeBundle()}
        )(),
    )
    monkeypatch.setattr(autotrade, "build_strategy", lambda: strategy or FakeStrategy())
    return run_cycle(engine, session=None, config=config(**overrides))


def test_the_driver_is_off_unless_it_is_switched_on_separately(monkeypatch):
    engine = FakeEngine()
    result = run(engine, monkeypatch, ctrader_demo_autotrade_enabled=False)

    assert result["executed"] is False
    assert result["orders_submitted"] == 0
    assert result["reason"] == "AUTOTRADE_DISABLED"
    assert engine.submitted == []


def test_an_unauthorised_execution_layer_is_refused(monkeypatch):
    engine = FakeEngine(permitted=False)
    result = run(engine, monkeypatch)

    assert result["executed"] is False
    assert result["orders_submitted"] == 0
    assert engine.submitted == []


def test_a_disconnected_broker_cannot_generate_an_order(monkeypatch):
    engine = FakeEngine(connected=False)
    result = run(engine, monkeypatch)

    assert result["reason"] == "BROKER_NOT_CONNECTED"
    assert engine.submitted == []


def test_the_kill_switch_stops_the_driver(monkeypatch):
    engine = FakeEngine(halted=True)
    result = run(engine, monkeypatch)

    assert result["reason"] == "KILL_SWITCH"
    assert engine.submitted == []


def test_a_synthetic_feed_is_never_traded(monkeypatch):
    engine = FakeEngine()
    result = run(engine, monkeypatch, bundle=FakeBundle(synthetic=True, source="synthetic"))

    assert result["reason"] == "SYNTHETIC_DATA"
    assert engine.submitted == []


def test_a_stale_bar_is_never_traded(monkeypatch):
    engine = FakeEngine()
    result = run(engine, monkeypatch, bundle=FakeBundle(age=600.0))

    assert result["reason"] == "STALE_DATA"
    assert result["orders_submitted"] == 0
    assert engine.submitted == []


def test_a_bar_with_no_measurable_age_is_refused(monkeypatch):
    engine = FakeEngine()
    result = run(engine, monkeypatch, bundle=FakeBundle(age=None))

    assert result["reason"] == "STALE_DATA"
    assert engine.submitted == []


def test_no_signal_means_no_order(monkeypatch):
    engine = FakeEngine()
    result = run(engine, monkeypatch, strategy=FakeStrategy(None))

    assert result["reason"] == "NO_SIGNAL"
    assert result["executed"] is False
    assert engine.submitted == []


def test_too_few_bars_are_refused_before_the_strategy_runs(monkeypatch):
    engine = FakeEngine()
    result = run(engine, monkeypatch, bundle=FakeBundle(rows=20))

    assert result["reason"] == "INSUFFICIENT_HISTORY"
    assert engine.submitted == []


def test_an_unsupported_symbol_is_refused(monkeypatch):
    engine = FakeEngine()
    result = run_cycle(engine, session=None, symbol="XAUUSD", config=config(ctrader_demo_autotrade_enabled=True))

    assert result["reason"] == "UNSUPPORTED_SYMBOL"
    assert engine.submitted == []


def test_a_fresh_genuine_bar_reaches_the_engine(monkeypatch):
    engine = FakeEngine()
    the_signal = signal()
    result = run(engine, monkeypatch, strategy=FakeStrategy(the_signal))

    assert result["executed"] is True
    assert result["reason"] == "SUBMITTED"
    assert result["orders_submitted"] == 1
    submitted = engine.submitted[0]
    assert submitted.strategy == the_signal.strategy
    assert submitted.entry_price == the_signal.entry_price
    assert submitted.stop_price == the_signal.stop_price
    assert submitted.target_price == the_signal.target_price
    # Provenance is attached before submission, so the order is traceable.
    assert submitted.signal_id.startswith("ema_trend_rsi_adx:EURUSD:H1:")
    assert submitted.expires_at is not None
    assert result["signal"]["direction"] == "BUY"
    assert result["last_bar_age_minutes"] == pytest.approx(30.0)


def test_the_opt_in_cannot_be_set_without_the_orders_scope():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        config(ctrader_demo_autotrade_enabled=True, ctrader_execution_enabled=False)
    with pytest.raises(ValidationError):
        config(ctrader_demo_autotrade_enabled=True, ctrader_api_approved=False)
    with pytest.raises(ValidationError):
        config(
            ctrader_demo_autotrade_enabled=True,
            ctrader_is_demo=False,
            ctrader_execution_simulated=True,
        )
    with pytest.raises(ValidationError):
        config(ctrader_demo_autotrade_enabled=True, execution_environment="live")


# --- manual demo ticket -------------------------------------------------
class QuotingAdapter:
    is_connected = True

    def __init__(self, bid: float = 1.10000, ask: float = 1.10012):
        self.bid = bid
        self.ask = ask

    def quote(self, symbol):
        class Q:
            pass

        q = Q()
        q.bid, q.ask = self.bid, self.ask
        return q


class TicketEngine(FakeEngine):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.adapters = {"ctrader": QuotingAdapter()}
        self.closed: list = []

    def close_position(self, broker, position_id, volume=None):
        self.closed.append((broker, position_id))

        class Result:
            accepted = True

            def to_dict(self):
                return {"accepted": True, "status": "filled"}

        return Result()


def ticket(engine, **overrides):
    payload = dict(
        symbol="EURUSD",
        side="BUY",
        stop_pips=20,
        confirmation="demo",
        config=config(),
    )
    payload.update(overrides)
    return autotrade.submit_ticket(engine, **payload)


def test_a_ticket_is_refused_while_demo_orders_are_disabled():
    engine = TicketEngine()
    result = ticket(engine, config=config(ctrader_demo_autotrade_enabled=False))

    assert result["executed"] is False
    assert result["reason"] == "AUTOTRADE_DISABLED"
    assert engine.submitted == []


def test_a_ticket_needs_a_typed_confirmation():
    engine = TicketEngine()
    result = ticket(engine, confirmation="yes")

    assert result["reason"] == "CONFIRMATION_REQUIRED"
    assert engine.submitted == []


def test_a_ticket_needs_a_connected_broker():
    engine = TicketEngine(connected=False)
    engine.adapters["ctrader"].is_connected = False
    result = ticket(engine)

    assert result["reason"] == "BROKER_NOT_CONNECTED"
    assert engine.submitted == []


def test_a_ticket_cannot_bypass_the_kill_switch():
    engine = TicketEngine(halted=True)
    result = ticket(engine)

    assert result["reason"] == "KILL_SWITCH"
    assert engine.submitted == []


def test_a_ticket_cannot_bypass_the_authorisation_gate():
    engine = TicketEngine(permitted=False)
    result = ticket(engine)

    assert result["executed"] is False
    assert engine.submitted == []


def test_a_ticket_rejects_a_bad_side_or_stop():
    engine = TicketEngine()
    assert ticket(engine, side="HOLD")["reason"] == "INVALID_SIDE"
    assert ticket(engine, stop_pips=0)["reason"] == "INVALID_STOP"
    assert ticket(engine, stop_pips=9999)["reason"] == "INVALID_STOP"
    assert engine.submitted == []


def test_a_ticket_sends_a_bracketed_signal_sized_by_the_gate():
    engine = TicketEngine()
    result = ticket(engine, side="BUY", stop_pips=20, reward_risk=2.0)

    assert result["executed"] is True
    assert engine.submitted, "the engine must receive a signal"
    sent = engine.submitted[0]
    # The operator chose the stop distance; the entry is the broker's ask.
    assert sent.entry_price == pytest.approx(1.10012)
    assert sent.stop_price == pytest.approx(1.10012 - 0.0020)
    # The target carries a two-tick margin so the engine's re-derivation cannot
    # round a 2.0R request below the configured minimum.
    assert sent.target_price >= 1.10012 + 0.0040
    assert sent.direction == "BUY"
    # No volume travels in the request: the risk gate decides it.
    assert result["signal"]["strategy"] == "manual_demo_ticket"


def test_a_sell_ticket_brackets_below_the_bid():
    engine = TicketEngine()
    ticket(engine, side="SELL", stop_pips=15)

    sent = engine.submitted[0]
    assert sent.entry_price == pytest.approx(1.10000)
    assert sent.stop_price == pytest.approx(1.10000 + 0.0015)


def test_closing_a_demo_position_needs_a_confirmation_and_calls_the_broker():
    engine = TicketEngine()

    refused = autotrade.close_demo_position(engine, position_id="9001", confirmation="")
    assert refused["reason"] == "CONFIRMATION_REQUIRED"
    assert engine.closed == []

    closed = autotrade.close_demo_position(engine, position_id="9001", confirmation="demo")
    assert closed["executed"] is True
    assert engine.closed == [("ctrader", "9001")]


def test_execution_enums_are_understood_as_numbers_or_names():
    """The proxy sends numeric enums in JSON; the decoder must accept both."""

    from app.broker.ctrader_orders import (
        decode_execution_event,
        order_type_name,
        trade_side_name,
    )

    assert trade_side_name(1) == "BUY"
    assert trade_side_name("2") == "SELL"
    assert trade_side_name("BUY") == "BUY"
    assert order_type_name(1) == "MARKET"
    assert order_type_name("LIMIT") == "LIMIT"

    decoded = decode_execution_event(
        {
            "ctidTraderAccountId": 1,
            "executionType": 3,  # ORDER_FILLED
            "order": {"orderId": 7, "clientOrderId": "sg-1", "executedVolume": 1_000_000},
            "deal": {"executionPrice": 1.08177},
        },
        lot_size_cents=10_000_000,
    )
    assert decoded["status"].value == "filled"
    assert decoded["filled_volume"] == pytest.approx(0.1)
    assert decoded["client_order_id"] == "sg-1"

    accepted = decode_execution_event({"executionType": "2", "order": {}})
    assert accepted["status"].value == "submitted"


def test_a_one_pip_stop_is_refused_before_the_broker_is_contacted():
    engine = TicketEngine()
    result = ticket(engine, stop_pips=1)

    assert result["reason"] == "STOP_TOO_TIGHT"
    assert engine.submitted == []


def test_a_ticket_above_the_hard_lot_ceiling_is_refused():
    engine = TicketEngine()
    engine.preview_lots = 0.9
    result = ticket(engine, stop_pips=5, config=config(ctrader_demo_max_ticket_lots=0.5))

    assert result["reason"] == "TICKET_TOO_LARGE"
    assert result["risk"]["lots"] == pytest.approx(0.9)
    assert engine.submitted == [], "nothing may reach the broker"


def test_a_risk_rejection_never_reaches_the_broker():
    engine = TicketEngine()
    engine.risk_preview = lambda signal, broker=None: FakePreview(
        approved=False, lots=None, reasons=("spread too wide",), codes=("SPREAD",)
    )
    result = ticket(engine)

    assert result["reason"] == "RISK_LIMIT"
    assert "spread too wide" in result["detail"]
    assert engine.submitted == []
