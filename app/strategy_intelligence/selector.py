"""Strategy evaluation and selection for one instrument/timeframe.

The selector turns a set of candidate strategy instances into a single, explained
decision: which signal (if any) proceeds to the multi-agent and risk workflow, and
why each other strategy was rejected. It never invents a signal — a strategy that
returns ``None`` is a rejection with a reason, not a candidate.

Safety properties: conflicting directions are a safe rejection unless the operator
permits opposing signals; same-direction duplicates collapse to the best; a
strategy below the confidence floor is rejected, never traded; every decision lists
the strategy keys, regimes and confidence that produced it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from app.strategies.base import Strategy, TradeSignal
from app.strategies.registry import StrategySpec
from app.strategy_intelligence.regime import RegimeResult

__all__ = [
    "MODES",
    "SelectionDecision",
    "StrategyCandidate",
    "StrategySelector",
    "confidence_for",
    "resolve_eligible_keys",
]

MODES = ("automatic", "manual", "hybrid")

W_REWARD_RISK = 0.30
W_REGIME = 0.30
W_TREND_STRENGTH = 0.20
W_EVIDENCE = 0.15
W_DATA = 0.05


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def confidence_for(signal: TradeSignal, regime: RegimeResult, spec: StrategySpec | None) -> float:
    """Evidence-based confidence in ``[0, 1]`` for one strategy's signal.

    Built only from measurable facts: reward:risk, regime suitability, trend
    strength (ADX) and how many documented reasons the strategy cited. This is a
    comparable quality score, not a probability of profit.
    """

    rr = float(getattr(signal, "reward_risk", 0.0) or 0.0)
    rr_factor = _clamp((rr - 1.0) / 2.0)
    suitable = tuple(getattr(spec, "suitable_regimes", ()) or ())
    regime_factor = regime.confidence if regime.suits(suitable) else 0.0
    adx = regime.metrics.get("adx") if isinstance(regime.metrics, dict) else None
    strength = _clamp(float(adx) / 50.0) if isinstance(adx, (int, float)) else 0.0
    reasons = tuple(getattr(signal, "reasons", ()) or ())
    evidence = _clamp(len(reasons) / 4.0)
    data_ok = 1.0 if float(getattr(signal, "atr", 0.0) or 0.0) > 0 else 0.0
    return _clamp(
        W_REWARD_RISK * rr_factor
        + W_REGIME * regime_factor
        + W_TREND_STRENGTH * strength
        + W_EVIDENCE * evidence
        + W_DATA * data_ok
    )


@dataclass
class StrategyCandidate:
    """One strategy that produced a signal, with its quality score."""

    key: str
    strategy_name: str
    signal: TradeSignal
    confidence: float
    regime_match: bool
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "strategy": self.strategy_name,
            "direction": self.signal.direction,
            "confidence": round(self.confidence, 3),
            "regime_match": self.regime_match,
            "reward_risk": round(self.signal.reward_risk, 3),
            "reasons": list(self.reasons),
        }


@dataclass
class SelectionDecision:
    """The selector's answer for one instrument/timeframe."""

    instrument: str
    timeframe: str
    regime: RegimeResult
    chosen: StrategyCandidate | None = None
    candidates: list[StrategyCandidate] = field(default_factory=list)
    rejected: dict[str, str] = field(default_factory=dict)
    conflicts: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def traded(self) -> bool:
        return self.chosen is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "instrument": self.instrument,
            "timeframe": self.timeframe,
            "regime": self.regime.to_dict(),
            "traded": self.traded,
            "chosen": None if self.chosen is None else self.chosen.to_dict(),
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "rejected": dict(self.rejected),
            "conflicts": list(self.conflicts),
            "reasons": list(self.reasons),
        }


def resolve_eligible_keys(
    *,
    mode: str,
    approved: tuple[str, ...] | list[str],
    disabled: tuple[str, ...] | list[str],
    registered: list[str],
    fallback_key: str,
) -> list[str]:
    """Which registered strategies may operate, per mode.

    * ``automatic`` — every registered strategy not disabled;
    * ``hybrid``    — the approved pool minus disabled; an empty pool means the
      whole enabled library, so hybrid selects autonomously out of the box;
    * ``manual``    — the approved pool exactly; an empty pool falls back to the
      account's configured ``strategy_key`` (the operator has not chosen yet).

    The manual fallback preserves the behaviour an account had before intelligence
    was configured, without pretending the pool was set.
    """

    registered_lower = {key.lower(): key for key in registered}
    disabled_set = {str(key).strip().lower() for key in disabled}

    def clean(keys: tuple[str, ...] | list[str]) -> list[str]:
        out: list[str] = []
        for key in keys:
            resolved = registered_lower.get(str(key).strip().lower())
            if resolved and resolved.lower() not in disabled_set and resolved not in out:
                out.append(resolved)
        return out

    enabled_all = [key for key in registered if key.lower() not in disabled_set]
    mode = (mode or "hybrid").strip().lower()
    if mode == "automatic":
        eligible = enabled_all
    elif mode == "manual":
        eligible = clean(approved)
        if not eligible:
            resolved = registered_lower.get(str(fallback_key).strip().lower())
            if resolved and resolved.lower() not in disabled_set:
                eligible = [resolved]
    else:  # hybrid: an empty pool means the whole enabled library
        eligible = clean(approved) or enabled_all
    return eligible



