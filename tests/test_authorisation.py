"""The twelve mandatory safety tests, in one place.

Each test names the guarantee it protects and asserts it through the real
authorisation, risk and execution code -- no mocks of the safety logic itself.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.broker.ctrader_execution import CTraderExecutionAdapter
from app.broker.errors import (
    BrokerNotConfigured,
    ExecutionDisabled,
    LiveTradingRefused,
    RiskLimitBreached,
)
from app.broker.models import Environment, ExecutionMode, OrderRequest, OrderSide, OrderType
from app.broker.mt5 import MT5Adapter, SimulatedMT5Backend
from app.config import Settings
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.control import InMemoryExecutionControl
from app.execution.engine import ExecutionEngine
from app.execution.state import InMemoryExecutionStore
from app.risk.gate import RiskContext, evaluate_signal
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
        ctrader_execution_simulated=True,
        # The simulated session reports the account it was configured for.
        ctrader_account_id="99000123",
    )
    values.update(overrides)
    return Settings(**values)


def make_signal(entry: float = 1.1, risk: float = 0.0045, reward: float = 0.009):
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME,
        entry_price=entry,
        stop_price=entry - risk,
        target_price=entry + reward,
        atr=0.003,
        rsi=55.0,
        adx=28.0,
        reasons=("safety-test",),
    )


def make_engine(config: Settings, *, store=None, control=None) -> ExecutionEngine:
    adapters = {"mt5": MT5Adapter(config)}
    for adapter in adapters.values():
        adapter.connect()
    return ExecutionEngine(
        adapters,
        store=store or InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=control,
    )


# 1 --------------------------------------------------------------------------
def test_live_trading_cannot_execute_when_disabled(clean_db):
    authorisation = ExecutionAuthorisation.from_settings(make_config())
    assert authorisation.live_allowed is False
    with pytest.raises(LiveTradingRefused):
        authorisation.require(ExecutionMode.LIVE)

    engine = make_engine(make_config(), control=InMemoryExecutionControl())
    engine.mode = ExecutionMode.LIVE
    # The refusal is an exception, not a falsy report a caller could ignore.
    with pytest.raises(LiveTradingRefused):
        engine.submit(make_signal())
    assert engine.positions("mt5") == []


# 2 --------------------------------------------------------------------------
def test_global_execution_disabled_prevents_every_broker_submission(clean_db):
    with pytest.raises(ValidationError):
        make_config(execution_enabled=True)

    authorisation = ExecutionAuthorisation.from_settings(
        make_config(execution_layer_enabled=False)
    )
    assert authorisation.permits(ExecutionMode.DEMO) is False
    assert authorisation.permits_broker("mt5") is False
    with pytest.raises(ExecutionDisabled):
        authorisation.require(ExecutionMode.DEMO)


# 3 --------------------------------------------------------------------------
def test_ctrader_execution_disabled_prevents_ctrader_submissions(clean_db):
    config = make_config(broker_routing="ctrader_only", ctrader_execution_enabled=False)

    with pytest.raises(BrokerNotConfigured):
        CTraderExecutionAdapter(config)

    authorisation = ExecutionAuthorisation.from_settings(config)
    assert authorisation.permits_broker("ctrader") is False
    assert authorisation.deny_reason("ctrader") == "CTRADER_EXECUTION_DISABLED"

    hybrid = make_config(broker_routing="hybrid", ctrader_execution_enabled=False)
    adapters = {"mt5": MT5Adapter(hybrid)}
    adapters["mt5"].connect()
    engine = ExecutionEngine(
        adapters,
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(hybrid),
        config=hybrid,
        control=InMemoryExecutionControl(),
    )
    report = engine.submit(make_signal())
    assert [result.broker for result in report.results] == ["mt5"]
    assert engine.positions("ctrader") == []


# 4 --------------------------------------------------------------------------
def test_mt5_simulation_mode_cannot_reach_a_real_broker(clean_db):
    adapter = MT5Adapter(make_config(mt5_simulated=True))
    assert isinstance(adapter._backend, SimulatedMT5Backend)
    account = adapter.connect()
    assert account.environment is Environment.DEMO
    assert account.is_demo is True
    assert adapter.environment is Environment.DEMO


# 5 --------------------------------------------------------------------------
def test_hybrid_dual_execution_disabled_prevents_duplicate_orders(clean_db):
    config = make_config(
        broker_routing="hybrid",
        hybrid_primary="mt5",
        hybrid_dual_execution=False,
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
    )
    adapters = {"mt5": MT5Adapter(config), "ctrader": CTraderExecutionAdapter(config)}
    for adapter in adapters.values():
        adapter.connect()
    engine = ExecutionEngine(
        adapters,
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=InMemoryExecutionControl(),
    )
    report = engine.submit(make_signal())
    assert [result.broker for result in report.results] == ["mt5"]
    assert engine.positions("ctrader") == []


# 6 --------------------------------------------------------------------------
def test_a_missing_stop_loss_is_unrepresentable(clean_db):
    with pytest.raises((TypeError, ValueError)):
        OrderRequest(
            client_order_id="id-1",
            signal_id="sig-1",
            symbol="EURUSD",
            side=OrderSide.BUY,
            volume=0.1,
            reference_price=1.1,
        )
    # A stop on the wrong side is refused as well.
    with pytest.raises(ValueError):
        OrderRequest(
            client_order_id="id-2",
            signal_id="sig-2",
            symbol="EURUSD",
            side=OrderSide.BUY,
            volume=0.1,
            stop_price=1.2,
            reference_price=1.1,
        )


# 7 --------------------------------------------------------------------------
def test_excessive_risk_is_rejected_before_an_order(clean_db):
    config = make_config(risk_per_trade_pct=0.1, min_lot_size=0.01, lot_step=0.01)
    # A stop this wide cannot be sized inside a 0.1% budget on a 10k account.
    signal = TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME,
        entry_price=1.1,
        stop_price=0.9,
        target_price=1.5,
        atr=0.2,
        rsi=55.0,
        adx=28.0,
        reasons=("wide-stop",),
    )
    decision = evaluate_signal(signal, RiskContext(equity=10_000, starting_balance=10_000), config)
    assert decision.approved is False
    assert "POSITION_SIZE" in decision.codes

    engine = make_engine(config, control=InMemoryExecutionControl())
    report = engine.submit(signal)
    assert report.accepted is False
    assert report.rejections[0].code in ("RISK_LIMIT_BREACHED", "RISK_LIMIT")
    assert engine.positions("mt5") == []


# 8 --------------------------------------------------------------------------
def test_stale_market_data_prevents_signal_execution(clean_db):
    config = make_config()
    stale = RiskContext(
        equity=10_000,
        starting_balance=10_000,
        bar_age_minutes=config.max_bar_age_minutes("H1") + 1,
    )
    decision = evaluate_signal(make_signal(), stale, config)
    assert decision.approved is False
    assert "DATA_FRESH" in decision.codes

    fresh = RiskContext(equity=10_000, starting_balance=10_000, bar_age_minutes=30)
    assert evaluate_signal(make_signal(), fresh, config).approved is True


# 9 --------------------------------------------------------------------------
def test_a_duplicate_request_cannot_create_a_second_order(clean_db):
    config = make_config()
    store = InMemoryExecutionStore()
    engine = make_engine(config, store=store, control=InMemoryExecutionControl())
    first = engine.submit(make_signal())
    second = engine.submit(make_signal())
    assert first.accepted is True
    # The replay returns the original result and is flagged as a duplicate; it
    # never reserves a second key and never opens a second position.
    assert second.duplicates == ("mt5",)
    assert len(engine.positions("mt5")) == 1
    assert len(store.recent()) == 1


# 10 -------------------------------------------------------------------------
def test_a_broker_failure_is_not_blindly_retried(clean_db):
    config = make_config()
    adapter = MT5Adapter(config)
    adapter.connect()
    backend = adapter._backend
    assert isinstance(backend, SimulatedMT5Backend)
    backend.fail_next = "send"  # the simulated terminal loses the connection
    store = InMemoryExecutionStore()
    engine = ExecutionEngine(
        {"mt5": adapter},
        store=store,
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=InMemoryExecutionControl(),
    )
    report = engine.submit(make_signal())
    assert report.accepted is False
    assert report.rejections[0].code == "BROKER_CONNECTION_ERROR"
    entries = list(store.recent())
    assert len(entries) == 1, "one reservation, never a silent duplicate"
    assert entries[0].status == "reserved", "ambiguous outcome stays open"
    assert engine.positions("mt5") == []

    # The same signal is refused again: the reservation is still open, so the
    # engine reconciles instead of resending it.
    again = engine.submit(make_signal())
    assert again.duplicates == ("mt5",)
    assert len(list(store.recent())) == 1


# 11 -------------------------------------------------------------------------
def test_invalid_credentials_never_fall_back_to_another_account(clean_db):
    config = make_config(
        broker_routing="ctrader_only",
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_execution_simulated=False,
        ctrader_client_id="",
        ctrader_client_secret="",
        ctrader_access_token="",
        ctrader_account_id="",
        ctrader_symbol_ids="",
    )
    # No credential, no account id and no symbol map: the real session refuses
    # to open, and it never substitutes a different account or the simulator.
    with pytest.raises(BrokerNotConfigured):
        CTraderExecutionAdapter(config)


# 12 -------------------------------------------------------------------------
def test_restart_recovery_cannot_bypass_authorisation(clean_db):
    from app.execution.state import DatabaseExecutionStore

    config = make_config()
    # A durable ledger implies durable control state (kill switch + counter).
    first = ExecutionEngine(
        {"mt5": MT5Adapter(config)},
        store=DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
    )
    for adapter in first.adapters.values():
        adapter.connect()
    first.kill_switch("operator stop")

    restarted = ExecutionEngine(
        {"mt5": MT5Adapter(config)},
        store=DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
    )
    for adapter in restarted.adapters.values():
        adapter.connect()
    assert restarted.halted is True
    assert restarted.halt_reason == "operator stop"
    report = restarted.submit(make_signal())
    assert report.accepted is False
    assert report.rejections[0].code == "KILL_SWITCH"


# routing -------------------------------------------------------------------
def test_routing_excludes_an_otherwise_permitted_adapter(clean_db):
    """Permission and routing are different facts and must not be conflated.

    Under ``ctrader_only`` the engine would never target MT5, so a panel must
    not advertise MT5 as usable even though the demo gate would permit it.
    """

    ctrader = ExecutionAuthorisation.from_settings(
        make_config(
            broker_routing="ctrader_only",
            ctrader_execution_enabled=True,
            ctrader_api_approved=True,
        )
    )
    described = ctrader.describe()["brokers"]
    assert described["ctrader"]["routed"] is True
    assert described["ctrader"]["effective"] is True
    assert described["mt5"]["routed"] is False
    assert described["mt5"]["effective"] is False

    mt5 = ExecutionAuthorisation.from_settings(make_config(broker_routing="mt5_only"))
    described = mt5.describe()["brokers"]
    assert described["mt5"]["routed"] is True
    assert described["ctrader"]["routed"] is False
    assert described["ctrader"]["effective"] is False

    hybrid = ExecutionAuthorisation.from_settings(make_config(broker_routing="hybrid"))
    described = hybrid.describe()["brokers"]
    assert described["mt5"]["routed"] is True
    assert described["ctrader"]["routed"] is True


def test_describe_reports_whether_an_adapter_is_simulated(clean_db):
    """A panel labelled cTrader "(SIM)" while it talks to a broker is a lie."""

    real = ExecutionAuthorisation.from_settings(
        make_config(
            broker_routing="ctrader_only",
            ctrader_execution_enabled=True,
            ctrader_api_approved=True,
            ctrader_execution_simulated=False,
            mt5_simulated=True,
        )
    )
    described = real.describe()["brokers"]
    assert described["ctrader"]["simulated"] is False
    assert described["mt5"]["simulated"] is True
    # Both adapters simulated is the only case where the header may say so.
    assert real.simulated_only is False

    simulated = ExecutionAuthorisation.from_settings(
        make_config(ctrader_execution_simulated=True, mt5_simulated=True)
    )
    assert simulated.simulated_only is True
