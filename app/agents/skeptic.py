"""SKEPTIC — independent challenge.

SKEPTIC independently challenges proposed trades. It must identify:
- Contradictory evidence
- Weak market structure
- Poor reward/risk
- Unfavourable market conditions
- Data uncertainty
- Strategy conflicts
- Excessive exposure
- Reasons to reject a proposal

It must be able to issue a veto. A veto must block the trade. No agent may override a
SKEPTIC veto.

Design invariants (enforced by the package, not convention):
- SKEPTIC never imports broker, execution, or risk modules.
- SKEPTIC output must pass the :class:`~app.agents.contracts.Challenge` contract.
- A veto requires evidence; a warning may stand without evidence.
- The check is evidence-driven: it reads the proposal and measured observations only.
"""

from __future__ import annotations

from typing import Any

from app.agents.contracts import AgentContext, Challenge, EvidenceRef, Proposal


class Skeptic:
    """SKEPTIC — challenges a proposal, and vetoes when the evidence warrants it."""

    role = "SKEPTIC"

    #: A plan must offer at least this much reward for the risk it takes.
    MIN_REWARD_RISK = 1.5
    #: A quote older than this makes the proposal unverifiable.
    MAX_QUOTE_AGE_MINUTES = 5.0
    #: A confidence above this is challenged as overconfident, not refused.
    MAX_CONFIDENCE = 0.95

    def __init__(self, value: Any | None = None) -> None:
        self.value = value

    def evaluate(self, context: AgentContext) -> Challenge | dict | None:
        if self.value is not None:
            return self.value

        raw = getattr(context, "proposal", None)
        if raw is None:
            # Nothing to challenge. The caller must treat SKIPPED as a refusal, not as
            # a pass: an unreviewed proposal is not an approved one.
            return None

        proposal = raw if isinstance(raw, Proposal) else Proposal.model_validate(raw)
        observations = getattr(context, "observations", None) or {}

        codes: list[str] = []
        reasons: list[str] = []
        veto = False
        severity = "info"

        evidence = tuple(proposal.evidence) or tuple(
            getattr(context, "evidence", ()) or ()
        )

        if proposal.reward_risk < self.MIN_REWARD_RISK:
            codes.append("POOR_REWARD_RISK")
            reasons.append(
                f"reward/risk {proposal.reward_risk:.2f} is below the "
                f"{self.MIN_REWARD_RISK:g} minimum"
            )
            veto = True
            severity = "critical"

        spread = self._number(observations, "spread_pips")
        max_spread = self._number(observations, "max_spread_pips")
        if spread is not None and max_spread is not None and spread > max_spread:
            codes.append("SPREAD_TOO_WIDE")
            reasons.append(f"spread {spread:g} pips exceeds {max_spread:g}")
            veto = True
            severity = "critical"

        quote_age = self._number(observations, "quote_age_minutes")
        if quote_age is not None and quote_age > self.MAX_QUOTE_AGE_MINUTES:
            codes.append("STALE_DATA")
            reasons.append(f"the quote is {quote_age:g} minutes old")
            veto = True
            severity = "critical"

        if observations.get("session_open") is False:
            codes.append("SESSION_CLOSED")
            reasons.append("the configured trading session is closed")
            veto = True
            severity = "critical"

        events = observations.get("events") or ()
        base = (context.instrument or "")[:3]
        quote = (context.instrument or "")[3:]
        for event in events:
            currency = str(getattr(event, "currency", "") or (event or {}).get("currency", ""))
            impact = str(getattr(event, "impact", "") or (event or {}).get("impact", ""))
            title = str(getattr(event, "title", "") or (event or {}).get("title", ""))
            if impact == "high" and currency in (base, quote):
                codes.append("HIGH_IMPACT_EVENT")
                reasons.append(f"high-impact event: {title} ({currency})")
                veto = True
                severity = "critical"
                break

        if observations.get("events_available") is False:
            codes.append("EVENT_DATA_UNAVAILABLE")
            reasons.append(
                "the economic calendar could not be read; event risk is unknown, not "
                "clear (warning, not a veto)"
            )
            if not veto:
                severity = "warning"

        if proposal.confidence > self.MAX_CONFIDENCE and not veto:
            codes.append("OVERCONFIDENT")
            reasons.append(
                f"confidence {proposal.confidence:.2f} is above "
                f"{self.MAX_CONFIDENCE:g}; treated as a warning, not a veto"
            )
            severity = "warning"

        if not codes:
            codes.append("NO_OBJECTION")
            reasons.append("the plan is coherent and no contradiction was measured")

        if veto and not evidence:
            # A veto that cites nothing cannot be reviewed. The contract refuses it, so
            # supply the proposal's own identity as the evidence pointer.
            evidence = (
                EvidenceRef(
                    source="skeptic",
                    ref=f"{context.instrument}:{context.timeframe}",
                ),
            )

        return Challenge(
            codes=tuple(codes),
            reasons=tuple(reasons),
            veto=veto,
            severity=severity,
            evidence=evidence,
        )

    @staticmethod
    def _number(observations: dict[str, Any], key: str) -> float | None:
        value = observations.get(key)
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