class StrategySelector:
    """Evaluate candidate strategies and choose at most one signal to proceed."""

    def __init__(
        self,
        *,
        min_confidence: float = 0.35,
        require_regime_match: bool = True,
        allow_opposing: bool = False,
    ) -> None:
        self.min_confidence = _clamp(float(min_confidence))
        self.require_regime_match = bool(require_regime_match)
        self.allow_opposing = bool(allow_opposing)

    def evaluate(
        self,
        *,
        frame: pd.DataFrame,
        instrument: str,
        timeframe: str,
        regime: RegimeResult,
        instances: Mapping[str, Strategy],
        specs: Mapping[str, StrategySpec],
    ) -> SelectionDecision:
        """Evaluate every instance and return one explained decision."""

        symbol = (instrument or "").strip().upper()
        tf = (timeframe or "").strip().upper()
        decision = SelectionDecision(instrument=symbol, timeframe=tf, regime=regime)
        candidates: list[StrategyCandidate] = []

        for key, instance in instances.items():
            spec = specs.get(key)
            if spec is not None:
                supported_symbols = {item.upper() for item in spec.supported_instruments}
                if supported_symbols and symbol not in supported_symbols:
                    decision.rejected[key] = "UNSUPPORTED_INSTRUMENT"
                    continue
                supported_tf = {item.upper() for item in spec.supported_timeframes}
                if supported_tf and tf not in supported_tf:
                    decision.rejected[key] = "UNSUPPORTED_TIMEFRAME"
                    continue
                if (spec.status or "enabled").strip().lower() == "disabled":
                    decision.rejected[key] = "STRATEGY_DISABLED"
                    continue
                suitable = tuple(spec.suitable_regimes or ())
            else:
                suitable = ()
            regime_match = regime.suits(suitable)
            if self.require_regime_match and not regime_match:
                decision.rejected[key] = "REGIME_MISMATCH"
                continue
            try:
                prepared = instance.prepare(frame)
                signal = instance.evaluate(prepared, len(prepared) - 1)
            except Exception:  # noqa: BLE001 - a broken strategy is a rejection
                decision.rejected[key] = "EVALUATION_ERROR"
                continue
            if signal is None:
                decision.rejected[key] = "NO_SIGNAL"
                continue
            candidates.append(
                StrategyCandidate(
                    key=key,
                    strategy_name=str(getattr(signal, "strategy", "") or key),
                    signal=signal,
                    confidence=confidence_for(signal, regime, spec),
                    regime_match=regime_match,
                    reasons=list(getattr(signal, "reasons", ()) or ()),
                )
            )

        decision.candidates = list(candidates)
        if not candidates:
            decision.reasons.append("NO_CANDIDATE")
            return decision

        qualified = [c for c in candidates if c.confidence >= self.min_confidence]
        for candidate in candidates:
            if candidate.confidence < self.min_confidence:
                decision.rejected[candidate.key] = (
                    f"LOW_CONFIDENCE ({candidate.confidence:.2f}<{self.min_confidence:.2f})"
                )
        if not qualified:
            decision.reasons.append("LOW_CONFIDENCE")
            return decision

        directions = {c.signal.direction for c in qualified}
        if len(directions) > 1:
            decision.conflicts = sorted(directions)
            if not self.allow_opposing:
                for candidate in qualified:
                    decision.rejected[candidate.key] = "CONFLICTING_SIGNALS"
                decision.reasons.append("CONFLICTING_SIGNALS")
                return decision
            decision.reasons.append("OPPOSING_SIGNALS_ALLOWED")

        best = max(qualified, key=lambda c: (c.confidence, c.signal.reward_risk, c.key))
        for candidate in qualified:
            if candidate is not best and candidate.signal.direction == best.signal.direction:
                decision.rejected[candidate.key] = "DUPLICATE_SUPPRESSED"
        decision.chosen = best
        decision.reasons.append(
            f"SELECTED {best.key} (confidence {best.confidence:.2f}, "
            f"{regime.primary}, direction {best.signal.direction})"
        )
        return decision

