"""Deterministic synthetic candles for tests, demos and the mock feed.

This module generates made-up prices.  It is never a market feed:

* the frame carries ``source="synthetic"`` (or the mock source passed in),
* the API labels it as simulated,
* storage refuses to mix it with real broker data.

Generation is anchored to a fixed UTC epoch and seeded per symbol, so the
same bar timestamp always produces the same candle.  That property makes
incremental updates and reproducible backtests possible.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from app.market_data.instruments import (
    TIMEFRAMES,
    get_instrument,
    normalise_symbol,
    normalise_timeframe,
)
from app.market_data.quality import session_open_mask

ANCHOR = datetime(2024, 1, 1, tzinfo=timezone.utc)

_BASE_PRICE = {
    "EURUSD": 1.0850,
    "GBPUSD": 1.2700,
    "USDJPY": 150.00,
    "USDCHF": 0.8800,
    "AUDUSD": 0.6600,
    "USDCAD": 1.3600,
    "NZDUSD": 0.6100,
    #: Gold. Synthetic like every other row here, and labelled as such: the value
    #: is a plausible level, not a quote from anyone.
    "XAUUSD": 3950.00,
}

# Per-hour volatility as a fraction of price.
_HOURLY_VOL = {
    "EURUSD": 0.00055,
    "GBPUSD": 0.00065,
    "USDJPY": 0.00060,
    "USDCHF": 0.00055,
    "AUDUSD": 0.00065,
    "USDCAD": 0.00055,
    "NZDUSD": 0.00070,
    "XAUUSD": 0.00180,
}

_CRYPTO_STYLE_VOL_MULTIPLIER = 1.0

#: Bars a sub-five-minute frame may generate. A 1-minute series from the 2024
#: anchor would be over a million bars — a megabyte-scale allocation on every
#: request for history nobody asked to keep — so those frames start from a
#: bounded recent window instead. Five-minute and slower series are unchanged,
#: so their values still depend only on the anchor and a bar keeps the same price
#: forever. A one-minute bar is instead stable for a given (end, limit) window.
_MAX_FAST_BARS = 6000


def _timeline(timeframe: str, end: datetime) -> pd.DatetimeIndex:
    minutes = TIMEFRAMES[timeframe]
    end = end.astimezone(timezone.utc).replace(second=0, microsecond=0)
    if minutes >= 1440:
        end = end.replace(hour=0, minute=0)
    else:
        total = end.hour * 60 + end.minute
        floored = total - (total % minutes)
        end = end.replace(hour=floored // 60, minute=floored % 60)
    start = ANCHOR
    if minutes < 5:
        start = max(ANCHOR, end - timedelta(minutes=minutes * _MAX_FAST_BARS))
        start = start.replace(second=0, microsecond=0)
    index = pd.date_range(start, end, freq=f"{minutes}min", tz="UTC", inclusive="left")
    #: The same FX-week window the quality report uses: bars exist from Sunday
    #: evening to Friday evening and nowhere else. A plain weekday filter would
    #: invent Friday-night bars and omit the Sunday open, which then showed up
    #: as "missing bars" in the report.
    return index[session_open_mask(index)]


def generate_synthetic_candles(
    symbol: str = "EURUSD",
    timeframe: str = "H1",
    limit: int = 300,
    end: datetime | None = None,
    source: str = "synthetic",
) -> pd.DataFrame:
    """Return deterministic synthetic OHLCV candles, oldest first."""

    symbol = normalise_symbol(symbol)
    timeframe = normalise_timeframe(timeframe)
    if limit < 1:
        raise ValueError("limit must be at least 1")

    minutes = TIMEFRAMES[timeframe]
    end = end or datetime.now(timezone.utc)
    index = _timeline(timeframe, end)
    if len(index) == 0:
        raise ValueError("Synthetic timeline is empty for the requested end time")

    count = len(index)
    seed = (hash_symbol(symbol) ^ (minutes * 7919)) & 0xFFFFFFFF
    rng = np.random.default_rng(seed)

    base = _BASE_PRICE[symbol]
    hourly_vol = _HOURLY_VOL[symbol] * _CRYPTO_STYLE_VOL_MULTIPLIER
    bar_vol = hourly_vol * np.sqrt(minutes / 60.0)
    digits = get_instrument(symbol).digits

    # Long trend cycle plus noise gives repeated pullbacks and crossovers.
    bars_per_day = max(1, int(1440 / minutes))
    cycle = np.sin(np.arange(count) / (bars_per_day * 4.0) * 2 * np.pi)
    regime = bar_vol * 0.55 * cycle
    noise = rng.normal(0.0, bar_vol, count)
    log_returns = regime + noise
    closes = base * np.exp(np.cumsum(log_returns))

    opens = np.concatenate(([base], closes[:-1]))
    wick_scale = bar_vol * 0.9
    upper_wicks = np.abs(rng.normal(0.0, wick_scale, count)) * closes
    lower_wicks = np.abs(rng.normal(0.0, wick_scale, count)) * closes

    highs = np.maximum(opens, closes) + upper_wicks
    lows = np.minimum(opens, closes) - lower_wicks
    volumes = rng.integers(800, 4200, count).astype(float) * (1.0 + np.abs(cycle))

    frame = pd.DataFrame(
        {
            "timestamp": index,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
        }
    )

    for column in ("open", "high", "low", "close"):
        frame[column] = frame[column].round(digits)
    frame["high"] = np.maximum.reduce(
        [frame["high"], frame["open"], frame["close"]]
    )
    frame["low"] = np.minimum.reduce([frame["low"], frame["open"], frame["close"]])
    frame["volume"] = frame["volume"].round(0)

    frame = frame.tail(limit).reset_index(drop=True)
    frame["symbol"] = symbol
    frame["timeframe"] = timeframe
    frame["source"] = source
    return frame


def hash_symbol(symbol: str) -> int:
    """Stable 32-bit symbol hash (``hash()`` is salted per process)."""

    value = 2166136261
    for char in symbol.encode("utf-8"):
        value = ((value ^ char) * 16777619) & 0xFFFFFFFF
    return value
