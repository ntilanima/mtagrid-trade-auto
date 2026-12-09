"""Agent I/O contracts (M4).

Why this module exists
----------------------
M6 introduces SCOUT, ANALYST and SKEPTIC. The dangerous part of an agent is not its
opinion — it is the shape of its output. Free-form text cannot be validated, cannot be
compared with a later record, and cannot be refused by rule. So the contract comes
first, and it is strict:

* **unknown fields are refused.** A model that silently ignores what it does not
  understand will one day ignore ``"approved": true`` and look like it agreed.
* **semantics are validated, not just types.** A proposal whose stop is on the wrong
  side of its entry is rejected at construction, because it cannot be a valid plan.
* **evidence is required.** A proposal with no references is an assertion, and this
  platform does not act on assertions.
* **AI is optional and labelled.** ``model``/``prompt_hash`` are metadata on a run,
  never a requirement, and their absence is reported as deterministic — not "unknown".

Nothing here can approve or execute: an :class:`AgentRun` is a record, and a
:class:`Proposal` is a *request* for the risk gate to consider.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "AGENT_ROLES",
    "AgentContext",
    "AgentRun",
    "Challenge",
    "Discovery",
    "EvidenceRef",
    "Proposal",
    "RUN_STATUSES",
    "Veto",
]

#: The three intelligence roles this platform is allowed to have. Each is advisory by
#: construction: none of them is a broker, a risk gate or an executor.
AGENT_ROLES: tuple[str, ...] = ("SCOUT", "ANALYST", "SKEPTIC")

#: A run produced something usable, refused, was skipped, failed, or ran out of time.
#: ``SKIPPED`` is deliberately distinct from ``OK``: "no opinion" is not approval.
RUN_STATUSES: tuple[str, ...] = ("OK", "BLOCKED", "SKIPPED", "ERROR", "TIMEOUT")

Direction = Literal["BUY", "SELL"]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EvidenceRef(BaseModel):
    """A pointer to the fact an agent relied on. Never a free-text claim."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str = Field(min_length=1, max_length=64)
    ref: str = Field(min_length=1, max_length=128)
    as_of: datetime | None = None

    @field_validator("source", "ref")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("an evidence reference cannot be blank")
        return text


class AgentContext(BaseModel):
    """What an agent is entitled to know. Passed in; never inferred from globals."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cycle_id: str = Field(min_length=1, max_length=64)
    account_id: str = Field(min_length=1, max_length=64)
    broker: str = Field(min_length=1, max_length=16)
    environment: Literal["demo", "live", "paper"]
    instrument: str = Field(min_length=3, max_length=16)
    timeframe: str = Field(min_length=1, max_length=8)
    generated_at: datetime = Field(default_factory=_utcnow)
    evidence: tuple[EvidenceRef, ...] = ()
    #: Measured market facts the agents may reason about (spread, volatility, session,
    #: quote age, economic events). Passed in by the caller; an agent must not invent
    #: a reading it was not given.
    observations: dict[str, Any] = Field(default_factory=dict)
    #: The strategy's plan, already produced. ANALYST validates and forwards it; it
    #: does not fabricate entry, stop or target prices of its own.
    proposal: dict[str, Any] | None = None

    @field_validator("instrument")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.strip().upper()


class Discovery(BaseModel):
    """SCOUT's output: what it observed, never a trade it wants to place.

    A discovery carries codes and evidence, not prices. There is deliberately no
    entry/stop/target on this model: the object that finds an opportunity is not the
    object that may describe an order.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: str = Field(min_length=3, max_length=16)
    timeframe: str = Field(min_length=1, max_length=8)
    codes: tuple[str, ...] = Field(min_length=1)
    notes: tuple[str, ...] = ()
    candidate: bool = False
    direction: Direction | None = None
    evidence: tuple[EvidenceRef, ...] = ()

    @field_validator("instrument")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.strip().upper()

    @model_validator(mode="after")
    def _a_discovery_cites_evidence(self) -> "Discovery":
        if not self.evidence:
            raise ValueError("a discovery must cite at least one evidence reference")
        return self


