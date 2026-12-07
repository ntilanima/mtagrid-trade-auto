from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from app.db.models import CandleRecord
from app.market_data.base import DataSourceConflict
from app.market_data.instruments import SUPPORTED_SYMBOLS, SUPPORTED_TIMEFRAMES
from app.market_data.quality import (
    find_missing,
    normalise_candles,
    expected_timestamps,
    quality_report,
    session_open_mask,
    validate_ohlc,
)
from app.market_data.storage import load_candles, upsert_candles
from app.market_data.synthetic import generate_synthetic_candles

END = datetime(2025, 6, 1, tzinfo=timezone.utc)


def test_synthetic_is_deterministic_and_ohlc_consistent():
    first = generate_synthetic_candles("EURUSD", "H1", 200, end=END)
    second = generate_synthetic_candles("EURUSD", "H1", 200, end=END)
    pd.testing.assert_frame_equal(first, second)
    assert validate_ohlc(first) == []
    assert first["source"].unique().tolist() == ["synthetic"]
    assert first["timestamp"].is_monotonic_increasing


def test_synthetic_covers_every_symbol_and_timeframe():
    for symbol in SUPPORTED_SYMBOLS:
        for timeframe in SUPPORTED_TIMEFRAMES:
            frame = generate_synthetic_candles(symbol, timeframe, 80, end=END)
            assert len(frame) == 80
            assert validate_ohlc(frame) == []


def test_one_minute_frames_are_bounded_and_reproducible():
    """M1 is generated over a bounded recent window, not from the 2024 anchor.

    A 1-minute series from the anchor is over a million bars; materialising it on
    every request would be a megabyte-scale allocation for history nobody keeps.
    The bound is why a one-minute bar is stable per (end, limit) window rather
    than per bar, and both halves of that trade are pinned here.
    """

    frame = generate_synthetic_candles("XAUUSD", "M1", 300, end=END)
    assert len(frame) == 300
    assert validate_ohlc(frame) == []
    assert frame["source"].unique().tolist() == ["synthetic"]
    # Gold, not a yen pair: two decimals at a plausible metal price.
    assert frame["close"].between(1_000, 10_000).all()
    again = generate_synthetic_candles("XAUUSD", "M1", 300, end=END)
    pd.testing.assert_frame_equal(frame, again)


def test_synthetic_candles_follow_the_fx_week():
    """No bars outside the FX session, and no phantom gaps because of it."""

    frame = generate_synthetic_candles("EURUSD", "H1", 200, end=END)
    index = pd.DatetimeIndex(frame["timestamp"])

    assert session_open_mask(index).all()
    # Friday from 21:00 and the Saturday/Sunday daytime are not trading time.
    assert not ((index.dayofweek == 4) & (index.hour >= 21)).any()
    report = quality_report(frame, "H1")
    assert report["missing_bars"] == 0
    assert report["coverage_pct"] == 100.0


def test_quality_report_detects_missing_bars():
    frame = generate_synthetic_candles("EURUSD", "H1", 200, end=END)
    broken = frame.drop(index=50).reset_index(drop=True)
    missing = find_missing(broken, "H1")
    assert len(missing) == 1
    report = quality_report(broken, "H1")
    assert report["missing_bars"] == 1
    assert report["validation_ok"] is True


def test_validate_ohlc_flags_bad_candles():
    frame = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(["2025-01-01T00:00Z", "2025-01-01T01:00Z"]),
            "open": [1.1, 1.1],
            "high": [1.05, 1.2],  # first high is below open/close
            "low": [1.0, 1.15],  # second low is above open
            "close": [1.1, 1.2],
            "volume": [10, 10],
            "source": ["test", "test"],
        }
    )
    problems = validate_ohlc(frame)
    assert any("high below open/close" in problem for problem in problems)
    assert any("low above open/close" in problem for problem in problems)


def test_normalisation_deduplicates_and_sorts():
    frame = generate_synthetic_candles("EURUSD", "H1", 50, end=END)
    duplicated = pd.concat([frame, frame.tail(2)], ignore_index=True)
    clean = normalise_candles(duplicated, "EURUSD", "H1", source="synthetic")
    assert clean["timestamp"].is_monotonic_increasing
    assert not clean["timestamp"].duplicated().any()


def test_storage_upserts_incrementally(session, clean_db):
    frame = generate_synthetic_candles("EURUSD", "H1", 100, end=END)
    first = upsert_candles(session, frame, "EURUSD", "H1", "synthetic")
    session.commit()
    assert first["inserted"] == 100
    assert first["updated"] == 0

    second = upsert_candles(session, frame, "EURUSD", "H1", "synthetic")
    session.commit()
    assert second["inserted"] == 0
    assert second["updated"] == 0

    extended = generate_synthetic_candles("EURUSD", "H1", 110, end=END)
    third = upsert_candles(session, extended, "EURUSD", "H1", "synthetic")
    session.commit()
    assert third["inserted"] == 10

    loaded = load_candles(session, "EURUSD", "H1", limit=110)
    assert len(loaded) == 110
    assert loaded["source"].unique().tolist() == ["synthetic"]
    assert session.query(CandleRecord).count() == 110


