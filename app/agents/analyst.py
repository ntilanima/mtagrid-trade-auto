"""ANALYST — strategy evaluation.

ANALYST evaluates opportunities using market data, strategy rules and evidence. It
**cannot** approve its own recommendation or execute trades.

The strategy layer has already produced a plan by the time a cycle runs; ANALYST's job
is to turn that plan into a validated :class:`~app.agents.contracts.Proposal` that the
SKEPTIC can challenge. It deliberately does **not** invent prices: with no proposal in
the context it returns ``None`` (recorded as ``SKIPPED``), because a fabricated entry is
worse than no opinion.

Design invariants (enforced by the package, not convention):
- ANALYST never imports broker, execution, or risk modules.
- ANALYST output must pass the :class:`Proposal` contract (stop on the correct side of
  the entry, target pays for risk, at least one evidence reference).
- AI is optional and must be labelled; a deterministic agent reports
  ``deterministic=True`` and ``model=None``.
"""

from __future__ import annotations

from typing import Any

from app.agents.contracts import AgentContext, Proposal


class Analyst:
    """ANALYST — validates the strategy's plan and forwards it as a proposal."""

    role = "ANALYST"

    def __init__(self, value: Any | None = None) -> None:
        self.value = value

    def evaluate(self, context: AgentContext) -> Proposal | dict | None:
        if self.value is not None:
            return self.value

        proposal = getattr(context, "proposal", None)
        if proposal is None:
            return None

        #: Validation, not construction. A plan whose stop is on the wrong side of its
        #: entry is a bug in the producer, and it is refused here rather than passed on
        #: as an opinion.
        if isinstance(proposal, Proposal):
            return proposal
        return Proposal.model_validate(proposal)
