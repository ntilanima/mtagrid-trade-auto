"""M6 integration — SCOUT, ANALYST and SKEPTIC as supervised cycle stages.

The agents are only a control if the cycle actually consults them. This module is the
seam: it builds one :class:`~app.agents.contracts.AgentContext` from facts the cycle
already measured, runs each agent through :func:`~app.agents.base.run_agent`, and turns
the run record into a stage result the supervisor can refuse on.

Three rules make the layer fail closed:

1. **A veto blocks.** A ``BLOCKED`` SKEPTIC run is a refusal, and the supervisor stops
   the cycle before a token is minted.
2. **An error or timeout blocks.** "The agent did not answer" is never an approval.
3. **No opinion blocks where an opinion was required.** ANALYST and SKEPTIC returning
   ``None`` (``SKIPPED``) refuses the cycle; only SCOUT may legitimately have nothing
   to report.

Nothing here imports a broker, an adapter or an executor: the package boundary test
extends to this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.agents.analyst import Analyst
from app.agents.base import InMemoryAgentRunStore, PersistentAgentRunStore, run_agent
from app.agents.contracts import AgentContext, AgentRun, Challenge, Discovery, EvidenceRef, Proposal
from app.agents.scout import Scout
from app.agents.skeptic import Skeptic
from app.market_data.events import get_default_provider

__all__ = [
    "AGENT_RUN_STORE",
    "AGENT_STAGES",
    "AgentReviewer",
    "AgentReviewResult",
]

#: The review stages, in order, inserted between a cycle's ``proposal`` and ``risk``.
AGENT_STAGES: tuple[str, ...] = ("scout", "analyst", "skeptic")

#: One process-wide run store. It keeps this process's runs in memory for the live
#: desk and writes every run through to ``agent_runs`` (migration 0023), so history
#: survives a restart and is attributed to the process that produced it.
AGENT_RUN_STORE = PersistentAgentRunStore()


@dataclass(frozen=True)
class AgentReviewResult:
    """One agent's contribution to a cycle, already interpreted as a verdict."""

    role: str
    run: AgentRun
    blocked: bool
    code: str = ""
    message: str = ""

    def to_stage(self) -> dict | None:
        """``None`` when the stage passed, else the supervisor's refusal shape."""

        if not self.blocked:
            return None
        return {
            "ok": False,
            "code": self.code or f"{self.role}_REFUSED",
            "message": self.message or f"{self.role} refused the cycle",
            "agent_run": self.run.to_dict(),
        }


