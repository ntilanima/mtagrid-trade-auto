"""Market-regime detection from a prepared indicator frame.

The regime is a *reading*, not a promise: it classifies the current bar into one
of the regimes a strategy declares it suits, using trend strength (ADX), the EMA
stack, MACD impulse, ATR relative to its own recent median, and a range-breakout
test. Every number comes from :func:`app.indicators.technical.add_indicators` on
the same bars the strategy saw — no look-ahead, no invention.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import pandas as pd

__all__ = ["REGIMES", "RegimeResult", "detect_regime"]

REGIMES = (
    "trending",
    "ranging",
    "breakout",
    "high_vol",
    "low_vol",
    "momentum",
    "uncertain",
)

TREND_ADX = 25.0
RANGE_ADX = 20.0
EMA_GAP_PCT = 0.05
MACD_IMPULSE_ATR = 0.15
HIGH_VOL_MULTIPLE = 1.5
LOW_VOL_MULTIPLE = 0.7
BREAKOUT_RANGE_MULTIPLE = 1.8
BREAKOUT_LOOKBACK = 20


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(number) or math.isinf(number)) else number


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


@dataclass(frozen=True)
class RegimeResult:
    """One classification of one bar, with the evidence behind it."""

    primary: str
    flags: tuple[str, ...]
    confidence: float
    metrics: dict[str, Any]

    def suits(self, regimes: tuple[str, ...]) -> bool:
        """Whether a strategy that suits ``regimes`` applies to this reading.

        An empty ``regimes`` means "any regime", so such a strategy always applies.
        """

        if not regimes:
            return True
        return bool(set(regimes) & set(self.flags)) or self.primary in regimes

    def to_dict(self) -> dict[str, Any]:
        return {
            "primary": self.primary,
            "flags": list(self.flags),
            "confidence": round(self.confidence, 3),
            "metrics": {
                key: (None if value is None else round(value, 4))
                if isinstance(value, (int, float))
                else value
                for key, value in self.metrics.items()
            },
        }


def _uncertain(reason: str) -> RegimeResult:
    return RegimeResult(
        primary="uncertain",
        flags=("uncertain",),
        confidence=0.0,
        metrics={"reason": reason},
    )


def detect_regime(prepared: pd.DataFrame, index: int = -1) -> RegimeResult:
    """Classify the regime at ``index`` (default: the latest bar)."""

    if prepared is None or len(prepared) == 0:
        return _uncertain("no bars")
    position = index if index >= 0 else len(prepared) + index
    if position < 0 or position >= len(prepared):
        return _uncertain("index out of range")

    required = ("close", "high", "low", "adx14", "atr14", "ema20", "ema50", "ema200")
    missing = [column for column in required if column not in prepared.columns]
    if missing:
        return _uncertain("missing indicators: " + ", ".join(missing))

    row = prepared.iloc[position]
    close = _num(row["close"])
    high = _num(row["high"])
    low = _num(row["low"])
    adx = _num(row["adx14"])
    atr = _num(row["atr14"])
    ema20 = _num(row["ema20"])
    ema50 = _num(row["ema50"])
    ema200 = _num(row["ema200"])
    if (
        None in (close, high, low, adx, atr, ema20, ema50, ema200)
        or close <= 0
        or atr <= 0
    ):
        return _uncertain("indicators not warmed up")

    atr_pct = atr / close * 100.0
    ema_gap_pct = abs(ema50 - ema200) / close * 100.0
    hist = _num(row["macd_hist"]) if "macd_hist" in prepared.columns else None
    macd_impulse = abs(hist) / atr if hist is not None else 0.0
    macd_direction_agrees = hist is not None and ((hist > 0) == (ema20 > ema50))

    # Volatility context: ATR% against its own recent median.
    atr_series = pd.to_numeric(prepared["atr14"], errors="coerce")
    close_series = pd.to_numeric(prepared["close"], errors="coerce")
    atr_pct_series = (atr_series / close_series * 100.0).dropna().tail(100)
    median_atr_pct = float(atr_pct_series.median()) if len(atr_pct_series) else atr_pct
    high_vol = median_atr_pct > 0 and atr_pct >= median_atr_pct * HIGH_VOL_MULTIPLE
    low_vol = median_atr_pct > 0 and atr_pct <= median_atr_pct * LOW_VOL_MULTIPLE

    # Breakout: last bar range expands and close clears the prior N-bar extreme.
    true_range = max(high - low, abs(high - close), abs(low - close))
    prior = prepared.iloc[max(0, position - BREAKOUT_LOOKBACK):position]
    breakout = False
    if len(prior) >= 5:
        prior_high = _num(pd.to_numeric(prior["high"], errors="coerce").max())
        prior_low = _num(pd.to_numeric(prior["low"], errors="coerce").min())
        expanded = true_range >= atr * BREAKOUT_RANGE_MULTIPLE
        breakout = bool(
            expanded
            and (
                (prior_high is not None and close > prior_high)
                or (prior_low is not None and close < prior_low)
            )
        )

    trending = adx >= TREND_ADX and ema_gap_pct >= EMA_GAP_PCT
    ranging = adx < RANGE_ADX
    momentum = macd_impulse >= MACD_IMPULSE_ATR and macd_direction_agrees

    flags: list[str] = []
    if breakout:
        flags.append("breakout")
    if trending:
        flags.append("trending")
    if ranging:
        flags.append("ranging")
    if momentum:
        flags.append("momentum")
    if high_vol:
        flags.append("high_vol")
    if low_vol:
        flags.append("low_vol")

    if breakout:
        primary = "breakout"
    elif trending:
        primary = "trending"
    elif ranging:
        primary = "ranging"
    elif high_vol:
        primary = "high_vol"
    elif momentum:
        primary = "momentum"
    elif low_vol:
        primary = "low_vol"
    else:
        primary = "uncertain"
    if not flags:
        flags = ["uncertain"]

    if primary == "trending":
        confidence = _clamp((adx - TREND_ADX) / 25.0 + ema_gap_pct / 0.5)
    elif primary == "ranging":
        confidence = _clamp((RANGE_ADX - adx) / RANGE_ADX)
    elif primary == "breakout":
        confidence = _clamp((true_range / atr - BREAKOUT_RANGE_MULTIPLE) / 2.0 + 0.4)
    elif primary in ("high_vol", "low_vol"):
        ratio = atr_pct / median_atr_pct if median_atr_pct else 1.0
        confidence = _clamp(abs(ratio - 1.0))
    elif primary == "momentum":
        confidence = _clamp(macd_impulse / (MACD_IMPULSE_ATR * 4))
    else:
        confidence = 0.0

    return RegimeResult(
        primary=primary,
        flags=tuple(flags),
        confidence=confidence,
        metrics={
            "adx": adx,
            "atr_pct": atr_pct,
            "median_atr_pct": median_atr_pct,
            "ema_gap_pct": ema_gap_pct,
            "macd_impulse": macd_impulse,
            "true_range_multiple": true_range / atr,
        },
    )

