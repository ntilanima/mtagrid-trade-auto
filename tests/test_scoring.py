from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.indicators.technical import add_indicators
from app.strategies.base import TradeSignal
from app.strategies.scoring import (
    DEFAULT_WEIGHTS,
    FactorEvidence,
    ScoringConfig,
    SignalScorer,
    score_setup,
)

BARS = 420


def trend_frame(slope: float, bars: int = BARS, wave: float = 0.0008) -> pd.DataFrame:
    """A deterministic trend with gentle pullbacks (no random seed needed)."""

    index = np.arange(bars, dtype="float64")
    close = 1.1000 + slope * index + wave * np.sin(index / 9.0)
    spread = 0.0006 + 0.0002 * np.abs(np.cos(index / 7.0))
    return pd.DataFrame(
        {
            "open": close - 0.0001,
            "high": close + spread,
            "low": close - spread,
            "close": close,
            "volume": np.full(bars, 1000.0),
        }
    )


def flat_frame(bars: int = BARS) -> pd.DataFrame:
    index = np.arange(bars, dtype="float64")
    close = 1.1000 + 0.0008 * np.sin(index / 9.0) + 0.0004 * np.sin(index / 2.3)
    spread = 0.0006 + 0.0002 * np.abs(np.cos(index / 7.0))
    return pd.DataFrame(
        {
            "open": close - 0.0001,
            "high": close + spread,
            "low": close - spread,
            "close": close,
            "volume": np.full(bars, 1000.0),
        }
    )


def prepared(frame: pd.DataFrame) -> pd.DataFrame:
    return add_indicators(frame)


def make_signal(direction: str, prepared_frame: pd.DataFrame) -> TradeSignal:
    row = prepared_frame.iloc[-1]
    entry = float(row["close"])
    atr_value = float(row["atr14"])
    sign = 1 if direction == "BUY" else -1
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction=direction,
        bar_time=pd.Timestamp(row["timestamp"]).to_pydatetime()
        if "timestamp" in prepared_frame.columns
        else datetime(2025, 6, 2, tzinfo=timezone.utc),
        entry_price=entry,
        stop_price=entry - sign * 1.5 * atr_value,
        target_price=entry + sign * 3.0 * atr_value,
        atr=atr_value,
        rsi=float(row["rsi14"]),
        adx=float(row["adx14"]),
        reasons=("unit-test",),
    )


# --- verdicts -------------------------------------------------------
def test_an_uptrend_scores_buy_with_evidence():
    score = score_setup(prepared(trend_frame(0.0004)))
    assert score.direction == "BUY", score.blockers
    assert score.confidence > 0.3
    names = {item.name for item in score.evidence}
    assert {"trend", "ema_stack", "trend_strength", "macd"} <= names

    trend = next(item for item in score.evidence if item.name == "trend")
    assert trend.direction == 1
    assert trend.strength > 0
    assert "EMA50 is above EMA200" in trend.detail


def test_a_downtrend_scores_sell():
    score = score_setup(prepared(trend_frame(-0.0004)))
    assert score.direction == "SELL", score.blockers
    trend = next(item for item in score.evidence if item.name == "trend")
    assert trend.direction == -1
    assert "below" in trend.detail


def test_a_range_scores_hold_with_a_reason():
    score = score_setup(prepared(flat_frame()))
    assert score.direction == "HOLD"
    assert score.blockers
    assert set(score.blockers) & {"ADX_BELOW_FLOOR", "WEAK_NET_SCORE", "LOW_AGREEMENT"}


def test_confidence_is_published_as_ordinal_not_as_a_probability():
    payload = score_setup(prepared(trend_frame(0.0004))).to_dict()
    assert payload["confidence_scale"] == "ordinal_0_1_not_a_probability"
    assert 0.0 <= payload["confidence"] <= 1.0
    assert payload["advisory_only"] is True
    assert payload["can_execute"] is False


def test_hold_still_reports_the_components():
    score = score_setup(prepared(flat_frame()))
    assert -1.0 <= score.score <= 1.0
    assert 0.0 <= score.agreement <= 1.0
    assert score.available_factors >= 3
    assert score.to_dict()["evidence"]


# --- causality and determinism --------------------------------------
def test_scoring_is_causal():
    frame = prepared(trend_frame(0.0004))
    index = 300
    live = score_setup(frame, index)
    truncated = score_setup(frame.iloc[: index + 1].reset_index(drop=True), -1)

    assert live.direction == truncated.direction
    assert live.confidence == truncated.confidence
    assert live.score == truncated.score
    assert live.blockers == truncated.blockers


def test_scoring_is_deterministic():
    frame = prepared(trend_frame(0.0004))
    assert score_setup(frame).to_dict() == score_setup(frame).to_dict()


