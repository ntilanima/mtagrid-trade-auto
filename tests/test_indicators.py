from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from app.indicators.technical import (
    add_indicators,
    adx,
    atr,
    bollinger,
    ema,
    macd,
    rsi,
    stoch_rsi,
    support_resistance,
    true_range,
    wilder_smooth,
)


def test_ema_matches_known_reference_values():
    values = pd.Series([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], dtype="float64")
    result = ema(values, 3)
    assert result.iloc[:2].isna().all()
    # Seeded with SMA(3)=2, alpha=0.5; the ramp then lags by one bar.
    assert result.iloc[2:].tolist() == [2, 3, 4, 5, 6, 7, 8, 9]


def test_wilder_smoothing_seed_and_recursion():
    values = pd.Series([1.0] * 5 + [3.0] * 5)
    result = wilder_smooth(values, 5)
    assert result.iloc[4] == pytest.approx(1.0)
    assert result.iloc[5] == pytest.approx((1.0 * 4 + 3.0) / 5.0)
    assert result.iloc[6] == pytest.approx((result.iloc[5] * 4 + 3.0) / 5.0)


def test_rsi_matches_independent_loop():
    rng = np.random.default_rng(7)
    close = pd.Series(1.10 + np.cumsum(rng.normal(0, 0.0006, 120)))
    result = rsi(close, 14)

    # Independent Wilder implementation.
    deltas = close.diff().to_numpy()
    gain = np.where(deltas > 0, deltas, 0.0)
    loss = np.where(deltas < 0, -deltas, 0.0)
    period = 14
    expected = np.full(len(close), np.nan)
    avg_gain = np.nanmean(gain[1 : period + 1])
    avg_loss = np.nanmean(loss[1 : period + 1])
    expected[period] = 100 - 100 / (1 + avg_gain / avg_loss)
    for i in range(period + 1, len(close)):
        avg_gain = (avg_gain * (period - 1) + gain[i]) / period
        avg_loss = (avg_loss * (period - 1) + loss[i]) / period
        expected[i] = 100 - 100 / (1 + avg_gain / avg_loss)

    assert math.isclose(result.iloc[period], expected[period], rel_tol=1e-9)
    assert math.isclose(result.iloc[-1], expected[-1], rel_tol=1e-9)


def test_rsi_extremes():
    rising = pd.Series(np.arange(1, 60, dtype="float64"))
    falling = pd.Series(np.arange(60, 1, -1, dtype="float64"))
    assert rsi(rising, 14).iloc[-1] == 100.0
    assert rsi(falling, 14).iloc[-1] == 0.0


def test_insufficient_history_returns_nan():
    frame = pd.DataFrame(
        {
            "open": np.linspace(1.1, 1.11, 10),
            "high": np.linspace(1.101, 1.111, 10),
            "low": np.linspace(1.099, 1.109, 10),
            "close": np.linspace(1.1, 1.11, 10),
            "volume": np.ones(10),
        }
    )
    result = add_indicators(frame)
    assert result["ema50"].isna().all()
    assert result["rsi14"].isna().all()
    assert result["atr14"].isna().all()


def test_atr_is_positive_and_tracks_range():
    frame = pd.DataFrame(
        {
            "open": [1.0, 1.0, 1.0, 1.0, 1.0],
            "high": [1.01, 1.01, 1.01, 1.01, 1.01],
            "low": [0.99, 0.99, 0.99, 0.99, 0.99],
            "close": [1.0, 1.0, 1.0, 1.0, 1.0],
        }
    )
    assert true_range(frame).iloc[1:].tolist() == pytest.approx([0.02, 0.02, 0.02, 0.02])
    assert atr(frame, 3).iloc[-1] == pytest.approx(0.02)


def test_adx_detects_strong_trend():
    close = np.arange(1.0, 3.0, 0.01)
    frame = pd.DataFrame(
        {
            "open": close,
            "high": close + 0.004,
            "low": close - 0.004,
            "close": close,
        }
    )
    values = adx(frame, 14)
    assert values["adx"].iloc[-1] > 90
    assert values["plus_di"].iloc[-1] > values["minus_di"].iloc[-1]


def test_bollinger_bands_ordering():
    close = pd.Series(np.sin(np.arange(100) / 5) + 1.1)
    bands = bollinger(close, 20, 2.0)
    valid = bands.dropna()
    assert (valid["bb_upper"] >= valid["bb_middle"]).all()
    assert (valid["bb_middle"] >= valid["bb_lower"]).all()


def test_stoch_rsi_bounded():
    close = pd.Series(1.1 + np.cumsum(np.random.default_rng(3).normal(0, 0.001, 200)))
    values = stoch_rsi(close).dropna()
    assert values["stoch_rsi_k"].between(0, 100).all()


def test_macd_histogram_consistent():
    close = pd.Series(1.1 + np.cumsum(np.random.default_rng(5).normal(0, 0.001, 200)))
    values = macd(close)
    diff = (values["macd"] - values["macd_signal"]).dropna()
    assert np.allclose(diff.to_numpy(), values["macd_hist"].dropna().to_numpy())


def test_indicators_do_not_look_ahead(candles):
    full = add_indicators(candles)
    truncated = add_indicators(candles.iloc[:300].reset_index(drop=True))
    for column in ("ema50", "ema200", "rsi14", "atr14", "adx14", "macd_hist", "bb_upper"):
        assert math.isclose(full[column].iloc[299], truncated[column].iloc[299], rel_tol=1e-9, abs_tol=1e-12)


def test_support_resistance_uses_confirmed_pivots_only(candles):
    levels = support_resistance(candles, lookback=20)
    # A level may not be known before the bar that confirms the pivot.
    assert levels["resistance"].iloc[:20].isna().all()
    assert levels["support"].iloc[:20].isna().all()
