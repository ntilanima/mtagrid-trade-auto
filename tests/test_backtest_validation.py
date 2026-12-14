"""Backtest honesty: fills, gaps, ambiguity, costs and data integrity."""

from __future__ import annotations

import pandas as pd
import pytest

from app.backtest.engine import BacktestError, _exit_for_bar, run_backtest
from app.backtest.sweep import SweepError, plan_windows
from app.config import Settings
from app.market_data.base import CANDLE_COLUMNS
from app.market_data.quality import (
    CandleValidationError,
    normalise_candles,
    validate_ohlc,
)
from app.strategies import EmaTrendStrategy


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        daily_loss_limit_pct=5.0,
        max_daily_trades=50,
        max_open_positions=3,
        max_open_risk_pct=5.0,
        min_reward_risk=1.5,
        max_spread_pips=2.0,
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=3.5,
    )
    values.update(overrides)
    return Settings(**values)


HALF_SPREAD = 0.00005


def test_a_candle_that_touches_stop_and_target_fills_the_stop_first():
    bar = {"open": 1.1000, "high": 1.1100, "low": 1.0940, "close": 1.1050}
    price, reason = _exit_for_bar("BUY", 1.0950, 1.1090, bar, HALF_SPREAD)
    assert reason == "STOP_LOSS"
    assert price < 1.0950, "the spread is paid on the exit too"


def test_a_gap_through_the_stop_fills_at_the_gap_not_the_stop():
    bar = {"open": 1.0900, "high": 1.0920, "low": 1.0890, "close": 1.0910}
    price, reason = _exit_for_bar("BUY", 1.0950, 1.1090, bar, HALF_SPREAD)
    assert reason == "STOP_LOSS_GAP"
    assert price == pytest.approx(1.0900 - HALF_SPREAD), "worse than the stop"


def test_a_gap_through_the_target_fills_at_the_gap():
    bar = {"open": 1.1120, "high": 1.1130, "low": 1.1110, "close": 1.1125}
    price, reason = _exit_for_bar("BUY", 1.0950, 1.1090, bar, HALF_SPREAD)
    assert reason == "TAKE_PROFIT_GAP"
    assert price == pytest.approx(1.1120 - HALF_SPREAD)


def test_a_sell_bracket_mirrors_the_buy_rules():
    bar = {"open": 1.1000, "high": 1.1120, "low": 1.0980, "close": 1.1050}
    price, reason = _exit_for_bar("SELL", 1.1100, 1.0960, bar, HALF_SPREAD)
    assert reason == "STOP_LOSS"
    assert price > 1.1100


def test_a_quiet_candle_does_not_close_the_position():
    bar = {"open": 1.1000, "high": 1.1010, "low": 1.0990, "close": 1.1005}
    assert _exit_for_bar("BUY", 1.0950, 1.1090, bar, HALF_SPREAD) == (None, None)


def test_invalid_ohlc_is_reported_not_silently_repaired():
    frame = pd.DataFrame(
        [
            {
                "timestamp": pd.Timestamp("2025-01-01T00:00Z"),
                "open": 1.1,
                "high": 1.09,
                "low": 1.12,
                "close": 1.1,
                "volume": 0.0,
            }
        ]
    )
    problems = validate_ohlc(frame)
    assert "high < low on at least one candle" in problems


def test_empty_candles_are_refused():
    with pytest.raises(CandleValidationError):
        normalise_candles(pd.DataFrame(columns=CANDLE_COLUMNS), "EURUSD", "H1", "csv")


def test_duplicate_bars_are_collapsed_and_ordered():
    rows = [
        {
            "timestamp": "2025-01-01T01:00:00Z",
            "open": 1.1,
            "high": 1.101,
            "low": 1.099,
            "close": 1.1005,
            "volume": 1,
        },
        {
            "timestamp": "2025-01-01T00:00:00Z",
            "open": 1.1,
            "high": 1.101,
            "low": 1.099,
            "close": 1.1,
            "volume": 1,
        },
        {
            "timestamp": "2025-01-01T01:00:00Z",
            "open": 1.1,
            "high": 1.102,
            "low": 1.098,
            "close": 1.101,
            "volume": 2,
        },
    ]
    frame = normalise_candles(pd.DataFrame(rows), "EURUSD", "H1", "csv")
    assert len(frame) == 2
    assert frame["timestamp"].is_monotonic_increasing
    assert frame["close"].iloc[-1] == 1.101


def test_a_wide_spread_blocks_entries_and_is_counted(candles):
    config = make_config(max_spread_pips=0.2, backtest_spread_pips=3.0)
    result = run_backtest(candles, EmaTrendStrategy(), config)
    assert result.trades == []
    assert result.metrics["blocked_entries"] > 0
    assert result.metrics["max_planned_loss_ratio"] is None


def test_the_same_bars_and_config_produce_the_same_result(candles):
    config = make_config()
    first = run_backtest(candles, EmaTrendStrategy(), config)
    second = run_backtest(candles, EmaTrendStrategy(), config)
    assert first.metrics == second.metrics
    assert [trade.to_dict() for trade in first.trades] == [
        trade.to_dict() for trade in second.trades
    ]


def test_the_risk_budget_is_never_breached_in_a_backtest(candles):
    result = run_backtest(candles, EmaTrendStrategy(), make_config())
    assert result.metrics["risk_budget_breaches"] == 0
    ratio = result.metrics["max_planned_loss_ratio"]
    if ratio is not None:
        assert ratio <= 1.0


def test_a_signal_is_filled_on_the_next_bar_not_the_signal_bar(candles):
    result = run_backtest(candles, EmaTrendStrategy(), make_config())
    if not result.trades:
        pytest.skip("synthetic fixture produced no trades")
    prepared = candles.set_index("timestamp")
    for trade in result.trades:
        entry_row = prepared.loc[pd.Timestamp(trade.entry_time)]
        spread = 1.0 * 0.0001 / 2.0
        expected = float(entry_row["open"]) + (
            spread if trade.direction == "BUY" else -spread
        )
        assert trade.entry_price == pytest.approx(expected, rel=1e-9)


def test_an_insufficient_history_is_refused(candles):
    with pytest.raises(BacktestError):
        run_backtest(candles.head(100), EmaTrendStrategy(), make_config())


def test_commission_reduces_the_reported_profit(candles):
    free = run_backtest(candles, EmaTrendStrategy(), make_config(backtest_commission_per_lot=0.0))
    charged = run_backtest(candles, EmaTrendStrategy(), make_config(backtest_commission_per_lot=10.0))
    assert charged.metrics["net_profit"] <= free.metrics["net_profit"]
    assert all(trade.fees > 0 for trade in charged.trades)


def test_walk_forward_windows_never_overlap_their_own_test_data():
    windows = plan_windows(5_000, warmup=260, train_bars=1_200, test_bars=400)
    assert windows
    for window in windows:
        assert window.train_end == window.test_start
        assert window.train_start >= 260
    for previous, following in zip(windows, windows[1:], strict=False):
        assert previous.test_end <= following.test_start


def test_walk_forward_refuses_a_schedule_with_too_little_data():
    with pytest.raises(SweepError):
        plan_windows(500, warmup=260, train_bars=1_200, test_bars=400)
