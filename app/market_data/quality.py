"""Candle normalisation, validation and data-quality reporting."""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd

from app.market_data.base import CANDLE_COLUMNS
from app.market_data.instruments import (
    SUPPORTED_SYMBOLS,
    normalise_symbol,
    normalise_timeframe,
    timeframe_minutes,
)


class CandleValidationError(ValueError):
    """Raised when a candle frame structurally cannot be used."""


def floor_to_timeframe(moment: datetime, timeframe: str) -> datetime:
    """Floor a timezone-aware datetime to the start of its candle."""

    minutes = timeframe_minutes(timeframe)
    moment = moment.astimezone(timezone.utc).replace(second=0, microsecond=0)
    if minutes >= 1440:
        return moment.replace(hour=0, minute=0)
    total = moment.hour * 60 + moment.minute
    floored = total - (total % minutes)
    return moment.replace(hour=floored // 60, minute=floored % 60)


def normalise_candles(
    frame: pd.DataFrame,
    symbol: str,
    timeframe: str,
    source: str,
) -> pd.DataFrame:
    """Return a clean, UTC, duplicate-free candle frame with source metadata."""

    symbol = normalise_symbol(symbol)
    timeframe = normalise_timeframe(timeframe)

    if frame is None or frame.empty:
        raise CandleValidationError("No candles supplied")
    missing = [col for col in CANDLE_COLUMNS if col not in frame.columns]
    if missing:
        raise CandleValidationError(f"Candle frame missing columns: {', '.join(missing)}")

    out = frame.loc[:, CANDLE_COLUMNS].copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True, errors="coerce")
    if out["timestamp"].isna().any():
        raise CandleValidationError("Candle frame contains unparseable timestamps")
    if out["timestamp"].dt.tz is None:  # pragma: no cover - defensive
        out["timestamp"] = out["timestamp"].dt.tz_localize("UTC")

    for column in ("open", "high", "low", "close", "volume"):
        out[column] = pd.to_numeric(out[column], errors="coerce")

    out = (
        out.dropna(subset=["timestamp", "open", "high", "low", "close"])
        .sort_values("timestamp")
        .drop_duplicates(subset="timestamp", keep="last")
        .reset_index(drop=True)
    )
    out["volume"] = out["volume"].fillna(0.0)
    out["symbol"] = symbol
    out["timeframe"] = timeframe
    out["source"] = source
    return out


def find_duplicates(frame: pd.DataFrame) -> list[str]:
    duplicates = frame["timestamp"][frame["timestamp"].duplicated()]
    return [ts.isoformat() for ts in duplicates.unique()]


def expected_timestamps(frame: pd.DataFrame, timeframe: str) -> pd.DatetimeIndex:
    """Expected weekday bar grid between first and last candle (UTC)."""

    if frame.empty:
        return pd.DatetimeIndex([], tz="UTC")
    minutes = timeframe_minutes(timeframe)
    grid = pd.date_range(
        frame["timestamp"].min(),
        frame["timestamp"].max(),
        freq=f"{minutes}min",
        tz="UTC",
    )
    return grid[grid.dayofweek < 5]


def find_missing(frame: pd.DataFrame, timeframe: str) -> list[str]:
    """Return missing bar timestamps inside the covered range.

    Weekends are excluded because the FX market is closed.  Public holidays
    are *not* modelled; a gap on a holiday will be reported as missing.
    """

    if len(frame) < 2:
        return []
    grid = expected_timestamps(frame, timeframe)
    present = pd.DatetimeIndex(frame["timestamp"])
    missing = grid.difference(present)
    return [ts.isoformat() for ts in missing]


def validate_ohlc(frame: pd.DataFrame) -> list[str]:
    """Return human-readable OHLCV integrity problems."""

    problems: list[str] = []
    if frame.empty:
        return ["frame is empty"]

    prices = frame[["open", "high", "low", "close"]]
    if (prices <= 0).any().any():
        problems.append("non-positive prices present")
    if (frame["high"] < frame["low"]).any():
        problems.append("high < low on at least one candle")
    if (frame["high"] + 1e-12 < prices[["open", "close"]].max(axis=1)).any():
        problems.append("high below open/close on at least one candle")
    if (frame["low"] - 1e-12 > prices[["open", "close"]].min(axis=1)).any():
        problems.append("low above open/close on at least one candle")
    if (frame["volume"] < 0).any():
        problems.append("negative volume present")
    if prices.isna().any().any():
        problems.append("NaN prices present")
    return problems


def quality_report(
    frame: pd.DataFrame,
    timeframe: str,
    max_examples: int = 5,
    now: datetime | None = None,
) -> dict:
    """Build a JSON-serialisable data-quality report for a candle frame."""

    timeframe = normalise_timeframe(timeframe)
    if frame.empty:
        return {
            "rows": 0,
            "validation_ok": False,
            "issues": ["frame is empty"],
            "missing_bars": 0,
            "duplicates": 0,
            "ohlc_errors": ["frame is empty"],
        }

    duplicates = find_duplicates(frame)
    missing = find_missing(frame, timeframe)
    ohlc_errors = validate_ohlc(frame)
    expected = expected_timestamps(frame, timeframe)
    rows = int(len(frame))
    coverage = round(100.0 * rows / len(expected), 2) if len(expected) else 0.0

    last = frame["timestamp"].max()
    current = now or datetime.now(timezone.utc)
    age_minutes = max(0.0, (current - last.to_pydatetime()).total_seconds() / 60.0)

    source = str(frame["source"].iloc[0]) if "source" in frame.columns else "unknown"
    issues: list[str] = []
    if duplicates:
        issues.append(f"{len(duplicates)} duplicate timestamp(s)")
    if missing:
        issues.append(f"{len(missing)} missing bar(s) inside the covered range")
    issues.extend(ohlc_errors)

    return {
        "rows": rows,
        "start": frame["timestamp"].min().isoformat(),
        "end": last.isoformat(),
        "timeframe": timeframe,
        "source": source,
        "is_synthetic": "synthetic" in source or "mock" in source,
        "duplicates": len(duplicates),
        "duplicate_examples": duplicates[:max_examples],
        "missing_bars": len(missing),
        "missing_examples": missing[:max_examples],
        "expected_bars": int(len(expected)),
        "coverage_pct": coverage,
        "ohlc_errors": ohlc_errors,
        "validation_ok": not ohlc_errors and not duplicates,
        "last_bar_age_minutes": round(age_minutes, 1),
        "holidays_not_modelled": True,
        "issues": issues,
    }


def assert_frame_integrity(frame: pd.DataFrame) -> None:
    """Raise if a stored frame is structurally unusable for analysis."""

    if frame is None or len(frame) == 0:
        raise CandleValidationError("No candles available")
    if not np.isfinite(frame[["open", "high", "low", "close"]].to_numpy()).all():
        raise CandleValidationError("Candle frame contains non-finite prices")


SUPPORTED_SYMBOL_TEXT = ", ".join(SUPPORTED_SYMBOLS)
