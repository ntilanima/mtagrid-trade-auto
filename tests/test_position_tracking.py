"""Reconciliation-driven position tracking and daily realised P&L.

The daily loss limit must come from something the broker reported, not from a
provider that could quietly return zero.  These tests pin down that evidence:
positions are tracked across reconciliations, and the realised figure is the
broker's own balance movement.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.broker.models import (
    AccountInfo,
    Environment,
    OrderSide,
    Position,
)
from app.broker.mt5 import MT5Adapter
from app.config import Settings
from app.db.database import Base
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.engine import ExecutionEngine
from app.execution.state import InMemoryExecutionStore
from app.execution.tracker import PositionTracker, load_equity_series
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)
OPENED = datetime(2025, 6, 2, 11, tzinfo=timezone.utc)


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
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def tracker() -> PositionTracker:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return PositionTracker(factory, make_config())


def account(balance: float, equity: float | None = None) -> AccountInfo:
    return AccountInfo(
        broker="mt5",
        account_id="1234567",
        currency="USD",
        balance=balance,
        equity=balance if equity is None else equity,
        margin_available=balance,
        environment=Environment.DEMO,
        is_demo=True,
    )


def position(
    position_id: str = "9001",
    *,
    volume: float = 0.10,
    entry: float = 1.1000,
    stop: float | None = 1.0950,
    target: float | None = 1.1090,
    side: OrderSide = OrderSide.BUY,
) -> Position:
    return Position(
        broker="mt5",
        position_id=position_id,
        symbol="EURUSD",
        side=side,
        volume=volume,
        entry_price=entry,
        stop_price=stop,
        target_price=target,
        opened_at=OPENED,
    )


def make_signal() -> TradeSignal:
    entry = 1.10000
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME,
        entry_price=entry,
        stop_price=entry - 0.0045,
        target_price=entry + 0.0090,
        atr=0.0030,
        rsi=55.0,
        adx=28.0,
        reasons=("unit-test",),
    )


def make_engine(tracker, **kwargs) -> tuple[ExecutionEngine, MT5Adapter]:
    config = make_config()
    adapter = MT5Adapter(config)
    adapter.connect()
    engine = ExecutionEngine(
        {"mt5": adapter},
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        tracker=tracker,
        **kwargs,
    )
    return engine, adapter


# --- position tracking -------------------------------------------------
def test_a_reconciled_position_is_recorded_and_stays_open(tracker):
    first = tracker.sync("mt5", [position()], account(10_000))
    assert first.opened == ("9001",)
    assert first.open_positions == 1

    second = tracker.sync("mt5", [position()], account(10_000))
    assert second.opened == ()
    assert second.closed == ()
    assert second.open_positions == 1

    rows = tracker.open_positions("mt5")
    assert len(rows) == 1
    assert rows[0]["symbol"] == "EURUSD"
    assert rows[0]["side"] == "buy"
    assert rows[0]["volume_open"] == pytest.approx(0.1)


def test_a_partial_close_is_detected_from_the_volume(tracker):
    tracker.sync("mt5", [position()], account(10_000))
    result = tracker.sync("mt5", [position(volume=0.05)], account(10_050))

    assert result.reduced == ("9001",)
    assert result.closed == ()
    row = tracker.open_positions("mt5")[0]
    assert row["volume_open"] == pytest.approx(0.05)
    assert row["closed_volume"] == pytest.approx(0.05)


def test_a_position_the_broker_closed_is_recorded_as_closed(tracker):
    tracker.sync("mt5", [position()], account(10_000))
    result = tracker.sync("mt5", [position(volume=0.10)], account(10_000))
    assert result.closed == ()

    closed = tracker.sync("mt5", [], account(9_950))
    assert len(closed.closed) == 1
    item = closed.closed[0]
    assert item.position_id == "9001"
    assert item.volume == pytest.approx(0.1)
    assert item.entry_price == pytest.approx(1.1)
    # The exit price is unknown: the broker held the position, not the engine.
    assert item.exit_price is None
    assert tracker.open_positions("mt5") == []


def test_an_engine_assisted_exit_is_attached_for_audit(tracker):
    tracker.sync("mt5", [position()], account(10_000))
    realised = tracker.record_close("mt5", "9001", 1.1050)

    # (1.1050 - 1.1000) * 0.10 lots * 100000 contract = 50 USD
    assert realised == pytest.approx(50.0)

    closed = tracker.sync("mt5", [], account(10_050))
    assert closed.closed[0].exit_price == pytest.approx(1.1050)
    assert closed.closed[0].realised_pnl == pytest.approx(50.0)


def test_tracking_survives_a_restart(tracker):
    tracker.sync("mt5", [position()], account(10_000))
    restarted = PositionTracker(tracker._session_factory, make_config())

    rows = restarted.open_positions("mt5")
    assert [row["position_id"] for row in rows] == ["9001"]


# --- realised P&L ------------------------------------------------------
def test_realised_pnl_is_the_broker_balance_delta(tracker):
    first = tracker.sync("mt5", [position()], account(10_000))
    assert first.realised_pnl == pytest.approx(0.0)

    second = tracker.sync("mt5", [], account(9_950))
    assert second.opening_balance == pytest.approx(10_000)
    assert second.realised_pnl == pytest.approx(-50.0)

    daily = tracker.daily("mt5")
    assert daily is not None
    assert daily["opening_balance"] == pytest.approx(10_000)
    assert daily["realised_pnl"] == pytest.approx(-50.0)


def test_the_daily_baseline_is_not_reset_by_a_later_sync(tracker):
    tracker.sync("mt5", [], account(10_000))
    tracker.sync("mt5", [], account(9_900))
    result = tracker.sync("mt5", [], account(9_800))

    assert result.opening_balance == pytest.approx(10_000)
    assert result.realised_pnl == pytest.approx(-200.0)


def test_floating_pnl_is_not_realised_pnl(tracker):
    # Equity fell, the balance did not: nothing has been realised yet.
    result = tracker.sync("mt5", [position()], account(10_000, equity=9_900))
    assert result.realised_pnl == pytest.approx(0.0)
    assert tracker.daily("mt5")["realised_pnl"] == pytest.approx(0.0)


def test_a_day_without_a_sync_has_no_daily_figure(tracker):
    assert tracker.daily("mt5") is None


def test_peak_equity_keeps_the_days_high_water_mark(tracker):
    tracker.sync("mt5", [], account(10_000, equity=10_000))
    tracker.sync("mt5", [], account(9_900, equity=9_900))

    daily = tracker.daily("mt5")
    assert daily["peak_equity"] == pytest.approx(10_000)
    assert daily["realised_pnl"] == pytest.approx(-100.0)


# --- the risk gate -----------------------------------------------------
def test_the_daily_loss_limit_uses_the_reconciled_balance(tracker):
    engine, adapter = make_engine(tracker)
    engine.sync("mt5")  # baseline: 10 000
    adapter._backend.balance = 9_800.0  # 200 realised loss, limit is 100

    report = engine.submit(make_signal())

    assert report.accepted is False
    assert "Daily loss limit" in report.rejections[0].message
    assert engine.store.open_entries("mt5") == []


def test_a_small_realised_loss_still_trades(tracker):
    engine, adapter = make_engine(tracker)
    engine.sync("mt5")
    adapter._backend.balance = 9_950.0  # 50 realised loss, under the limit

    report = engine.submit(make_signal())

    assert report.accepted is True
    assert report.rejections == ()
    daily = engine.daily_state()["mt5"]
    assert daily["realised_pnl"] == pytest.approx(-50.0)
    assert daily["opening_balance"] == pytest.approx(10_000)
    assert daily["source"] == "reconciled"


def test_the_reconciled_figure_wins_over_a_provider(tracker):
    engine, adapter = make_engine(
        tracker, realised_pnl_provider=lambda broker: -999.0
    )
    engine.sync("mt5")
    adapter._backend.balance = 9_950.0

    report = engine.submit(make_signal())

    # The provider says the account is ruined; the broker says it lost 50.
    assert report.accepted is True


class BrokenTracker:
    def sync(self, *args, **kwargs):
        raise RuntimeError("the database is gone")

    def daily(self, *args, **kwargs):  # pragma: no cover - not reached
        raise RuntimeError("the database is gone")


def test_a_submission_fails_closed_without_a_baseline():
    engine, adapter = make_engine(BrokenTracker())

    report = engine.submit(make_signal())

    assert report.accepted is False
    assert "baseline could not be reconciled" in report.rejections[0].message
    assert engine.store.open_entries("mt5") == []
    # Nothing reached the broker.
    assert adapter.positions() == []


def test_reconcile_reports_the_daily_figure(tracker):
    engine, _ = make_engine(tracker)
    engine.sync("mt5")
    engine.submit(make_signal())

    report = engine.reconcile("mt5")

    assert report.daily is not None
    assert report.daily["realised_pnl"] == pytest.approx(0.0)
    assert report.to_dict()["daily"]["opening_balance"] == pytest.approx(10_000)


def test_sync_refuses_a_broker_that_is_not_connected(tracker):
    config = make_config()
    adapter = MT5Adapter(config)
    engine = ExecutionEngine(
        {"mt5": adapter},
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        tracker=tracker,
    )

    with pytest.raises(Exception) as error:
        engine.sync("mt5")
    assert "not connected" in str(error.value)


# --- observed equity readings --------------------------------------------


def _series(tracker, broker: str = "mt5", environment: str = "demo"):
    return load_equity_series(
        broker,
        environment,
        session_factory=tracker._session_factory,
    )


def test_a_sync_records_the_equity_the_broker_reported(tracker):
    """A broker equity curve needs readings: a deposit leaves no ledger row."""

    tracker.sync("mt5", [], account(10_000, 10_120), now=OPENED)

    series = _series(tracker)

    assert len(series) == 1
    assert series[0]["balance"] == 10_000.0
    assert series[0]["equity"] == 10_120.0
    assert series[0]["at"].startswith("2025-06-02")


def test_readings_are_throttled_but_follow_the_account(tracker):
    tracker.sync("mt5", [], account(10_000), now=OPENED)
    # Inside the throttle window: a second call the same minute adds nothing.
    tracker.sync("mt5", [], account(10_050), now=OPENED + timedelta(seconds=30))
    assert len(_series(tracker)) == 1

    tracker.sync("mt5", [], account(10_050), now=OPENED + timedelta(seconds=90))

    series = _series(tracker)
    assert [row["equity"] for row in series] == [10_000.0, 10_050.0]


def test_a_live_reading_is_never_drawn_on_the_demo_curve(tracker):
    tracker.sync("mt5", [], account(10_000), now=OPENED, environment="demo")
    tracker.sync("mt5", [], account(500), now=OPENED, environment="live")

    assert [row["equity"] for row in _series(tracker, environment="demo")] == [10_000.0]
    assert [row["equity"] for row in _series(tracker, environment="live")] == [500.0]


def test_an_account_with_no_readings_returns_an_empty_series(tracker):
    assert _series(tracker, broker="ctrader") == []
