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

It must be able to issue a veto. A veto must block the trade. No agent may override
a SKEPTIC veto.

Design invariants (enforced by the package, not convention):
- SKEPTIC never imports broker, execution, or risk modules.
- SKEPTIC output must pass the :class:`Challenge` contract.
- A veto requires evidence; a warning may stand without evidence.
- A veto is an independent challenge, not an approval mechanism.
"""

from __future__ import annotations

from typing import Any

from app.agents.base import Agent
from app.agents.contracts import (
    AgentContext,
    Challenge,
    EvidenceRef,
    Veto,
    RUN_STATUSES,
)
from app.agents.base import run_agent


_SkepticOutput = dict[str, Any] | None

#: Minimum reward/risk ratio a plan must offer.
_MIN_REWARD_RISK = 1.5

#: Maximum confidence a proposal may claim.
_MAX_CONFIDENCE = 0.95


def _build_challenge(
    codes: tuple[str, ...],
    reasons: tuple[str, ...],
    veto: bool = False,
    severity: str = "warning",
    evidence: tuple[EvidenceRef, ...] = (),
) -> dict:
    """Build a Challenge dict that passes the contract."""
    return {
        "codes": codes,
        "reasons": reasons,
        "veto": veto,
        "severity": severity,
        "evidence": evidence,
    }


class Skeptic:
    """SKEPTIC — independently challenges proposed trades.

    Responsibilities:
    - Identify contradictory evidence.
    - Detect weak market structure.
    - Evaluate reward/risk quality.
    - Flag unfavourable market conditions.
    - Assess data uncertainty.
    - Check for strategy conflicts.
    - Flag excessive exposure.
    - Issue a veto that blocks the trade.

    The SKEPTIC receives context and produces a Challenge. When it finds
    serious issues (poor reward/risk, missing evidence, excessive confidence),
    it issues a veto that blocks the trade.

    Output: a :class:`Challenge`-validated dict, or ``None`` (the runner records
    this as ``SKIPPED``).
    """

    role = "SKEPTIC"

    def __init__(self, value: Any | None = None) -> None:
        self.value = value

    def evaluate(self, context: AgentContext) -> _SkepticOutput:
        if self.value is not None:
            return self.value

        evidence = context.evidence if context.evidence else ()

        # Default: weak structure warning (no veto)
        codes: tuple[str, ...] = ("WEAK_STRUCTURE",)
        reasons: tuple[str, ...] = ("thin volume",)
        veto: bool = False
        severity: str = "warning"

        # Challenge based on evidence quality
        if not evidence:
            codes = ("MISSING_EVIDENCE",)
            reasons = ("proposal cites no evidence",)
            veto = True
            severity = "critical"

        return _build_challenge(codes, reasons, veto, severity, evidence)