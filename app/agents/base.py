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
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from app.agents.contracts import AgentContext, AgentRun

__all__ = [
    "Agent",
    "AgentOutputError",
    "InMemoryAgentRunStore",
    "PersistentAgentRunStore",
    "load_agent_runs",
    "prune_agent_runs",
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


def _load_agent_runs(limit: int) -> tuple[list[AgentRun], bool]:
    """Recent durable runs plus whether the history store was readable."""

    from sqlalchemy import select

    from app.agents.contracts import AgentRun
    from app.db.database import SessionLocal
    from app.db.models import AgentRunRecord

    try:
        with SessionLocal() as db:
            rows = (
                db.execute(
                    select(AgentRunRecord)
                    .order_by(AgentRunRecord.id.desc())
                    .limit(max(1, limit))
                )
                .scalars()
                .all()
            )
    except Exception:  # noqa: BLE001 - an unmigrated database is a state, not a crash
        logger.warning(
            "agent run history could not be read",
            extra={"event": "agent_run_history_failed"},
        )
        return [], False
    runs: list[AgentRun] = []
    for row in reversed(rows):
        try:
            runs.append(AgentRun.model_validate(dict(row.payload or {})))
        except Exception:  # noqa: BLE001 - a corrupt row is skipped, not guessed at
            logger.error(
                "agent run row failed its contract",
                extra={"event": "agent_run_row_invalid", "run_id": row.id},
            )
    return runs, True


def load_agent_runs(limit: int = 200) -> list[AgentRun]:
    """Recent durable runs, oldest first. A read failure returns ``[]``."""

    return _load_agent_runs(limit)[0]


def prune_agent_runs(days: int | None = None) -> int:
    """Delete agent-run rows older than the retention window. Never raises.

    Retention is about the history view, not about hiding a decision: the execution
    ledger and incident tables are separate. ``0`` disables pruning. A missing table
    or a failed delete is logged and leaves the rows in place.
    """

    from sqlalchemy import delete

    from app.config import settings
    from app.db.database import SessionLocal
    from app.db.models import AgentRunRecord

    window = settings.agent_runs_retention_days if days is None else int(days)
    if window <= 0:
        return 0
    cutoff = _utcnow() - timedelta(days=window)
    try:
        with SessionLocal() as db:
            deleted = db.execute(
                delete(AgentRunRecord).where(AgentRunRecord.created_at < cutoff)
            ).rowcount
            db.commit()
    except Exception:  # noqa: BLE001 - retention must not break a run
        logger.warning(
            "agent run retention could not be applied",
            extra={"event": "agent_run_prune_failed"},
        )
        return 0
    if deleted:
        logger.info(
            "Pruned old agent runs",
            extra={"event": "agent_runs_pruned", "count": int(deleted or 0)},
        )
    return int(deleted or 0)


@dataclass
class PersistentAgentRunStore(InMemoryAgentRunStore):
    """Run records kept in memory *and* written through to ``agent_runs``.

    Memory is the live view the desk reads every few seconds; the table is history.
    A failed write is logged and does not fail the cycle: an agent's verdict is a
    decision already made, and losing its audit row must not turn an approval into a
    silent error.
    """

    persisted: bool = field(default=True)

    def add(self, run: AgentRun) -> AgentRun:
        super().add(run)
        self.persisted = self._persist(run)
        return run

    @staticmethod
    def _persist(run: AgentRun) -> bool:
        from app.db.database import SessionLocal
        from app.db.models import AgentRunRecord

        try:
            with SessionLocal() as db:
                db.add(
                    AgentRunRecord(
                        agent=run.agent,
                        cycle_id=run.cycle_id,
                        status=run.status,
                        code=run.code,
                        message=run.message,
                        started_at=run.started_at,
                        ended_at=run.ended_at,
                        duration_ms=float(run.duration_ms or 0.0),
                        error=run.error,
                        timed_out=run.timed_out,
                        model=run.model,
                        prompt_hash=run.prompt_hash,
                        deterministic=run.deterministic,
                        payload=run.to_dict(),
                    )
                )
                db.commit()
            #: Best-effort retention; a failure is logged and the run is still stored.
            prune_agent_runs()
            return True
        except Exception:  # noqa: BLE001 - persistence must not break a decision
            logger.warning(
                "agent run could not be persisted",
                extra={"event": "agent_run_persist_failed", "agent": run.agent},
            )
            return False

    def latest_with_history(self, limit: int = 200) -> tuple[list[AgentRun], bool]:
        """This process's runs plus durable history from before it started."""

        history, durable = _load_agent_runs(limit)
        live = self.runs[-limit:]
        #: Live runs are also in the table; prefer the in-memory objects (same content)
        #: and keep durable rows the process has not seen, e.g. after a restart.
        seen = {(run.agent, run.cycle_id, run.started_at, run.status) for run in live}
        merged = [run for run in history if (run.agent, run.cycle_id, run.started_at, run.status) not in seen]
        merged.extend(live)
        merged.sort(key=lambda run: run.ended_at)
        return merged[-max(1, limit):], durable


def _utcnow() -> datetime:
    return datetime.now(UTC)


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
    codes = tuple(str(item) for item in (payload.get("codes") or []) if item)
    reasons = payload.get("reasons") or payload.get("notes") or []
    return _record(
        _run(
            agent,
            context,
            started,
            status="BLOCKED" if veto else "OK",
            code=str(codes[0]) if veto and codes else "",
            message=str(reasons[0]) if veto and reasons else "",
            #: An advisory code (a SCOUT observation, a SKEPTIC warning) is not a
            #: refusal, so it travels as an observation and never as a block code.
            observations=() if veto else codes,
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
    observations: tuple[str, ...] = (),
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
        observations=observations,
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

