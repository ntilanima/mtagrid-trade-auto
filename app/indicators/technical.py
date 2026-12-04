"""Technical indicators for MtaaGrid Auto.

Every indicator is a pure function of the bars passed to it: no global state
and no future data.  Wilders smoothing and seeded EMAs follow the classic
formulas used by charting platforms, with explicit warm-up periods so that
insufficient history yields ``NaN`` instead of misleading values.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

REQUIRED_PRICE_COLUMNS = ("open", "high", "low", "close")


def _seeded_smooth(values: pd.Series, period: int, alpha: float) -> pd.Series:
    """Seed with the first ``period`` mean, then apply recursive smoothing."""

    series = pd.Series(values, dtype="float64").reset_index(drop=True)
    arr = series.to_numpy()
    out = np.full(len(arr), np.nan)
    valid = ~np.isnan(arr)
    if not valid.any():
        return pd.Series(out, index=values.index, dtype="float64")
    first = int(np.argmax(valid))
    if first + period > len(arr):
        return pd.Series(out, index=values.index, dtype="float64")

    out[first + period - 1] = float(np.mean(arr[first : first + period]))
    for i in range(first + period, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return pd.Series(out, index=values.index, dtype="float64")


def ema(series: pd.Series, span: int) -> pd.Series:
    """Exponential moving average seeded with the first ``span`` mean."""

    if span < 1:
        raise ValueError("span must be positive")
    return _seeded_smooth(series, span, 2.0 / (span + 1.0))


def wilder_smooth(series: pd.Series, period: int) -> pd.Series:
    """Wilder's smoothing (RMA), seeded with a simple average."""

    if period < 1:
        raise ValueError("period must be positive")
    return _seeded_smooth(series, period, 1.0 / period)


def true_range(frame: pd.DataFrame) -> pd.Series:
    previous_close = frame["close"].shift(1)
    components = pd.concat(
        [
            frame["high"] - frame["low"],
            (frame["high"] - previous_close).abs(),
            (frame["low"] - previous_close).abs(),
        ],
        axis=1,
    )
    return components.max(axis=1)


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's Relative Strength Index."""

    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = wilder_smooth(gain, period)
    avg_loss = wilder_smooth(loss, period)

    result = pd.Series(np.nan, index=close.index, dtype="float64")
    valid = avg_gain.notna() & avg_loss.notna()
    if valid.any():
        ag = avg_gain[valid].to_numpy()
        al = avg_loss[valid].to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            values = 100.0 - 100.0 / (1.0 + ag / al)
        values = np.where(al == 0.0, np.where(ag == 0.0, 50.0, 100.0), values)
        result.loc[valid] = values
    return result


