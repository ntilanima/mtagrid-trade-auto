from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.backtest import compute_metrics, run_backtest
from app.config import Settings
from app.strategies import EmaTrendStrategy
from app.strategies.base import Strategy, TradeSignal

BAR = datetime(2025, 6, 2, tzinfo=timezone.utc)


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        max_daily_trades=20,
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=0.0,
    )
    values.update(overrides)
    return Settings(**values)


def test_backtest_runs_and_records_labeled_trades(candles):
    strategy = EmaTrendStrategy()
    result = run_backtest(candles, strategy, make_config())

    assert result.bars == len(candles)
    assert result.metrics["bars"] == len(candles)
    assert len(result.equity_curve) == min(len(candles), 600)
    assert result.data_source == "synthetic"
    assert result.final_balance == pytest.approx(result.metrics["final_balance"], abs=0.01)
    for trade in result.trades:
        assert trade.label == "PAPER_BACKTEST"
        assert trade.exit_reason in {
            "STOP_LOSS",
            "STOP_LOSS_GAP",
            "TAKE_PROFIT",
            "TAKE_PROFIT_GAP",
            "END_OF_DATA",
        }
        assert trade.lots >= 0.01


def test_backtest_is_deterministic(candles):
    strategy = EmaTrendStrategy()
    first = run_backtest(candles, strategy, make_config())
    second = run_backtest(candles, strategy, make_config())
    assert first.metrics == second.metrics
    assert [trade.pnl for trade in first.trades] == [trade.pnl for trade in second.trades]


def test_backtest_requires_enough_history(candles):
    with pytest.raises(Exception):
        run_backtest(candles.head(100), EmaTrendStrategy(), make_config())


class OneShotStrategy(Strategy):
    """Emits exactly one BUY signal on bar index 2."""

    name = "test_one_shot"
    required_history = 2

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        return frame.copy()

    def evaluate(self, prepared: pd.DataFrame, index: int = -1) -> TradeSignal | None:
        if index < 0:
            index = len(prepared) + index
        if index != 2:
            return None
        bar = prepared.iloc[index]
        entry = float(bar["close"])
        return TradeSignal(
            strategy=self.name,
            symbol=str(bar["symbol"]),
            timeframe=str(bar["timeframe"]),
            direction="BUY",
            bar_time=pd.Timestamp(bar["timestamp"]).to_pydatetime(),
            entry_price=entry,
            stop_price=entry - 0.0010,
            target_price=entry + 0.0020,
            atr=0.0007,
            rsi=55.0,
            adx=30.0,
            reasons=("unit-test",),
        )


def build_frame(rows):
    timestamps = [BAR + timedelta(hours=i) for i in range(len(rows))]
    frame = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
    frame["timestamp"] = timestamps
    frame["volume"] = 100.0
    frame["symbol"] = "EURUSD"
    frame["timeframe"] = "H1"
    frame["source"] = "unit-test"
    return frame


def test_stop_is_assumed_first_when_bar_hits_both_levels():
    frame = build_frame(
        [
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.1000, 1.1004, 1.0996, 1.1000),
            (1.1000, 1.1030, 1.0980, 1.1000),  # both stop (1.0990) and target (1.1020)
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.1000, 1.1002, 1.0998, 1.1000),
        ]
    )
    result = run_backtest(
        frame, OneShotStrategy(), make_config(), symbol="EURUSD", timeframe="H1"
    )
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.exit_reason == "STOP_LOSS"
    assert trade.pnl < 0
    assert trade.r_multiple < 0
    assert result.metrics["winning_trades"] == 0


def test_gap_through_stop_fills_at_gap_price():
    frame = build_frame(
        [
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.1000, 1.1004, 1.0996, 1.1000),
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.0900, 1.0910, 1.0890, 1.0900),  # gaps below the 1.0990 stop
            (1.0900, 1.0902, 1.0898, 1.0900),
        ]
    )
    result = run_backtest(
        frame, OneShotStrategy(), make_config(), symbol="EURUSD", timeframe="H1"
    )
    assert result.trades[0].exit_reason == "STOP_LOSS_GAP"
    assert result.trades[0].exit_price < 1.0990


def test_metrics_math():
    class Trade:
        def __init__(self, pnl, r):
            self.pnl = pnl
            self.r_multiple = r

    trades = [Trade(100, 2), Trade(-50, -1), Trade(200, 4), Trade(-50, -1)]
    curve = [
        {"timestamp": "2025-01-01T00:00:00+00:00", "equity": 10_000},
        {"timestamp": "2025-01-02T00:00:00+00:00", "equity": 10_200},
        {"timestamp": "2025-01-03T00:00:00+00:00", "equity": 10_100},
        {"timestamp": "2025-01-04T00:00:00+00:00", "equity": 10_200},
    ]
    metrics = compute_metrics(trades, curve, 10_000, "H1", bars=4)
    assert metrics["total_trades"] == 4
    assert metrics["win_rate_pct"] == 50.0
    assert metrics["profit_factor"] == 3.0
    assert metrics["net_profit"] == 200
    assert metrics["max_drawdown"] == 100
    assert metrics["expectancy_r"] == 1.0
    assert metrics["longest_losing_streak"] == 1