def test_storage_refuses_to_mix_synthetic_and_real_data(session, clean_db):
    frame = generate_synthetic_candles("EURUSD", "H1", 50, end=END)
    upsert_candles(session, frame, "EURUSD", "H1", "synthetic")
    session.commit()

    with pytest.raises(DataSourceConflict):
        upsert_candles(session, frame, "EURUSD", "H1", "broker-feed")
    session.rollback()


def test_a_concurrent_sync_is_a_no_op_instead_of_a_duplicate_key_error(session, clean_db):
    """Two requests may sync the same bars; the second must not 500."""

    frame = generate_synthetic_candles("EURUSD", "H1", 60, end=END)
    first = upsert_candles(session, frame, "EURUSD", "H1", "synthetic")
    session.commit()
    assert first["inserted"] == 60

    # A second writer that saw the same "missing" bars before the first commit.
    from app.db.database import SessionLocal

    other = SessionLocal()
    try:
        second = upsert_candles(other, frame, "EURUSD", "H1", "synthetic")
        other.commit()
    finally:
        other.close()
    assert second["inserted"] == 0
    assert second["updated"] == 0
    assert session.query(CandleRecord).count() == 60


def test_the_conflict_safe_insert_is_idempotent(session, clean_db):
    from app.market_data.storage import _insert_ignoring_conflicts

    rows = [
        {
            "symbol": "EURUSD",
            "timeframe": "H1",
            "timestamp": pd.Timestamp("2025-01-01T00:00Z").to_pydatetime(),
            "source": "csv",
            "is_synthetic": False,
            "ingested_at": datetime.now(timezone.utc),
            "open": 1.1,
            "high": 1.2,
            "low": 1.0,
            "close": 1.15,
            "volume": 1.0,
        }
    ]
    _insert_ignoring_conflicts(session, rows)
    session.flush()
    _insert_ignoring_conflicts(session, rows)  # must not raise
    session.flush()
    session.rollback()


def test_weekend_boundaries_are_not_reported_as_missing_bars():
    """A normal FX weekend must not look like a data defect.

    The grid used to include Friday night, so every week contributed phantom
    "missing" bars and the console showed a gap count that meant nothing.
    """

    frame = generate_synthetic_candles("EURUSD", "H1", 400, end=END)
    report = quality_report(frame, "H1")

    assert report["missing_bars"] == 0
    assert report["coverage_pct"] == 100.0
    assert report["session"]["weekends_excluded"] is True
    assert report["session"]["holidays_modelled"] is False


def test_the_expected_grid_stops_at_the_friday_close():
    frame = generate_synthetic_candles("EURUSD", "H1", 400, end=END)
    grid = expected_timestamps(frame, "H1")

    friday_night = (grid.dayofweek == 4) & (grid.hour >= 21)
    assert not friday_night.any()
    assert not (grid.dayofweek == 5).any()
    # Sunday evening is trading time.
    assert ((grid.dayofweek == 6) & (grid.hour >= 21)).any()


def test_coverage_cannot_exceed_one_hundred_percent():
    """A bar outside the session must not inflate coverage."""

    frame = generate_synthetic_candles("EURUSD", "H1", 120, end=END)
    extra = frame.tail(1).copy()
    extra["timestamp"] = pd.Timestamp("2025-05-30 22:00", tz="UTC")  # Friday night
    stretched = pd.concat([frame, extra], ignore_index=True).sort_values("timestamp")

    report = quality_report(stretched, "H1")

    assert report["coverage_pct"] <= 100.0


def test_the_expected_grid_opens_at_the_sunday_session_start():
    """22:00 UTC is what this broker does; 21:00 produced three phantom gaps."""

    from app.market_data.quality import FX_WEEK_OPEN_HOUR_UTC, FX_WEEK_CLOSE_HOUR_UTC

    assert FX_WEEK_OPEN_HOUR_UTC == 22
    assert FX_WEEK_CLOSE_HOUR_UTC == 21

    frame = generate_synthetic_candles("EURUSD", "H1", 400, end=END)
    grid = expected_timestamps(frame, "H1")
    sunday = grid[grid.dayofweek == 6]

    assert sunday.hour.min() == FX_WEEK_OPEN_HOUR_UTC
    assert 21 not in set(sunday.hour.tolist())
