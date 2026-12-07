"""M5 — one deterministic verdict about market data.

The gap this closes: integrity was checked in three places with three vocabularies
(`quality.py`, `risk/gate.py`, `engines/policies.py`), so "the data is fine" was an
inference from three silences rather than a statement anyone made.

The property under test is narrow and absolute: **only PASS approves**, and every
failure mode has a stable code. A guard that can be talked into "probably fine" is
worse than no guard, because it would be believed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.broker.models import InstrumentSpec, Quote
from app.config import Settings
from app.market_data.guard import (
    DATA_DUPLICATES,
    DATA_ERROR,
    DATA_FEED,
    DATA_GAPS,
    DATA_MISSING,
    DATA_OHLC,
    DATA_OK,
    DATA_QUOTE_INVALID,
    DATA_QUOTE_MISSING,
    DATA_SESSION,
    DATA_SPREAD,
    DATA_STALE,
    DATA_SYMBOL_UNSUPPORTED,
    DATA_TIMEFRAME_UNSUPPORTED,
    DATA_TIMEOUT,
    STATUS_BLOCKED,
    STATUS_ERROR,
    STATUS_PASS,
    STATUS_TIMEOUT,
    DataGuard,
)

START = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)


def bars(count: int = 30, *, start: datetime = START, duplicate: bool = False) -> pd.DataFrame:
    stamps = [start + timedelta(hours=index) for index in range(count)]
    if duplicate and count > 2:
        stamps[-1] = stamps[-2]
    return pd.DataFrame(
        {
            "timestamp": pd.to_datetime(stamps, utc=True),
            "open": [1.1000] * count,
            "high": [1.1005] * count,
            "low": [1.0995] * count,
            "close": [1.1000] * count,
            "volume": [100] * count,
            "source": ["synthetic"] * count,
        }
    )


def spec() -> InstrumentSpec:
    return InstrumentSpec(
        broker="mt5",
        symbol="EURUSD",
        broker_symbol="EURUSD",
        digits=5,
        pip_size=0.0001,
        contract_size=100_000.0,
        volume_min=0.01,
        volume_max=50.0,
        volume_step=0.01,
    )


def quote(bid: float = 1.09995, ask: float = 1.10005) -> Quote:
    return Quote(symbol="EURUSD", bid=bid, ask=ask)


def guard(**overrides) -> DataGuard:
    values = dict(_env_file=None, max_spread_pips=2.0, max_data_age_multiple=3.0)
    values.update(overrides)
    return DataGuard(Settings(**values))


def judge(frame=None, **kwargs):
    kwargs.setdefault("symbol", "EURUSD")
    kwargs.setdefault("timeframe", "H1")
    kwargs.setdefault("frame", bars() if frame is None else frame)
    return guard().evaluate(**kwargs)


# --- the happy path ---------------------------------------------------------
def test_good_data_passes():
    verdict = judge(quote=quote(), spec=spec())

    assert verdict.status == STATUS_PASS
    assert verdict.code == DATA_OK
    assert verdict.ok is True
    assert verdict.checks["OHLC_INTEGRITY"] is True
    assert verdict.checks["NO_DUPLICATES"] is True
    assert verdict.facts["rows"] == 30


def test_a_frame_alone_is_enough_when_no_quote_was_asked_about():
    assert judge().ok is True


# --- structural failures each have their own code --------------------------
def test_an_unknown_symbol_is_refused_before_anything_else():
    verdict = judge(symbol="NOTAPAIR")

    assert verdict.status == STATUS_BLOCKED
    assert verdict.code == DATA_SYMBOL_UNSUPPORTED


def test_an_unknown_timeframe_is_refused():
    assert judge(timeframe="M7").code == DATA_TIMEFRAME_UNSUPPORTED


def test_no_candles_is_missing_data_not_an_empty_pass():
    verdict = judge(frame=pd.DataFrame())

    assert verdict.status == STATUS_BLOCKED
    assert verdict.code == DATA_MISSING
    assert verdict.ok is False


def test_too_few_candles_is_refused_when_a_minimum_is_stated():
    verdict = judge(frame=bars(3), min_rows=10)

    assert verdict.code == DATA_MISSING
    assert verdict.facts["rows"] == 3


def test_duplicate_timestamps_are_refused():
    verdict = judge(frame=bars(duplicate=True))

    assert verdict.code == DATA_DUPLICATES
    assert verdict.facts["duplicates"] == 1


def test_naive_timestamps_are_refused():
    frame = bars()
    frame["timestamp"] = frame["timestamp"].dt.tz_localize(None)

    assert judge(frame=frame).code == "DATA_TIMESTAMPS"


def test_out_of_order_timestamps_are_refused():
    frame = bars()
    frame = pd.concat([frame.iloc[5:], frame.iloc[:5]]).reset_index(drop=True)

    assert judge(frame=frame).code == "DATA_TIMESTAMPS"


def test_broken_ohlc_is_refused():
    frame = bars()
    frame.loc[3, "high"] = frame.loc[3, "low"] - 1.0  # high < low

    verdict = judge(frame=frame)

    assert verdict.code == DATA_OHLC
    assert verdict.facts["ohlc_problems"]


def test_gaps_are_reported_but_only_blocked_when_the_policy_says_so():
    frame = bars().drop(index=[10, 11, 12]).reset_index(drop=True)

    reported = judge(frame=frame)
    blocked = judge(frame=frame, block_on_gaps=True)

    assert reported.ok is True
    assert reported.facts["missing_bars"] == 3
    assert reported.checks["NO_GAPS"] is True
    assert blocked.code == DATA_GAPS
    assert blocked.ok is False


# --- freshness --------------------------------------------------------------
def test_a_stale_bar_is_refused_when_a_reference_clock_is_supplied():
    """H1 allows 3 bars of slack = 180 minutes; this bar is 13 hours old."""

    verdict = judge(now=datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc))

    assert verdict.status == STATUS_BLOCKED
    assert verdict.code == DATA_STALE
    assert verdict.facts["bar_age_minutes"] > verdict.facts["max_age_minutes"]


def test_a_current_bar_passes():
    # The last bar is 11:00; 11:30 is inside the 180-minute allowance.
    verdict = judge(now=datetime(2026, 12, 7, 11, 30, tzinfo=timezone.utc))

    assert verdict.ok is True
    assert verdict.checks["FRESH"] is True


def test_staleness_is_only_judged_when_a_clock_is_given():
    """With no reference clock there is no honest staleness claim to make."""

    verdict = judge()

    assert verdict.ok is True
    assert "FRESH" not in verdict.checks
    assert "bar_age_minutes" not in verdict.facts


# --- the executable quote ---------------------------------------------------
def test_a_missing_quote_is_refused_when_an_order_is_about_to_be_priced():
    """With no quote, an order would be priced from a bar close — a price nobody quotes."""

    verdict = judge(quote=None, require_quote=True, spec=spec())

    assert verdict.code == DATA_QUOTE_MISSING
    assert verdict.checks["QUOTE_PRESENT"] is False


def test_a_missing_quote_is_not_a_question_when_only_candles_are_judged():
    assert judge(quote=None, require_quote=False).ok is True



def test_a_crossed_quote_is_refused():
    verdict = judge(quote=quote(bid=1.1001, ask=1.1000), spec=spec())

    assert verdict.code == DATA_QUOTE_INVALID
    assert verdict.checks["QUOTE_VALID"] is False


def test_a_spread_over_the_limit_is_refused():
    verdict = judge(quote=quote(bid=1.0950, ask=1.1050), spec=spec())

    assert verdict.code == DATA_SPREAD
    assert verdict.facts["spread_pips"] == pytest.approx(100.0)


def test_a_quote_without_a_pip_size_cannot_be_measured_and_is_refused():
    """Rule 2: an unmeasurable spread is a refusal, not a pass."""

    verdict = judge(quote=quote(), spec=None)

    assert verdict.code == DATA_SPREAD
    assert "pip size is unknown" in verdict.message


# --- session, feed, error, timeout -----------------------------------------
def test_a_closed_session_is_refused_with_the_reason():
    verdict = judge(session_ok=False, session_reason="weekend")

    assert verdict.code == DATA_SESSION
    assert "weekend" in verdict.message


def test_an_unhealthy_feed_is_refused():
    assert judge(feed_healthy=False).code == DATA_FEED


def test_an_internal_failure_is_error_not_approval():
    class Exploding:
        def __len__(self) -> int:
            return 5

        def __getitem__(self, _key):
            raise RuntimeError("the frame is not a frame")

    verdict = judge(frame=Exploding())

    assert verdict.status == STATUS_ERROR
    assert verdict.code == DATA_ERROR
    assert verdict.ok is False


def test_a_deadline_that_is_already_passed_is_a_timeout():
    verdict = guard().evaluate(
        symbol="EURUSD",
        timeframe="H1",
        frame=bars(),
        timeout_seconds=1e-9,
    )

    assert verdict.status == STATUS_TIMEOUT
    assert verdict.code == DATA_TIMEOUT
    assert verdict.ok is False


# --- the invariant ----------------------------------------------------------
@pytest.mark.parametrize(
    "kwargs",
    [
        {"frame": pd.DataFrame()},
        {"symbol": "NOTAPAIR"},
        {"timeframe": "M7"},
        {"frame": bars(duplicate=True)},
        {"session_ok": False},
        {"feed_healthy": False},
        {"quote": quote(bid=1.0950, ask=1.1050), "spec": spec()},
    ],
)
def test_only_pass_ever_approves(kwargs):
    """The whole point: nothing bad may return ok=True."""

    verdict = judge(**kwargs)

    assert verdict.ok is False
    assert verdict.status in {STATUS_BLOCKED, STATUS_ERROR, STATUS_TIMEOUT}


# --- the worker consults it -------------------------------------------------
def test_a_worker_produces_no_signal_from_duplicate_bars(clean_db):
    """The adjudicator is not advisory: a failed verdict stops the strategy."""

    from test_engine_worker import FakeAdapter, FakeStrategy, _engine, _worker

    def duplicated_rows(symbol, timeframe, limit):
        # Two bars share a timestamp: the ambiguity a broker re-send produces.
        stamp = datetime(2026, 1, 5, tzinfo=timezone.utc).timestamp()
        return [
            {
                "timestamp": datetime.fromtimestamp(
                    stamp + (index // 2) * 3600, tz=timezone.utc
                ),
                "open": 1.1,
                "high": 1.1005,
                "low": 1.0995,
                "close": 1.1,
                "volume": 100,
            }
            for index in range(12)
        ]

    bundle = _engine(mode="demo")
    worker = _worker(
        bundle,
        market_data=duplicated_rows,
        strategy=FakeStrategy(),
        adapter=FakeAdapter(),
    )

    result = worker.tick()

    assert result["signals"] == 0, "a duplicated bar grid must not produce a signal"
    assert any("DATA_DUPLICATES" in note for note in result["notes"])
    assert worker.last_data_verdict is not None
    assert worker.last_data_verdict.ok is False


def test_a_worker_records_a_pass_verdict_for_clean_bars(clean_db):
    from test_engine_worker import FakeAdapter, FakeStrategy, _engine, _worker

    bundle = _engine(mode="demo")
    worker = _worker(bundle, strategy=FakeStrategy(), adapter=FakeAdapter())

    result = worker.tick()

    assert result["signals"] == 1
    assert worker.last_data_verdict is not None
    assert worker.last_data_verdict.status == STATUS_PASS