# --- audit regressions: starting balance and risk budget -----------------
class SingleStopStrategy(Strategy):
    """Emits one BUY on index 2 with a stop only a few pips away."""

    name = "test_single_stop"
    required_history = 2

    def __init__(self, stop_pips: float = 5.0) -> None:
        self.stop_pips = stop_pips

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        return frame.copy()

    def evaluate(self, prepared: pd.DataFrame, index: int = -1) -> TradeSignal | None:
        if index < 0:
            index = len(prepared) + index
        if index != 2:
            return None
        bar = prepared.iloc[index]
        entry = float(bar["close"])
        stop_distance = self.stop_pips * 0.0001
        return TradeSignal(
            strategy=self.name,
            symbol=str(bar["symbol"]),
            timeframe=str(bar["timeframe"]),
            direction="BUY",
            bar_time=pd.Timestamp(bar["timestamp"]).to_pydatetime(),
            entry_price=entry,
            stop_price=entry - stop_distance,
            target_price=entry + 3 * stop_distance,
            atr=0.0007,
            rsi=55.0,
            adx=30.0,
            reasons=("unit-test",),
        )


def flat_then_stop_frame():
    """Two flat bars, a signal bar, then a bar that trades through the stop."""

    return build_frame(
        [
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.1000, 1.1002, 1.0998, 1.1000),
            (1.1000, 1.1001, 1.0980, 1.0985),
            (1.0985, 1.0990, 1.0980, 1.0985),
        ]
    )


def test_backtest_uses_the_configured_backtest_balance_not_a_hard_coded_one(candles):
    config = make_config(account_balance=5_000, risk_per_trade_pct=0.25)
    result = run_backtest(candles, EmaTrendStrategy(), config)

    assert result.starting_balance == 5_000
    assert result.starting_balance_source == "config"
    metrics = result.metrics
    assert metrics["starting_balance"] == 5_000
    assert metrics["starting_balance"] + metrics["net_profit"] == pytest.approx(
        metrics["final_balance"], abs=0.01
    )
    assert metrics["return_pct"] == pytest.approx(
        round(100.0 * metrics["net_profit"] / 5_000, 2), abs=0.01
    )
    assert result.to_dict()["starting_balance"] == 5_000
    assert result.to_dict()["starting_balance_source"] == "config"


def test_backtest_honours_a_dedicated_backtest_balance_setting(candles):
    config = make_config(account_balance=5_000, backtest_starting_balance=20_000)
    assert config.paper_starting_balance == 5_000
    assert config.resolved_backtest_starting_balance == 20_000

    result = run_backtest(candles, EmaTrendStrategy(), config)
    assert result.starting_balance == 20_000
    assert result.starting_balance_source == "config"


def test_backtest_honours_an_explicit_request_balance(candles):
    result = run_backtest(
        candles, EmaTrendStrategy(), make_config(), starting_balance=12_345
    )
    assert result.starting_balance == 12_345
    assert result.starting_balance_source == "request"
    assert result.metrics["starting_balance"] == 12_345
    assert result.params["starting_balance_source"] == "request"


def test_backtest_planned_risk_never_exceeds_the_configured_risk_budget(candles):
    config = make_config(
        account_balance=5_000,
        risk_per_trade_pct=0.25,
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=3.5,
    )
    result = run_backtest(candles, EmaTrendStrategy(), config)
    metrics = result.metrics

    budget = 5_000 * 0.25 / 100.0
    assert metrics["risk_budget_per_trade"] == pytest.approx(budget)
    if metrics["largest_planned_loss"] is not None:
        assert metrics["largest_planned_loss"] <= budget + 1e-9
        assert metrics["max_planned_loss_ratio"] <= 1.0 + 1e-9
    assert metrics["risk_budget_breaches"] == 0


def test_a_stopped_out_trade_cannot_lose_more_than_the_risk_budget():
    config = make_config(
        account_balance=5_000,
        risk_per_trade_pct=0.25,  # 12.50 budget
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=3.5,
    )
    result = run_backtest(
        flat_then_stop_frame(), SingleStopStrategy(stop_pips=5.0), config
    )

    assert len(result.trades) == 1
    trade = result.trades[0]
    budget = 5_000 * 0.25 / 100.0
    assert trade.exit_reason == "STOP_LOSS"
    assert trade.pnl < 0
    assert abs(trade.pnl) <= budget + 1e-6, (trade.pnl, budget)
    assert result.metrics["largest_planned_loss"] <= budget + 1e-9
    assert result.metrics["risk_budget_breaches"] == 0