class Proposal(BaseModel):
    """ANALYST's output: a plan for the risk gate to consider, not a permission.

    The validators encode what makes a plan *coherent*. A stop on the wrong side of the
    entry, or a target that does not pay for the risk, is not a conservative plan the
    gate should filter afterwards — it is a malformed one, refused here so it never
    reaches a reviewer that might argue about it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument: str = Field(min_length=3, max_length=16)
    timeframe: str = Field(min_length=1, max_length=8)
    direction: Direction
    entry_price: float = Field(gt=0)
    stop_price: float = Field(gt=0)
    target_price: float = Field(gt=0)
    strategy: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    reasons: tuple[str, ...] = ()
    invalidations: tuple[str, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()

    @field_validator("instrument")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.strip().upper()

    @model_validator(mode="after")
    def _coherent_plan(self) -> "Proposal":
        if self.direction == "BUY":
            if self.stop_price >= self.entry_price:
                raise ValueError("a BUY stop must sit below the entry")
            if self.target_price <= self.entry_price:
                raise ValueError("a BUY target must sit above the entry")
        else:
            if self.stop_price <= self.entry_price:
                raise ValueError("a SELL stop must sit above the entry")
            if self.target_price >= self.entry_price:
                raise ValueError("a SELL target must sit below the entry")
        if not self.evidence:
            raise ValueError(
                "a proposal must cite at least one evidence reference; an unsupported "
                "plan is an assertion"
            )
        return self

    @property
    def risk_per_unit(self) -> float:
        return abs(self.entry_price - self.stop_price)

    @property
    def reward_risk(self) -> float:
        risk = self.risk_per_unit
        return 0.0 if risk <= 0 else abs(self.target_price - self.entry_price) / risk

    def to_dict(self) -> dict:
        body = self.model_dump(mode="json")
        body["reward_risk"] = round(self.reward_risk, 4)
        return body


class Challenge(BaseModel):
    """SKEPTIC's output: a finding against a proposal, and optionally a veto."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    codes: tuple[str, ...] = Field(min_length=1)
    reasons: tuple[str, ...] = Field(min_length=1)
    veto: bool = False
    severity: Literal["info", "warning", "critical"] = "warning"
    evidence: tuple[EvidenceRef, ...] = ()

    @field_validator("codes", "reasons")
    @classmethod
    def _not_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(item.strip() for item in value if item and item.strip())
        if not cleaned:
            raise ValueError("a challenge must say something")
        return cleaned

    @model_validator(mode="after")
    def _a_veto_is_reviewable(self) -> "Challenge":
        #: A veto with no evidence is indistinguishable from a mood. A *warning* may
        #: stand without evidence; a block may not.
        if self.veto and not self.evidence:
            raise ValueError("a veto must cite evidence, or it is not reviewable")
        return self


class Veto(BaseModel):
    """A veto is a challenge that blocks.

    Its own type, so a caller cannot pass a challenge and hope it was treated as
    advisory: constructing a Veto requires ``veto=True``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    challenge: Challenge
    reason: str = Field(min_length=1, max_length=240)

    @model_validator(mode="after")
    def _must_veto(self) -> "Veto":
        if not self.challenge.veto:
            raise ValueError("a Veto must wrap a challenge with veto=True")
        return self



class AgentRun(BaseModel):
    """One agent's execution, recorded.

    Every field the milestone requires: identity, cycle, inputs, output, decision
    status, evidence, timestamps, duration, error state, timeout state, and model
    metadata when an AI produced the output.

    ``deterministic`` is explicit rather than inferred from ``model is None``: a
    reader must be able to tell "this was computed by code" from "this was produced by
    a model whose name we forgot to record".
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent: Literal["SCOUT", "ANALYST", "SKEPTIC"]
    cycle_id: str = Field(min_length=1, max_length=64)
    status: Literal["OK", "BLOCKED", "SKIPPED", "ERROR", "TIMEOUT"]
    code: str = Field(default="", max_length=64)
    message: str = Field(default="", max_length=600)
    input_refs: tuple[EvidenceRef, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    #: Non-veto agent codes (e.g. SCOUT observations) that are not refusal reasons.
    observations: tuple[str, ...] = ()
    #: The agent's structured output, already validated by its own contract.
    output: dict[str, Any] | None = None
    started_at: datetime = Field(default_factory=_utcnow)
    ended_at: datetime = Field(default_factory=_utcnow)
    duration_ms: float = Field(default=0.0, ge=0.0)
    error: str = Field(default="", max_length=300)
    timed_out: bool = False
    #: AI metadata. Absent for a deterministic agent, and reported as such.
    model: str | None = None
    prompt_hash: str | None = None
    deterministic: bool = True

    @model_validator(mode="after")
    def _consistent(self) -> "AgentRun":
        if self.status == "TIMEOUT" and not self.timed_out:
            raise ValueError("a TIMEOUT run must set timed_out=True")
        if self.status == "ERROR" and not self.error:
            raise ValueError("an ERROR run must say what failed")
        if self.model and self.deterministic:
            raise ValueError("a run cannot name an AI model and claim to be deterministic")
        return self

    @property
    def blocked(self) -> bool:
        """True when this run refuses to let the cycle proceed."""

        return self.status in ("BLOCKED", "ERROR", "TIMEOUT")

    def to_dict(self) -> dict:
        return self.model_dump(mode="json")

