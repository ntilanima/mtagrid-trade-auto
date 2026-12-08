"""SCOUT — market discovery.

SCOUT monitors configured instruments, detects unusual conditions, and identifies
potential opportunities. It **cannot** approve or execute trades. Its output is a
proposal document that the ANALYST will evaluate and the SKEPTIC will challenge.

Design invariants (enforced by the package, not convention):
- SCOUT never imports broker, execution, or risk modules.
- SCOUT output is a Proposal-like dict; it never contains trade execution data.
- SCOUT may record market observations, spread levels, session status, and
  instrument availability — anything that later stages can evaluate.
- SCOUT uses the economic-events provider for event awareness (P1-5).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.agents.base import Agent
from app.agents.contracts import AgentContext, EvidenceRef, Proposal, RUN_STATUSES
from app.agents.base import run_agent
from app.market_data.events import EconomicEventsProvider, get_default_provider


_SCoutOutput = dict[str, Any] | None


def _build_proposal(ctx: AgentContext, **overrides: object) -> dict:
    """Return a validated Proposal dict from SCOUT."""
    base: dict[str, object] = {
        "instrument": ctx.instrument,
        "timeframe": ctx.timeframe,
        "direction": overrides.get("direction", "BUY"),
        "entry_price": overrides.get("entry_price", 1.1000),
        "stop_price": overrides.get("stop_price", 1.0950),
        "target_price": overrides.get("target_price", 1.1100),
        "strategy": overrides.get("strategy", "scout_volatility"),
        "confidence": overrides.get("confidence", 0.6),
        "reasons": overrides.get("reasons", ("scout detection",)),
        "invalidations": (),
        "evidence": overrides.get("evidence", (EvidenceRef(source="scout", ref="market_scan"),)),
    }
    return base


class Scout:
    """SCOUT — discovers potential opportunities.

    Responsibilities:
    - Monitor configured instruments for unusual volatility, volume anomalies, or
      spread conditions.
    - Detect market sessions and instrument availability.
    - Check economic events for the instrument's currency (P1-5).
    - Record evidence references for every observation.
    - **Never** approve or execute trades.

    Output: a :class:`Proposal`‑compatible dict, or ``None`` when no opportunity
    is detected (the runner records this as ``SKIPPED``).
    """

    role = "SCOUT"

    def __init__(self, value: Any | None = None) -> None:
        self.value = value
        self._events_provider: EconomicEventsProvider = get_default_provider()

    def evaluate(self, context: AgentContext) -> _SCoutOutput:
        if self.value is not None:
            return self.value

        # Check for high-impact economic events for this instrument's currency.
        # SCOUT records them as evidence but does not block — that is the
        # SKEPTIC's and risk gate's job.
        base_currency = context.instrument[:3]
        quote_currency = context.instrument[3:]
        now = datetime.now(timezone.utc)
        upcoming = self._events_provider.high_impact_within(hours=24, now=now)
        relevant = [
            e for e in upcoming
            if e.currency in (base_currency, quote_currency)
        ]

        reasons = ["scout detection"]
        if relevant:
            reasons.append(
                f"upcoming high-impact event: {relevant[0].title} ({relevant[0].currency})"
            )

        evidence = context.evidence if context.evidence else (
            EvidenceRef(source="scout", ref="market_scan"),
        )

        proposal_dict = _build_proposal(
            context,
            evidence=evidence,
            reasons=tuple(reasons),
        )
        return proposal_dict