def test_missing_factor_data_is_reported_not_guessed():
    # A frame without indicator columns may not be scored as neutral: every
    # factor is unavailable, so the score says so instead of inventing 50/50.
    raw = trend_frame(0.0004, bars=40)
    score = score_setup(raw)

    assert score.direction == "HOLD"
    assert score.available_factors == 0
    assert "INSUFFICIENT_DATA" in score.blockers
    assert score.confidence == 0.0

    # A not-yet-defined factor is omitted, not counted as agreement.
    short = score_setup(prepared(trend_frame(0.0004, bars=22)))
    assert "trend" not in {item.name for item in short.evidence}


def test_an_empty_frame_is_refused():
    empty = add_indicators(trend_frame(0.0004, bars=30)).iloc[0:0]
    with pytest.raises(ValueError):
        score_setup(empty)


# --- higher timeframe ----------------------------------------------
def test_higher_timeframe_conflict_forces_hold():
    base = prepared(trend_frame(0.0004))
    opposing = prepared(trend_frame(-0.0012))
    score = score_setup(base, higher_timeframe=opposing)

    assert "HTF_CONFLICT" in score.blockers
    assert score.direction == "HOLD"


def test_required_higher_timeframe_must_be_provided():
    config = ScoringConfig(htf_required=True)
    score = score_setup(prepared(trend_frame(0.0004)), config=config)
    assert "NO_HTF_CONFIRMATION" in score.blockers
    assert score.direction == "HOLD"


# --- attaching to a signal -------------------------------------------
def test_attaching_agrees_with_a_signal_in_the_scored_direction():
    frame = prepared(trend_frame(0.0004))
    score = score_setup(frame)
    signal = make_signal(score.direction, frame)

    attached = SignalScorer().attach(signal, frame)
    assert attached.agrees is True
    assert attached.confidence > 0
    assert attached.setup.direction == score.direction
    assert attached.to_dict()["confidence_scale"] == (
        "ordinal_0_1_not_a_probability"
    )


def test_attaching_to_the_opposite_direction_reports_no_agreement():
    frame = prepared(trend_frame(0.0004))
    signal = make_signal("SELL", frame)

    attached = SignalScorer().attach(signal, frame)
    assert attached.agrees is False
    assert attached.confidence == 0.0


def test_attaching_never_mutates_the_signal():
    frame = prepared(trend_frame(0.0004))
    signal = make_signal("BUY", frame)
    before = signal.to_dict()

    SignalScorer().attach(signal, frame)
    assert signal.to_dict() == before


def test_a_hold_signal_cannot_be_attached():
    frame = prepared(trend_frame(0.0004))
    with pytest.raises(ValueError):
        SignalScorer().attach(make_signal("HOLD", frame), frame)


# --- independence from the strategy ---------------------------------
def test_the_scorer_does_not_import_the_strategy():
    source = Path("app/strategies/scoring.py").read_text(encoding="utf-8")
    assert "ema_trend" not in source
    assert "get_strategy" not in source
    assert "EmaTrend" not in source


def test_the_scorer_is_independent_of_the_strategy_verdict(candles):
    """A frame with no strategy setup is still scored, from evidence alone."""

    strategy_prepared = add_indicators(candles)
    scorer_prepared = strategy_prepared

    from app.strategies import EmaTrendStrategy

    strategy = EmaTrendStrategy()
    prepared_frame = strategy.prepare(candles)
    signals = [
        index
        for index in range(len(prepared_frame))
        if strategy.evaluate(prepared_frame, index) is not None
    ]
    quiet = [
        index
        for index in range(300, len(prepared_frame))
        if index not in signals
    ]
    assert quiet, "fixture should contain bars without a strategy setup"

    scored = score_setup(scorer_prepared, quiet[-1])
    assert scored.direction in ("BUY", "SELL", "HOLD")
    assert scored.available_factors >= 3


def test_evidence_contributions_are_weighted_and_signed():
    evidence = FactorEvidence("trend", 1, 1.0, 0.5, "unit")
    assert evidence.contribution == pytest.approx(0.5)
    assert FactorEvidence("trend", -1, 2.0, 0.25, "unit").contribution == pytest.approx(
        -0.5
    )
    with pytest.raises(ValueError):
        FactorEvidence("trend", 2, 1.0, 0.5, "bad direction")


def test_weights_must_be_non_negative():
    with pytest.raises(ValueError):
        ScoringConfig(weights={"trend": -1.0})


def test_hold_threshold_must_be_a_fraction():
    with pytest.raises(ValueError):
        ScoringConfig(hold_threshold=0.0)


def test_default_weights_cover_every_factor():
    assert set(DEFAULT_WEIGHTS) == {
        "trend",
        "ema_stack",
        "momentum",
        "trend_strength",
        "macd",
        "stoch_rsi",
        "bollinger",
        "support_resistance",
        "higher_timeframe",
    }