class AgentReviewer:
    """Runs the intelligence agents and reports their verdicts as cycle stages."""

    def __init__(
        self,
        config: Any | None = None,
        *,
        store: InMemoryAgentRunStore | None = None,
        timeout_seconds: float | None = None,
        events_provider: Any | None = None,
    ) -> None:
        self.config = config
        self.store = store or AGENT_RUN_STORE
        self.timeout_seconds = float(
            timeout_seconds
            if timeout_seconds is not None
            else getattr(config, "agent_timeout_seconds", 5.0) or 5.0
        )
        #: One provider per reviewer, shared by SCOUT and the context builder, so the
        #: event list an agent sees is the same list the cycle recorded as evidence.
        self.events_provider = events_provider or get_default_provider()
        self.scout = Scout(events_provider=self.events_provider)
        self.analyst = Analyst()
        self.skeptic = Skeptic()

    # --- context ---------------------------------------------------------
    def context(
        self,
        *,
        cycle_id: str,
        account_id: str,
        broker: str,
        environment: str,
        instrument: str,
        timeframe: str,
        observations: Mapping[str, Any] | None = None,
        proposal: Mapping[str, Any] | None = None,
        evidence: tuple[EvidenceRef, ...] = (),
        generated_at: datetime | None = None,
    ) -> AgentContext:
        """Build the context once, so every agent sees the same facts."""

        measured = dict(observations or {})
        #: Economic events are environment facts, not an agent's invention. Supply them
        #: when the caller did not, so SCOUT and SKEPTIC share one list.
        if "events" not in measured:
            now = generated_at or datetime.now(UTC)
            try:
                measured["events"] = [
                    {
                        "currency": event.currency,
                        "impact": event.impact,
                        "title": event.title,
                        "scheduled_at": event.scheduled_at.isoformat(),
                        "source": event.source,
                    }
                    for event in self.events_provider.high_impact_within(
                        hours=24, now=now
                    )
                ]
                status = self.events_provider.status()
                measured["events_available"] = bool(status.get("available", False))
                measured["events_status"] = status
            except Exception as exc:  # noqa: BLE001 - an outage is "unknown", not "clear"
                measured["events"] = []
                measured["events_available"] = False
                measured["events_status"] = {
                    "provider": self.events_provider.name,
                    "available": False,
                    "reason": type(exc).__name__,
                }
        return AgentContext(
            cycle_id=cycle_id,
            account_id=account_id,
            broker=broker,
            environment=environment,
            instrument=instrument,
            timeframe=timeframe,
            generated_at=generated_at or datetime.now(UTC),
            evidence=tuple(evidence),
            observations=measured,
            proposal=dict(proposal) if proposal is not None else None,
        )

    # --- stages ----------------------------------------------------------
    def stages(
        self,
        *,
        cycle_id: str,
        account_id: str,
        broker: str,
        environment: str,
        instrument: str,
        timeframe: str,
        observations: Mapping[str, Any] | None = None,
        proposal: Mapping[str, Any] | None = None,
        evidence: tuple[EvidenceRef, ...] = (),
        generated_at: datetime | None = None,
    ) -> dict[str, Callable[[], Any]]:
        """Return one callable per agent stage, all sharing one context."""

        context = self.context(
            cycle_id=cycle_id,
            account_id=account_id,
            broker=broker,
            environment=environment,
            instrument=instrument,
            timeframe=timeframe,
            observations=observations,
            proposal=proposal,
            evidence=evidence,
            generated_at=generated_at,
        )
        return {
            "scout": lambda _request=None: self.scout_stage(context).to_stage(),
            "analyst": lambda _request=None: self.analyst_stage(context).to_stage(),
            "skeptic": lambda _request=None: self.skeptic_stage(context).to_stage(),
        }

    def scout_stage(self, context: AgentContext) -> AgentReviewResult:
        #: SCOUT may legitimately discover nothing; that is ``SKIPPED``, not a block.
        return self._run(self.scout, context, Discovery, block_on_skipped=False)

    def analyst_stage(self, context: AgentContext) -> AgentReviewResult:
        #: With no validated proposal there is nothing to take to risk; refuse.
        return self._run(self.analyst, context, Proposal, block_on_skipped=True)

    def skeptic_stage(self, context: AgentContext) -> AgentReviewResult:
        #: An unreviewed proposal is not an approved one; refuse.
        return self._run(self.skeptic, context, Challenge, block_on_skipped=True)

    def run_all(self, context: AgentContext) -> tuple[AgentReviewResult, ...]:
        return (
            self.scout_stage(context),
            self.analyst_stage(context),
            self.skeptic_stage(context),
        )

    # --- internals -------------------------------------------------------
    def _run(
        self,
        agent: Any,
        context: AgentContext,
        output_model: type,
        *,
        block_on_skipped: bool,
    ) -> AgentReviewResult:
        run = run_agent(
            agent,
            context,
            timeout_seconds=self.timeout_seconds,
            store=self.store,
            output_model=output_model,
        )
        self._publish(context, run)
        if run.status == "BLOCKED":
            return AgentReviewResult(
                role=run.agent,
                run=run,
                blocked=True,
                code=run.code or f"{run.agent}_VETO",
                message=run.message or f"{run.agent} vetoed the proposal",
            )
        if run.status in ("ERROR", "TIMEOUT"):
            return AgentReviewResult(
                role=run.agent,
                run=run,
                blocked=True,
                code=run.code or f"{run.agent}_{run.status}",
                message=run.message
                or f"{run.agent} did not produce a usable answer; the cycle is refused",
            )
        if run.status == "SKIPPED" and block_on_skipped:
            return AgentReviewResult(
                role=run.agent,
                run=run,
                blocked=True,
                code=f"{run.agent}_NO_OPINION",
                message=(
                    f"{run.agent} had no opinion, which is not an approval of the "
                    "proposal"
                ),
            )
        return AgentReviewResult(role=run.agent, run=run, blocked=False)

    def _publish(self, context: AgentContext, run: AgentRun) -> None:
        """Publish the agent's actual structured output to the live room.

        The event carries the run's own output, code and reasons. The room never
        renders a reasoning paragraph an agent did not produce: if the run has no
        output, the detail says so and the UI shows nothing beyond the status.
        """

        role = str(run.agent).upper()
        if role == "SCOUT":
            event_type = (
                "MARKET_CONDITION_DETECTED"
                if run.status in ("OK", "SKIPPED")
                else "SIGNAL_REJECTED"
            )
        elif role == "ANALYST":
            event_type = "ANALYST_APPROVED" if run.status == "OK" else "SIGNAL_REJECTED"
        elif role == "SKEPTIC":
            if run.status == "BLOCKED":
                event_type = "SKEPTIC_VETOED"
            elif run.status == "OK":
                event_type = "SKEPTIC_APPROVED"
            else:
                event_type = "SIGNAL_REJECTED"
        else:  # pragma: no cover - contracts only allow the three roles
            event_type = "SIGNAL_REJECTED"
        try:
            from app.live.events import publish_event

            signal_id = context.observations.get("signal_id") or ""
            publish_event(
                event_type,
                account_id=context.account_id,
                engine_id=str(context.observations.get("engine_id") or "") or None,
                symbol=context.instrument,
                timeframe=context.timeframe,
                source=role,
                message=run.message
                or (run.code and f"{role}: {run.code}")
                or f"{role} {run.status}",
                detail={
                    "agent": role,
                    "status": run.status,
                    "code": run.code,
                    "reasons": list(run.observations),
                    "output": run.output,
                    "run": run.to_dict(),
                    "cycle_id": context.cycle_id,
                    "plan_id": context.cycle_id,
                    "signal_id": signal_id,
                    "environment": context.environment,
                    "broker": context.broker,
                    "instrument": context.instrument,
                    "timeframe": context.timeframe,
                },
                plan_id=context.cycle_id,
                signal_id=signal_id or None,
            )
        except Exception:  # noqa: BLE001 - the decision is already taken
            return

    def latest(self, limit: int = 20) -> list[dict]:
        return [run.to_dict() for run in self.store.latest(limit)]
