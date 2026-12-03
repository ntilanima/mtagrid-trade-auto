"""Durable kill switch and daily counter: the restart guarantees."""

from __future__ import annotations

from datetime import date, datetime, timezone

from app.broker.mt5 import MT5Adapter
from app.config import Settings
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.control import (
    DatabaseExecutionControl,
    InMemoryExecutionControl,
)
from app.execution.engine import ExecutionEngine
from app.execution.state import DatabaseExecutionStore
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        daily_loss_limit_pct=1.0,
        max_daily_trades=2,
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


def signal(minute: int = 0) -> TradeSignal:
    return TradeSignal(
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
        reasons=("control-test",),
    )


def engine(config: Settings, store=None, control=None) -> ExecutionEngine:
    adapters = {"mt5": MT5Adapter(config)}
    for adapter in adapters.values():
        adapter.connect()
    return ExecutionEngine(
        adapters,
        store=store or DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=control,
    )


def test_the_kill_switch_survives_a_restart(clean_db):
    first = engine(make_config())
    first.kill_switch("operator stop")

    restarted = engine(make_config())
    assert restarted.halted is True
    assert restarted.halt_reason == "operator stop"
    report = restarted.submit(signal())
    assert report.accepted is False
    assert report.rejections[0].code == "KILL_SWITCH"


def test_a_released_kill_switch_is_also_persisted(clean_db):
    first = engine(make_config())
    first.kill_switch("operator stop")
    first.release_kill_switch()

    restarted = engine(make_config())
    assert restarted.halted is False
    assert restarted.submit(signal()).accepted is True


def test_the_daily_trade_cap_survives_a_restart(clean_db):
    config = make_config(max_daily_trades=2)
    first = engine(config)
    assert first.submit(signal(0)).accepted is True

    # A restart must not reset the count: one trade already happened today.
    restarted = engine(config)
    assert restarted.daily_state()["mt5"]["trades_today"] == 1
    assert restarted.submit(signal(15)).accepted is True

    third = engine(config)
    assert third.daily_state()["mt5"]["trades_today"] == 2
    report = third.submit(signal(30))
    assert report.accepted is False
    assert report.rejections[0].code == "RISK_LIMIT_BREACHED"
    assert "Daily trade cap" in report.rejections[0].message


def test_the_control_record_reports_its_scope(clean_db):
    control = DatabaseExecutionControl()
    record = control.halt("mt5", "broker-specific stop")
    assert record.halted is True
    assert record.halt_reason == "broker-specific stop"
    assert control.load("global").halted is False
    control.release("mt5")
    assert control.load("mt5").halted is False


def test_the_daily_counter_resets_on_a_new_day(clean_db):
    control = DatabaseExecutionControl()
    today = date(2026, 1, 5)
    assert control.record_trade("mt5", today) == 1
    assert control.record_trade("mt5", today) == 2
    assert control.trades_on("mt5", today) == 2
    assert control.trades_on("mt5", date(2026, 1, 6)) == 0
    assert control.record_trade("mt5", date(2026, 1, 6)) == 1


def test_an_unreadable_control_store_starts_halted(clean_db, monkeypatch):
    class BrokenControl(InMemoryExecutionControl):
        def load(self, scope: str = "global"):
            raise RuntimeError("database unavailable")

    config = make_config()
    adapters = {"mt5": MT5Adapter(config)}
    adapters["mt5"].connect()
    started = ExecutionEngine(
        adapters,
        store=DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=BrokenControl(),
    )
    assert started.halted is True
    assert started.halt_reason == "CONTROL_STATE_UNAVAILABLE"
    assert started.control_error == "RuntimeError"
    assert started.submit(signal()).accepted is False
