"""Running an agent: a deadline, a record, and a boundary.

An agent here is a *function with a contract*: it receives an :class:`AgentContext`,
returns something its own output model validates, and is recorded. Three invariants are
enforced by this module rather than by convention:

1. **A deadline is a refusal.** A run that overruns yields ``TIMEOUT``; it never
   degrades into "probably fine".
2. **An invalid output is a failure.** If the agent returns something its contract
   rejects, the run is ``ERROR`` — the caller cannot decide to use it anyway, because
   the only thing that leaves this function is an :class:`AgentRun`.
3. **No opinion is not approval.** An agent that returns ``None`` produces ``SKIPPED``,
   which is distinct from ``OK`` at the type level.

This module deliberately imports no broker, execution or risk module — a test asserts
it. That is what makes "an agent cannot approve or execute" a property of the package
rather than a promise in a document.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol, runtime_checkable

from app.agents.contracts import AgentContext, AgentRun

__all__ = [
    "Agent",
    "AgentOutputError",
    "InMemoryAgentRunStore",
    "run_agent",
]

logger = logging.getLogger(__name__)


class AgentOutputError(RuntimeError):
    """An agent returned something its contract rejects."""

    code = "AGENT_OUTPUT_INVALID"


@runtime_checkable
class Agent(Protocol):
    """What an agent must be: a role, and an evaluate method that returns data."""

    role: str

    def evaluate(self, context: AgentContext) -> Any: ...


@dataclass
class InMemoryAgentRunStore:
    """Run records held in process memory.

    Deliberately not a database: a durable ``agent_runs`` table needs an approved
    migration, and a store that silently pretended to persist would be worse than one
    that does not. Runs are also mirrored onto the hash-linked audit chain, so they are
    at least attributable within the process that produced them.
    """

    runs: list[AgentRun] = field(default_factory=list)

    def add(self, run: AgentRun) -> AgentRun:
        self.runs.append(run)
        return run

    def by_cycle(self, cycle_id: str) -> list[AgentRun]:
        return [run for run in self.runs if run.cycle_id == cycle_id]

    def latest(self, limit: int = 20) -> list[AgentRun]:
        return self.runs[-limit:]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def run_agent(
    agent: Agent,
    context: AgentContext,
    *,
    timeout_seconds: float = 5.0,
    store: InMemoryAgentRunStore | None = None,
    output_model: type | None = None,
    model: str | None = None,
    prompt_hash: str | None = None,
) -> AgentRun:
    """Run one agent once, and return the record of how it went.

    ``output_model`` is the pydantic contract the agent's return value must satisfy; an
    agent that declares one and returns another shape has a bug, not an opinion, so it
    is an error rather than a coercion.
    """

    started = _utcnow()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"agent-{agent.role}")
    try:
        future = pool.submit(agent.evaluate, context)
        try:
            value = future.result(timeout=float(timeout_seconds))
        except FutureTimeout:
            return _record(
                _run(
                    agent,
                    context,
                    started,
                    status="TIMEOUT",
                    code="AGENT_TIMEOUT",
                    message=(
                        f"{agent.role} did not answer within {float(timeout_seconds):g}s"
                    ),
                    timed_out=True,
                    model=model,
                    prompt_hash=prompt_hash,
                ),
                store,
            )
        except Exception as exc:  # noqa: BLE001 - any failure is a refusal
            return _record(
                _run(
                    agent,
                    context,
                    started,
                    status="ERROR",
                    code=getattr(exc, "code", type(exc).__name__),
                    message=str(exc) or type(exc).__name__,
                    error=f"{type(exc).__name__}: {exc}",
                    model=model,
                    prompt_hash=prompt_hash,
                ),
                store,
            )
    finally:
        #: ``wait=False`` so a hung agent cannot hold the cycle open behind us.
        pool.shutdown(wait=False)

    # --- the agent answered: validate what it said, then record it ----------
    if value is None:
        return _record(
            _run(
                agent,
                context,
                started,
                status="SKIPPED",
                code="NO_OPINION",
                message=f"{agent.role} had nothing to say about this context",
                model=model,
                prompt_hash=prompt_hash,
            ),
            store,
        )

    payload, evidence = _validate(value, output_model, agent.role)
    if payload is None:
        return _record(
            _run(
                agent,
                context,
                started,
                status="ERROR",
                code=AgentOutputError.code,
                message=evidence,
                error=evidence,
                model=model,
                prompt_hash=prompt_hash,
            ),
            store,
        )

    veto = payload.get("veto") is True
    codes = payload.get("codes") or []
    reasons = payload.get("reasons") or []
    return _record(
        _run(
            agent,
            context,
            started,
            status="BLOCKED" if veto else "OK",
            code=str(codes[0]) if veto and codes else "",
            message=str(reasons[0]) if veto and reasons else "",
            output=payload,
            evidence=evidence,
            model=model,
            prompt_hash=prompt_hash,
        ),
        store,
    )


def _run(
    agent: Agent,
    context: AgentContext,
    started: datetime,
    *,
    status: str,
    code: str = "",
    message: str = "",
    output: dict | None = None,
    evidence: Any = (),
    error: str = "",
    timed_out: bool = False,
    model: str | None = None,
    prompt_hash: str | None = None,
) -> AgentRun:
    ended = _utcnow()
    return AgentRun(
        agent=agent.role,  # type: ignore[arg-type]
        cycle_id=context.cycle_id,
        status=status,  # type: ignore[arg-type]
        code=code[:64],
        message=message[:600],
        input_refs=tuple(context.evidence),
        evidence=tuple(evidence),
        output=output,
        started_at=started,
        ended_at=ended,
        duration_ms=max(0.0, (ended - started).total_seconds() * 1000.0),
        error=error[:300],
        timed_out=timed_out,
        model=model,
        prompt_hash=prompt_hash,
        deterministic=model is None,
    )



def _validate(value: Any, output_model: type | None, role: str) -> tuple[dict | None, Any]:
    """Return ``(payload, evidence_refs)`` or ``(None, reason)``.

    A returned dict that never passed a contract is refused when the caller declared
    one: "the agent said so" is not a shape, and a shape is what the record needs.
    """

    if output_model is None:
        if isinstance(value, dict):
            return value, ()
        return None, f"{role} returned {type(value).__name__}, not a mapping"
    try:
        validated = (
            value
            if isinstance(value, output_model)
            else output_model.model_validate(value)
        )
    except Exception as exc:  # noqa: BLE001 - a contract failure is a refusal
        return None, f"{role} output failed its contract: {exc}"
    payload = validated.model_dump(mode="json")
    evidence = tuple(getattr(validated, "evidence", ()) or ())
    return payload, evidence


def _record(run: AgentRun, store: InMemoryAgentRunStore | None) -> AgentRun:
    """Store the run and mirror it onto the audit chain. Never raises."""

    if store is not None:
        try:
            store.add(run)
        except Exception:  # noqa: BLE001 - a store must not break a decision
            logger.warning(
                "agent run could not be stored",
                extra={"event": "agent_run_store_failed", "agent": run.agent},
            )
    try:
        from app.observability.chain import audit_chain

        audit_chain.record(
            f"agent:{run.agent.lower()}",
            run.status.lower(),
            cycle_id=run.cycle_id,
            code=run.code,
            duration_ms=round(run.duration_ms, 2),
            deterministic=run.deterministic,
        )
    except Exception:  # noqa: BLE001 - the trail must not break a decision
        logger.warning(
            "agent run could not be mirrored onto the audit chain",
            extra={"event": "agent_run_chain_failed", "agent": run.agent},
        )
    return run