def atr(frame: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range using Wilder's smoothing."""

    return wilder_smooth(true_range(frame), period)


def adx(frame: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Average Directional Index with +DI/-DI."""

    high = frame["high"].astype(float)
    low = frame["low"].astype(float)
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0.0),
        index=frame.index,
        dtype="float64",
    )
    minus_dm = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0.0),
        index=frame.index,
        dtype="float64",
    )
    if len(plus_dm) > 0:
        plus_dm.iloc[0] = np.nan
        minus_dm.iloc[0] = np.nan

    atr_values = atr(frame, period)
    plus_di = 100.0 * wilder_smooth(plus_dm, period) / atr_values
    minus_di = 100.0 * wilder_smooth(minus_dm, period) / atr_values
    denominator = (plus_di + minus_di).replace(0.0, np.nan)
    dx = 100.0 * (plus_di - minus_di).abs() / denominator
    adx_values = wilder_smooth(dx, period)

    return pd.DataFrame(
        {"plus_di": plus_di, "minus_di": minus_di, "adx": adx_values},
        index=frame.index,
    )


def macd(
    close: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> pd.DataFrame:
    macd_line = ema(close, fast) - ema(close, slow)
    signal_line = ema(macd_line, signal)
    return pd.DataFrame(
        {
            "macd": macd_line,
            "macd_signal": signal_line,
            "macd_hist": macd_line - signal_line,
        },
        index=close.index,
    )


def bollinger(close: pd.Series, period: int = 20, num_std: float = 2.0) -> pd.DataFrame:
    middle = close.rolling(period, min_periods=period).mean()
    deviation = close.rolling(period, min_periods=period).std(ddof=0)
    upper = middle + num_std * deviation
    lower = middle - num_std * deviation
    width = (upper - lower) / middle.replace(0.0, np.nan)
    return pd.DataFrame(
        {
            "bb_upper": upper,
            "bb_middle": middle,
            "bb_lower": lower,
            "bb_width": width,
        },
        index=close.index,
    )


def stoch_rsi(
    close: pd.Series,
    period: int = 14,
    k_period: int = 3,
    d_period: int = 3,
) -> pd.DataFrame:
    rsi_values = rsi(close, period)
    lowest = rsi_values.rolling(period, min_periods=period).min()
    highest = rsi_values.rolling(period, min_periods=period).max()
    span = (highest - lowest).replace(0.0, np.nan)
    raw = 100.0 * (rsi_values - lowest) / span
    raw = raw.where(span.notna(), 50.0).clip(0.0, 100.0)
    k = raw.rolling(k_period, min_periods=k_period).mean().clip(0.0, 100.0)
    d = k.rolling(d_period, min_periods=d_period).mean().clip(0.0, 100.0)
    return pd.DataFrame({"stoch_rsi_k": k, "stoch_rsi_d": d}, index=close.index)


def average_volume(volume: pd.Series, period: int = 20) -> pd.Series:
    return volume.rolling(period, min_periods=period).mean()


#: Lookback of the swing-pivot window used for support/resistance: the extreme
#: of a ``2*lookback+1`` bar centred window, confirmed ``lookback`` bars later so
#: the level exists without look-ahead. Exported so a consumer can state the
#: basis instead of presenting a level as self-evident.
SR_LOOKBACK = 20


def support_resistance(
    frame: pd.DataFrame, lookback: int = 20
) -> pd.DataFrame:
    """Nearest confirmed swing support/resistance levels.

    A pivot is only used once it has been confirmed by ``lookback`` later
    bars, which prevents look-ahead bias.
    """

    window = 2 * lookback + 1
    highs = frame["high"]
    lows = frame["low"]

    pivot_high = (highs == highs.rolling(window, min_periods=window, center=True).max())
    pivot_low = (lows == lows.rolling(window, min_periods=window, center=True).min())

    resistance = highs.where(pivot_high).shift(lookback).ffill()
    support = lows.where(pivot_low).shift(lookback).ffill()
    close = frame["close"]
    return pd.DataFrame(
        {
            "support": support,
            "resistance": resistance,
            "distance_to_support": close - support,
            "distance_to_resistance": resistance - close,
        },
        index=frame.index,
    )


def add_indicators(frame: pd.DataFrame, config: dict | None = None) -> pd.DataFrame:
    """Return a copy of ``frame`` with the full indicator set appended."""

    missing = [column for column in REQUIRED_PRICE_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"Candle frame missing columns: {', '.join(missing)}")

    cfg = {
        "rsi_period": 14,
        "atr_period": 14,
        "adx_period": 14,
        "bb_period": 20,
        "bb_std": 2.0,
        "stoch_period": 14,
        "volume_period": 20,
        "sr_lookback": SR_LOOKBACK,
    }
    if config:
        cfg.update(config)

    out = frame.copy()
    close = out["close"].astype(float)

    for span in (20, 50, 100, 200):
        out[f"ema{span}"] = ema(close, span)

    out["rsi14"] = rsi(close, cfg["rsi_period"])
    out = pd.concat([out, macd(close)], axis=1)
    out["atr14"] = atr(out, cfg["atr_period"])

    adx_frame = adx(out, cfg["adx_period"])
    out["adx14"] = adx_frame["adx"]
    out["plus_di"] = adx_frame["plus_di"]
    out["minus_di"] = adx_frame["minus_di"]

    out = pd.concat(
        [out, bollinger(close, cfg["bb_period"], cfg["bb_std"])], axis=1
    )
    out = pd.concat([out, stoch_rsi(close, cfg["stoch_period"])], axis=1)
    out["avg_volume20"] = average_volume(
        out["volume"] if "volume" in out.columns else pd.Series(0.0, index=out.index),
        cfg["volume_period"],
    )
    out = pd.concat([out, support_resistance(out, cfg["sr_lookback"])], axis=1)
    return out
