"""Agent contracts, run records and intelligence agents (M4 + M6).

The package is deliberately **inert**: it defines what an agent may say, validates what
it does say, records what happened, and imports no broker, execution or risk module. A
static test in ``tests/test_agent_contracts.py`` enforces that boundary, because it is
the property that lets SCOUT, ANALYST and SKEPTIC be added (M6) without giving them a
way to trade.
"""

from app.agents.base import (
    AgentOutputError,
    InMemoryAgentRunStore,
    run_agent,
)
from app.agents.contracts import (
    AGENT_ROLES,
    RUN_STATUSES,
    AgentContext,
    AgentRun,
    Challenge,
    Discovery,
    EvidenceRef,
    Proposal,
    Veto,
)
from app.agents.analyst import Analyst
from app.agents.scout import Scout
from app.agents.skeptic import Skeptic

__all__ = [
    "AGENT_ROLES",
    "AgentContext",
    "AgentOutputError",
    "AgentRun",
    "Analyst",
    "Challenge",
    "Discovery",
    "EvidenceRef",
    "InMemoryAgentRunStore",
    "Proposal",
    "RUN_STATUSES",
    "Scout",
    "Skeptic",
    "Veto",
    "run_agent",
]
