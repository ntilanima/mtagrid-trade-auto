from __future__ import annotations

import math
from datetime import UTC

import pytest

from app.strategies import EmaTrendStrategy, get_strategy


def test_strategy_registry():
    strategy = get_strategy("ema_trend_rsi_adx")
    assert strategy.name == "ema_trend_rsi_adx"
    with pytest.raises(ValueError):
        get_strategy("does_not_exist")


def test_signals_satisfy_every_documented_condition(candles):
    strategy = EmaTrendStrategy()
    prepared = strategy.prepare(candles)
    signals = [
        (index, strategy.evaluate(prepared, index))
        for index in range(len(prepared))
        if strategy.evaluate(prepared, index) is not None
    ]
    assert signals, "synthetic fixture should produce at least one setup"

    for index, signal in signals:
        bar = prepared.iloc[index]
        previous = prepared.iloc[index - 1]
        if signal.direction == "BUY":
            assert bar["ema50"] > bar["ema200"]
            assert previous["close"] <= previous["ema50"]
            assert bar["close"] > bar["ema50"]
            assert 50 <= bar["rsi14"] <= 68
        else:
            assert bar["ema50"] < bar["ema200"]
            assert previous["close"] >= previous["ema50"]
            assert bar["close"] < bar["ema50"]
            assert 32 <= bar["rsi14"] <= 50

        assert bar["adx14"] >= 20
        assert math.isclose(abs(signal.entry_price - signal.stop_price), 1.5 * bar["atr14"], rel_tol=1e-9)
        assert math.isclose(signal.reward_risk, 2.0, rel_tol=1e-9)
        assert signal.bar_time == bar["timestamp"].to_pydatetime()


def test_no_look_ahead_bias(candles):
    """The same bar must yield the same signal when future bars are removed."""

    strategy = EmaTrendStrategy()
    prepared = strategy.prepare(candles)
    checked = 0
    for index in range(300, len(prepared), 17):
        signal = strategy.evaluate(prepared, index)
        truncated = strategy.prepare(candles.iloc[: index + 1].reset_index(drop=True))
        replay = strategy.evaluate(truncated, -1)
        assert (signal is None and replay is None) or (
            signal is not None
            and replay is not None
            and signal.direction == replay.direction
            and math.isclose(signal.entry_price, replay.entry_price)
            and math.isclose(signal.stop_price, replay.stop_price)
        ), f"look-ahead mismatch at bar {index}"
        checked += 1
    assert checked > 10


def test_insufficient_history_returns_none():
    strategy = EmaTrendStrategy()
    prepared = strategy.prepare(generate_small_frame())
    assert strategy.evaluate(prepared) is None


def generate_small_frame():
    from datetime import datetime

    from app.market_data.synthetic import generate_synthetic_candles

    return generate_synthetic_candles(
        "EURUSD", "H1", 100, end=datetime(2025, 6, 1, tzinfo=UTC)
    )
