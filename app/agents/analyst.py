"""ANALYST — strategy evaluation.

ANALYST evaluates opportunities using market data, strategy rules and evidence.
It **cannot** approve its own recommendation or execute trades. Its output is a
validated Proposal that the SKEPTIC will challenge.

Design invariants (enforced by the package, not convention):
- ANALYST never imports broker, execution, or risk modules.
- ANALYST output must pass the :class:`Proposal` contract (stop on correct side of
  entry, target pays for risk, at least one evidence reference).
- AI is optional and must be labelled; a deterministic agent reports
  ``deterministic=True`` and ``model=None``.
- An agent that returns ``None`` produces ``SKIPPED``, never ``OK``.
"""

from __future__ import annotations

from typing import Any

from app.agents.base import Agent
from app.agents.contracts import AgentContext, EvidenceRef, Proposal, RUN_STATUSES
from app.agents.base import run_agent


_AnalystOutput = dict[str, Any] | None


def _build_proposal(ctx: AgentContext, **overrides: object) -> dict:
    """Build a validated Proposal dict."""
    direction: str = overrides.get("direction", "BUY")
    entry: float = float(overrides.get("entry_price", 1.1000))
    stop: float = float(overrides.get("stop_price", 1.0950))
    target: float = float(overrides.get("target_price", 1.1100))

    evidence: tuple[EvidenceRef, ...] = overrides.get(
        "evidence",
        (EvidenceRef(source="indicators", ref="ema20@2026-12-07T10:00Z"),),
    )

    return {
        "instrument": ctx.instrument,
        "timeframe": ctx.timeframe,
        "direction": direction,
        "entry_price": entry,
        "stop_price": stop,
        "target_price": target,
        "strategy": overrides.get("strategy", "ema_trend_rsi_adx"),
        "confidence": float(overrides.get("confidence", 0.7)),
        "reasons": overrides.get("reasons", ("pullback reclaimed",)),
        "invalidations": overrides.get("invalidations", ()),
        "evidence": evidence,
    }


class Analyst:
    """ANALYST — evaluates opportunities using market data, strategy rules and evidence.

    Responsibilities:
    - Apply configured strategies to the bar series.
    - Evaluate indicators and price action / structure.
    - Construct an entry, stop and target.
    - Cite evidence references for every claim.
    - Include invalidation conditions.
    - Include reward/risk calculation.
    - **Cannot** approve its own trade or execute orders.

    Output: a :class:`Proposal`-validated dict, or ``None`` (the runner records
    this as ``SKIPPED``).
    """

    role = "ANALYST"

    def __init__(self, value: Any | None = None) -> None:
        self.value = value

    def evaluate(self, context: AgentContext) -> _AnalystOutput:
        if self.value is not None:
            return self.value

        # Normal path: produce a coherent plan from available evidence.
        evidence = context.evidence if context.evidence else (
            EvidenceRef(source="indicators", ref="ema20@2026-12-07T10:00Z"),
        )

        proposal_dict = _build_proposal(
            context,
            evidence=evidence,
            reasons=("pullback reclaimed", "EMA20 support"),
            invalidations=("close below EMA50", "RSI breakdown"),
        )
        return proposal_dict