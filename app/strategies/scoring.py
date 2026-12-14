"""Unified multi-factor setup scoring.

The strategy answers *"is there a setup, and where is the bracket?"*.  This
module answers a different question: *"how much independent evidence points
the same way?"*.  It never opens a trade, never sizes a position and never
re-implements the strategy's entry rules — it only reads the indicator
columns the strategy already prepared.

``confidence`` is an **ordinal score in [0, 1]**, built from weighted factor
agreement.  It is *not* a calibrated probability of a winning trade: two
setups can be compared only when both were scored by the same version of this
module.  Calibration would need out-of-sample results, which is exactly what
``docs/SCORING.md`` says is not claimed here.

Every factor reads a single row plus, for the volatility regime, a trailing
window that ends at that row, so scoring is causal: removing future bars
cannot change the score (a test asserts it).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pandas as pd

from app.strategies.base import TradeSignal

__all__ = [
    "DEFAULT_WEIGHTS",
    "FACTOR_ORDER",
    "FactorEvidence",
    "ScoringConfig",
    "SetupScore",
    "SignalScore",
    "SignalScorer",
    "score_setup",
]

#: Directional factors, in the order their evidence is reported.
FACTOR_ORDER = (
    "trend",
    "ema_stack",
    "momentum",
    "trend_strength",
    "macd",
    "stoch_rsi",
    "bollinger",
    "support_resistance",
    "higher_timeframe",
)

DEFAULT_WEIGHTS: Mapping[str, float] = {
    "trend": 1.0,
    "ema_stack": 0.8,
    "momentum": 1.0,
    "trend_strength": 1.2,
    "macd": 0.8,
    "stoch_rsi": 0.5,
    "bollinger": 0.4,
    "support_resistance": 0.6,
    "higher_timeframe": 1.0,
}


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def _value(row: Any, name: str) -> float | None:
    """A finite float from a prepared row, or ``None`` when it is missing."""

    try:
        raw = row.get(name)
    except AttributeError:  # pragma: no cover - a plain dict has no .get
        raw = None
    if raw is None:
        return None
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


@dataclass(frozen=True)
class FactorEvidence:
    name: str
    direction: int
    weight: float
    strength: float
    detail: str

    def __post_init__(self) -> None:
        if self.direction not in (-1, 0, 1):
            raise ValueError("direction must be -1, 0 or 1")
        if self.weight < 0:
            raise ValueError("weight must not be negative")
        if not 0 <= self.strength <= 1:
            raise ValueError("strength must be between 0 and 1")

    @property
    def contribution(self) -> float:
        """Signed, weighted evidence in [-weight, +weight]."""

        return self.direction * self.strength * self.weight

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor": self.name,
            "direction": self.direction,
            "weight": round(float(self.weight), 4),
            "strength": round(float(self.strength), 4),
            "contribution": round(float(self.contribution), 4),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ScoringConfig:
    weights: Mapping[str, float] = field(
        default_factory=lambda: dict(DEFAULT_WEIGHTS)
    )
    hold_threshold: float = 0.30
    min_agreement: float = 0.55
    max_opposing_share: float = 0.45
    adx_floor: float = 18.0
    atr_regime_window: int = 100
    high_volatility_pct: float = 0.90
    sr_proximity_atr: float = 0.75
    thin_volume_ratio: float = 0.40
    min_factors: int = 3
    htf_required: bool = False

    def __post_init__(self) -> None:
        for name, weight in self.weights.items():
            if weight < 0:
                raise ValueError(f"weight for {name!r} must not be negative")
        if not 0 < self.hold_threshold < 1:
            raise ValueError("hold_threshold must be between 0 and 1")
        if not 0 <= self.min_agreement <= 1:
            raise ValueError("min_agreement must be between 0 and 1")
        if not 0 <= self.max_opposing_share <= 1:
            raise ValueError("max_opposing_share must be between 0 and 1")
        if self.adx_floor < 0:
            raise ValueError("adx_floor must not be negative")
        if self.atr_regime_window < 10:
            raise ValueError("atr_regime_window must be at least 10")
        if self.min_factors < 1:
            raise ValueError("min_factors must be at least 1")


@dataclass(frozen=True)
class SetupScore:
    symbol: str
    timeframe: str
    bar_time: datetime | None
    direction: str
    confidence: float
    score: float
    agreement: float
    opposing_share: float
    dampener: float
    volatility_percentile: float | None
    evidence: tuple[FactorEvidence, ...] = ()
    blockers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.direction not in ("BUY", "SELL", "HOLD"):
            raise ValueError("direction must be BUY, SELL or HOLD")
        if not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        if not -1 <= self.score <= 1:
            raise ValueError("score must be between -1 and 1")

    @property
    def available_factors(self) -> int:
        return len(self.evidence)

    @property
    def directional(self) -> bool:
        return self.direction in ("BUY", "SELL")

    def supporting(self) -> tuple[FactorEvidence, ...]:
        """Evidence that agrees with the reported direction."""

        if not self.directional:
            return ()
        sign = 1 if self.direction == "BUY" else -1
        return tuple(item for item in self.evidence if item.direction == sign)

    def reasons(self) -> list[str]:
        return [
            f"{item.name}: {item.detail}" for item in self.supporting()
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "bar_time": None if self.bar_time is None else self.bar_time.isoformat(),
            "direction": self.direction,
            "confidence": round(float(self.confidence), 4),
            # Explicit, so no consumer mistakes it for a probability.
            "confidence_scale": "ordinal_0_1_not_a_probability",
            "score": round(float(self.score), 4),
            "agreement": round(float(self.agreement), 4),
            "opposing_share": round(float(self.opposing_share), 4),
            "dampener": round(float(self.dampener), 4),
            "volatility_percentile": self.volatility_percentile,
            "available_factors": self.available_factors,
            "blockers": list(self.blockers),
            "evidence": [item.to_dict() for item in self.evidence],
            # The scorer is advisory: it never approves or executes.
            "advisory_only": True,
            "can_execute": False,
        }


@dataclass(frozen=True)
class SignalScore:
    """The evidence measured *in the direction of an existing signal*."""

    signal: TradeSignal
    setup: SetupScore
    agrees: bool
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal": self.signal.to_dict(),
            "direction": self.signal.direction,
            "agrees_with_setup": bool(self.agrees),
            "confidence": round(float(self.confidence), 4),
            "confidence_scale": "ordinal_0_1_not_a_probability",
            "supporting": [item.to_dict() for item in self.setup.supporting()],
            "blockers": list(self.setup.blockers),
            "advisory_only": True,
            "can_execute": False,
        }


# --- individual factors --------------------------------------------
def _trend(row: Any, config: ScoringConfig) -> tuple[int, float, str] | None:
    fast = _value(row, "ema50")
    slow = _value(row, "ema200")
    atr_value = _value(row, "atr14")
    if fast is None or slow is None or atr_value is None or atr_value <= 0:
        return None
    separation = fast - slow
    if separation == 0:
        return 0, 0.0, "EMA50 and EMA200 are equal"
    direction = 1 if separation > 0 else -1
    strength = _clamp(abs(separation) / (1.5 * atr_value))
    return (
        direction,
        strength,
        f"EMA50 is {'above' if direction > 0 else 'below'} EMA200 by "
        f"{abs(separation) / atr_value:.2f} ATR",
    )


def _ema_stack(row: Any, config: ScoringConfig) -> tuple[int, float, str] | None:
    spans = (20, 50, 100, 200)
    values = [_value(row, f"ema{span}") for span in spans]
    if any(value is None for value in values):
        return None
    pairs = list(zip(values, values[1:], strict=False))
    up = sum(1 for fast, slow in pairs if fast > slow)
    down = sum(1 for fast, slow in pairs if fast < slow)
    if up == down:
        return 0, 0.0, "EMA stack is mixed"
    direction = 1 if up > down else -1
    strength = _clamp(max(up, down) / len(pairs))
    return (
        direction,
        strength,
        f"{max(up, down)}/{len(pairs)} EMA pairs stacked "
        f"{'up' if direction > 0 else 'down'}",
    )


def _momentum(row: Any, config: ScoringConfig) -> tuple[int, float, str] | None:
    rsi_value = _value(row, "rsi14")
    if rsi_value is None:
        return None
    if rsi_value > 70:
        return 0, 0.0, f"RSI {rsi_value:.1f} is overbought (exhaustion risk)"
    if rsi_value < 30:
        return 0, 0.0, f"RSI {rsi_value:.1f} is oversold (exhaustion risk)"
    direction = 1 if rsi_value >= 50 else -1
    strength = _clamp(abs(rsi_value - 50) / 20)
    return (
        direction,
        strength,
        f"RSI {rsi_value:.1f} is {'above' if direction > 0 else 'below'} 50",
    )


def _trend_strength(
    row: Any, config: ScoringConfig
) -> tuple[int, float, str] | None:
    adx_value = _value(row, "adx14")
    plus = _value(row, "plus_di")
    minus = _value(row, "minus_di")
    if adx_value is None or plus is None or minus is None:
        return None
    if adx_value < 15:
        return 0, 0.0, f"ADX {adx_value:.1f} shows no trend"
    if plus == minus:
        return 0, 0.0, f"ADX {adx_value:.1f} with equal +DI and -DI"
    direction = 1 if plus > minus else -1
    strength = _clamp((adx_value - 15) / 35)
    return (
        direction,
        strength,
        f"ADX {adx_value:.1f} with {('+DI' if direction > 0 else '-DI')} "
        f"dominant ({abs(plus - minus):.1f})",
    )


def _macd(row: Any, config: ScoringConfig) -> tuple[int, float, str] | None:
    histogram = _value(row, "macd_hist")
    atr_value = _value(row, "atr14")
    if histogram is None or atr_value is None or atr_value <= 0:
        return None
    if histogram == 0:
        return 0, 0.0, "MACD histogram is flat"
    direction = 1 if histogram > 0 else -1
    strength = _clamp(abs(histogram) / (0.5 * atr_value))
    return (
        direction,
        strength,
        f"MACD histogram {histogram:+.5f} "
        f"({abs(histogram) / atr_value:.2f} ATR)",
    )


def _stoch_rsi(row: Any, config: ScoringConfig) -> tuple[int, float, str] | None:
    k = _value(row, "stoch_rsi_k")
    d = _value(row, "stoch_rsi_d")
    if k is None or d is None:
        return None
    if k <= 20:
        direction = 1
    elif k >= 80:
        direction = -1
    elif k > d:
        direction = 1
    elif k < d:
        direction = -1
    else:
        return 0, 0.0, f"Stochastic RSI is flat at {k:.1f}"
    strength = _clamp(abs(k - d) / 25)
    return (
        direction,
        strength,
        f"Stochastic RSI K {k:.1f} vs D {d:.1f}",
    )


def _bollinger(row: Any, config: ScoringConfig) -> tuple[int, float, str] | None:
    close = _value(row, "close")
    middle = _value(row, "bb_middle")
    upper = _value(row, "bb_upper")
    lower = _value(row, "bb_lower")
    if close is None or middle is None or upper is None or lower is None:
        return None
    half_width = upper - middle
    if half_width <= 0 or upper <= lower:
        return None
    z_score = (close - middle) / half_width
    if z_score > 0.8:
        return (
            -1,
            _clamp((z_score - 0.8) / 1.2),
            f"Close is {z_score:.2f} sigma high, stretched above the mean",
        )
    if z_score < -0.8:
        return (
            1,
            _clamp((-z_score - 0.8) / 1.2),
            f"Close is {abs(z_score):.2f} sigma low, stretched below the mean",
        )
    return 0, 0.0, f"Close is {z_score:.2f} sigma, inside the bands"


def _support_resistance(
    row: Any, config: ScoringConfig
) -> tuple[int, float, str] | None:
    close = _value(row, "close")
    atr_value = _value(row, "atr14")
    support = _value(row, "support")
    resistance = _value(row, "resistance")
    if close is None or atr_value is None or atr_value <= 0:
        return None
    if support is None and resistance is None:
        return None
    threshold = config.sr_proximity_atr * atr_value
    if threshold <= 0:
        return None
    above_support = None if support is None else close - support
    below_resistance = None if resistance is None else resistance - close

    if above_support is not None and 0 <= above_support <= threshold:
        return (
            1,
            _clamp(1.0 - above_support / threshold),
            f"{above_support / atr_value:.2f} ATR above confirmed support",
        )
    if below_resistance is not None and 0 <= below_resistance <= threshold:
        return (
            -1,
            _clamp(1.0 - below_resistance / threshold),
            f"{below_resistance / atr_value:.2f} ATR below confirmed resistance",
        )
    return 0, 0.0, "Price is between the confirmed levels"


_FACTORS: Mapping[str, Callable[[Any, ScoringConfig], tuple[int, float, str] | None]] = {
    "trend": _trend,
    "ema_stack": _ema_stack,
    "momentum": _momentum,
    "trend_strength": _trend_strength,
    "macd": _macd,
    "stoch_rsi": _stoch_rsi,
    "bollinger": _bollinger,
    "support_resistance": _support_resistance,
}


def _higher_timeframe(
    frame: pd.DataFrame,
) -> tuple[int, float, str] | None:
    if len(frame) == 0:
        return None
    outcome = _trend(frame.iloc[-1], ScoringConfig())
    if outcome is None:
        return None
    direction, strength, detail = outcome
    return direction, strength, f"higher timeframe: {detail}"


def _regime(
    prepared: pd.DataFrame, index: int, config: ScoringConfig
) -> tuple[float, float | None, list[str]]:
    """Volatility and participation: dampeners, not directions."""

    dampener = 1.0
    notes: list[str] = []
    percentile: float | None = None

    atr_series = prepared.get("atr14")
    if atr_series is not None:
        window = atr_series.iloc[max(0, index - config.atr_regime_window + 1) : index + 1]
        window = window.dropna()
        current = _value(prepared.iloc[index], "atr14")
        if current is not None and len(window) >= 30:
            percentile = round(float((window <= current).mean()), 4)
            if percentile >= config.high_volatility_pct:
                dampener *= 0.75
                notes.append("VOLATILITY_SPIKE")
            elif percentile <= 1.0 - config.high_volatility_pct:
                dampener *= 0.90
                notes.append("VOLATILITY_COMPRESSION")

    row = prepared.iloc[index]
    volume = _value(row, "volume")
    average = _value(row, "avg_volume20")
    if volume is not None and average is not None and average > 0:
        if volume / average < config.thin_volume_ratio:
            dampener *= 0.85
            notes.append("THIN_VOLUME")

    return round(dampener, 4), percentile, notes


def score_setup(
    prepared: pd.DataFrame,
    index: int = -1,
    *,
    config: ScoringConfig | None = None,
    higher_timeframe: pd.DataFrame | None = None,
) -> SetupScore:
    """Score the bar at ``index`` from the prepared indicator columns."""

    if prepared is None or len(prepared) == 0:
        raise ValueError("score_setup needs a prepared frame with at least one bar")
    if index < 0:
        index = len(prepared) + index
    if not 0 <= index < len(prepared):
        raise IndexError(f"index {index} is outside {len(prepared)} bars")

    cfg = config or ScoringConfig()
    row = prepared.iloc[index]

    evidence: list[FactorEvidence] = []
    for name in FACTOR_ORDER:
        if name == "higher_timeframe":
            if higher_timeframe is None:
                continue
            outcome = _higher_timeframe(higher_timeframe)
        else:
            outcome = _FACTORS[name](row, cfg)
        if outcome is None:
            continue
        direction, strength, detail = outcome
        evidence.append(
            FactorEvidence(
                name=name,
                direction=int(direction),
                weight=float(cfg.weights.get(name, 0.0)),
                strength=_clamp(strength),
                detail=detail,
            )
        )

    dampener, percentile, blockers = _regime(prepared, index, cfg)

    total_weight = sum(item.weight for item in evidence)
    net = (
        sum(item.contribution for item in evidence) / total_weight
        if total_weight > 0
        else 0.0
    )
    net = max(-1.0, min(1.0, net))

    sign = 1 if net > 0 else -1 if net < 0 else 0
    supporting = sum(
        item.weight for item in evidence if sign and item.direction == sign
    )
    opposing = sum(
        item.weight for item in evidence if sign and item.direction == -sign
    )
    directional = supporting + opposing
    agreement = round(supporting / directional, 4) if directional else 0.0
    opposing_share = round(opposing / directional, 4) if directional else 1.0

    if len(evidence) < cfg.min_factors:
        blockers.append("INSUFFICIENT_DATA")

    adx_value = _value(row, "adx14")
    if adx_value is not None and adx_value < cfg.adx_floor:
        blockers.append("ADX_BELOW_FLOOR")
    if abs(net) < cfg.hold_threshold:
        blockers.append("WEAK_NET_SCORE")
    if directional and agreement < cfg.min_agreement:
        blockers.append("LOW_AGREEMENT")
    if directional and opposing_share > cfg.max_opposing_share:
        blockers.append("CONTRADICTORY_EVIDENCE")

    htf_direction = None
    for item in evidence:
        if item.name == "higher_timeframe":
            htf_direction = item.direction
    if htf_direction is not None and sign and htf_direction == -sign:
        blockers.append("HTF_CONFLICT")
    if cfg.htf_required and htf_direction is None:
        blockers.append("NO_HTF_CONFIRMATION")

    direction = "HOLD"
    if not blockers:
        direction = "BUY" if net > 0 else "SELL" if net < 0 else "HOLD"

    stamp = row.get("timestamp")
    bar_time: datetime | None = None
    if stamp is not None and not pd.isna(stamp):
        bar_time = pd.Timestamp(stamp).to_pydatetime()

    return SetupScore(
        symbol=str(row.get("symbol", "") or ""),
        timeframe=str(row.get("timeframe", "") or ""),
        bar_time=bar_time,
        direction=direction,
        confidence=round(_clamp(abs(net) * dampener), 4),
        score=round(net, 4),
        agreement=agreement,
        opposing_share=opposing_share,
        dampener=dampener,
        volatility_percentile=percentile,
        evidence=tuple(evidence),
        blockers=tuple(dict.fromkeys(blockers)),
    )


class SignalScorer:
    """Scores a prepared frame and attaches confidence to a strategy signal."""

    name = "unified_scorer"

    def __init__(self, config: ScoringConfig | None = None) -> None:
        self.config = config or ScoringConfig()

    def score(
        self,
        prepared: pd.DataFrame,
        index: int = -1,
        *,
        higher_timeframe: pd.DataFrame | None = None,
    ) -> SetupScore:
        return score_setup(
            prepared,
            index,
            config=self.config,
            higher_timeframe=higher_timeframe,
        )

    def attach(
        self,
        signal: TradeSignal,
        prepared: pd.DataFrame,
        index: int = -1,
        *,
        higher_timeframe: pd.DataFrame | None = None,
    ) -> SignalScore:
        """Confidence measured in the signal's own direction.

        This reads the same evidence and never changes the signal: the
        strategy stays the authority on entry, stop and target.
        """

        direction = (signal.direction or "").strip().upper()
        if direction not in ("BUY", "SELL"):
            raise ValueError(f"cannot score a {signal.direction!r} signal")
        setup = self.score(prepared, index, higher_timeframe=higher_timeframe)
        sign = 1 if direction == "BUY" else -1

        total = sum(item.weight for item in setup.evidence)
        support = sum(
            item.weight * item.strength
            for item in setup.evidence
            if item.direction == sign
        )
        oppose = sum(
            item.weight * item.strength
            for item in setup.evidence
            if item.direction == -sign
        )
        raw = (support - oppose) / total if total > 0 else 0.0
        confidence = round(_clamp(raw) * setup.dampener, 4) if raw > 0 else 0.0

        return SignalScore(
            signal=signal,
            setup=setup,
            agrees=setup.direction == direction,
            confidence=confidence,
        )
