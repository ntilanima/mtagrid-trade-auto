"""Deterministic trading-cycle orchestration (M7).

Scope, stated because two things here are called "supervisor"
------------------------------------------------------------
``app/engines/supervisor.py`` owns **engine processes** — start, stop, pause, the
fleet, the emergency stop. This module owns **one account's trading cycle**: the order
of stages, the timeout on each, the guarantee that two cycles never run for the same
account at once, and the fact that it is the only place an
:class:`~app.execution.authorisation_token.ExecutionAuthorisationToken` is issued.

Why that last point matters: M1 built a token an executor can verify, but a token is
only worth something if exactly one component can mint it. This is that component.

Stage order (fixed, and a stage that refuses stops the cycle):

```
data → proposal → [scout → analyst → skeptic] → risk → portfolio → authorisation → execution
```

The agent stages are optional: they run only when the caller supplies them, so a
deployment with agents disabled keeps the original six-stage cycle. When they are
supplied, a SKEPTIC veto, an agent error or an agent timeout stops the cycle **before**
the risk gate and before any token is minted.

Each stage returns a value or raises; each is bounded by ``stage_timeout_seconds`` and
a timeout is a refusal, never an approval. The stages are **injected callables** so
this module imports no broker, no strategy and no adapter: it orchestrates, it does not
decide what to trade. That is what makes it testable without a market.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any

from app.config import Settings, settings
from app.execution.authorisation_token import (
    AuthorisationRequest,
    ExecutionAuthorisationAuthority,
    ExecutionAuthorisationToken,
)
from app.execution.events import ExecutionEvent, ExecutionEventStore

__all__ = [
    "AGENT_STAGES",
    "CYCLE_STAGES",
    "CycleOutcome",
    "CycleRequest",
    "StageVerdict",
    "TradingCycleSupervisor",
]

logger = logging.getLogger(__name__)

#: Every stage, in the order they run. A stage may not be skipped silently: a caller
#: that supplies no callable for a stage gets a refusal naming the stage.
CYCLE_STAGES: tuple[str, ...] = (
    "data",
    "proposal",
    "risk",
    "portfolio",
    "authorisation",
    "execution",
)

#: The optional intelligence stages, inserted between ``proposal`` and ``risk`` when
#: the caller supplies them. They are never able to approve: they can only refuse.
AGENT_STAGES: tuple[str, ...] = ("scout", "analyst", "skeptic")

STATUS_EXECUTED = "executed"
STATUS_BLOCKED = "blocked"
STATUS_TIMEOUT = "timeout"
STATUS_ERROR = "error"
STATUS_IN_PROGRESS = "in_progress"

#: Distinguishes "this stage takes no argument" from "the previous stage returned
#: ``None``", which are different things: a proposal stage that finds no setup must
#: still hand its ``None`` to the risk stage rather than mutating the call signature.
_NO_ARGUMENT = object()



@dataclass(frozen=True)
class CycleRequest:
    """What the cycle is being asked to trade, already sized by the risk gate.

    The supervisor does not size: it carries the sized instruction through the stages
    and binds the final values into the authorisation.
    """

    account_id: str
    broker: str
    environment: str
    instrument: str
    direction: str
    volume: float
    client_order_id: str
    stop_price: float | None = None
    target_price: float | None = None
    #: The price the portfolio caps are measured at — the proposal's entry, never the
    #: take-profit. Using the target here would inflate or deflate the notional by the
    #: reward multiple and make the cap meaningless.
    reference_price: float | None = None
    planned_loss: float = 0.0

    evidence: Mapping[str, Any] = field(default_factory=dict)
    instrument_spec: Any | None = None


@dataclass(frozen=True)
class StageVerdict:
    stage: str
    status: str
    code: str = ""
    message: str = ""
    duration_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "status": self.status,
            "code": self.code,
            "message": self.message,
            "duration_ms": round(self.duration_ms, 2),
        }


@dataclass(frozen=True)
class CycleOutcome:
    status: str
    stage: str = ""
    code: str = ""
    message: str = ""
    stages: tuple[StageVerdict, ...] = ()
    authorisation: dict | None = None
    volume: float | None = None
    result: Any = None

    @property
    def executed(self) -> bool:
        return self.status == STATUS_EXECUTED

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "stage": self.stage,
            "code": self.code,
            "message": self.message,
            "volume": None if self.volume is None else round(float(self.volume), 4),
            "authorisation": self.authorisation,
            "stages": [row.to_dict() for row in self.stages],
        }


def _refusal(value: Any) -> tuple[str, str] | None:
    """Interpret a stage's return value as ``(code, message)`` when it is a refusal.

    Accepted shapes, because the callables are injected and a supervisor should not
    dictate their return type:

    * ``None`` / ``True`` — passed;
    * ``False`` — refused without a reason (``STAGE_REFUSED``);
    * a mapping with ``ok: false`` (or ``approved: false``) plus ``code``/``message``;
    * an object with ``approved is False`` and ``display_code``/``reasons``;
    * ``(code, message)`` tuple — refused with that reason.
    """

    if value is None or value is True:
        return None
    if value is False:
        return "STAGE_REFUSED", "the stage refused without a reason"
    if isinstance(value, Mapping):
        if value.get("ok") is False or value.get("approved") is False:
            code = str(value.get("code") or value.get("display_code") or "STAGE_REFUSED")
            reasons = value.get("message") or value.get("reasons") or ""
            if isinstance(reasons, (list, tuple)):
                reasons = "; ".join(str(item) for item in reasons)
            return code, str(reasons) or "the stage refused"
        return None
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
        return value[0], str(value[1])
    approved = getattr(value, "approved", None)
    if approved is False:
        code = str(getattr(value, "display_code", None) or "STAGE_REFUSED")
        reasons = getattr(value, "reasons", ()) or ()
        text = "; ".join(str(item) for item in reasons) if reasons else "the stage refused"
        return code, text
    #: A verdict object that reports ``ok`` (the portfolio guard, and any stage written
    #: in the same style). ``codes`` is a tuple of stable strings.
    ok_attribute = getattr(value, "ok", None)
    if ok_attribute is False:
        codes = getattr(value, "codes", ()) or ()
        code = str(codes[0]) if codes else "STAGE_REFUSED"
        reasons = getattr(value, "reasons", ()) or getattr(value, "message", "") or ()
        if isinstance(reasons, (list, tuple)):
            text = "; ".join(str(item) for item in reasons)
        else:
            text = str(reasons)
        return code, text or "the stage refused"
    return None



class TradingCycleSupervisor:
    """Runs one cycle, in order, once per account, and issues its authorisation.

    ``portfolio`` is optional: when supplied it is evaluated **before** the
    authorisation is issued, so the token binds the volume that will actually be sent.
    A token bound to a larger size would be refused by the executor, and one issued
    before a reduction would misstate what was authorised.
    """

    def __init__(
        self,
        authority: ExecutionAuthorisationAuthority,
        *,
        portfolio: Any | None = None,
        config: Settings | None = None,
        stage_timeout_seconds: float = 5.0,
        authorisation_ttl_seconds: float | None = None,
        events: ExecutionEventStore | None = None,
    ) -> None:
        self.authority = authority
        self.portfolio = portfolio
        self.config = config or settings
        self.stage_timeout_seconds = float(stage_timeout_seconds)
        self.authorisation_ttl_seconds = authorisation_ttl_seconds
        #: The data and portfolio guards are deterministic bookkeeping, not agent
        #: runs. When a store is supplied their verdicts are written to the same
        #: lifecycle log the console reads, so the cards stop guessing.
        self.events = events
        self._lock = threading.Lock()
        self._inflight: set[str] = set()

    # --- single flight ---------------------------------------------------
    def _claim(self, account_id: str) -> bool:
        with self._lock:
            key = (account_id or "").strip()
            if not key or key in self._inflight:
                return False
            self._inflight.add(key)
            return True

    def _release(self, account_id: str) -> None:
        with self._lock:
            self._inflight.discard((account_id or "").strip())

    def in_flight(self) -> list[str]:
        with self._lock:
            return sorted(self._inflight)

    # --- the cycle -------------------------------------------------------
    def run(
        self,
        request: CycleRequest,
        *,
        data: Callable[[], Any] | None = None,
        proposal: Callable[[CycleRequest], Any] | None = None,
        risk: Callable[[Any], Any] | None = None,
        execute: Callable[[Any, ExecutionAuthorisationToken], Any] | None = None,
        scout: Callable[[CycleRequest], Any] | None = None,
        analyst: Callable[[CycleRequest], Any] | None = None,
        skeptic: Callable[[CycleRequest], Any] | None = None,
    ) -> CycleOutcome:
        """Run one cycle. Never raises for a stage refusal, timeout or error."""

        if not self._claim(request.account_id):
            return CycleOutcome(
                status=STATUS_IN_PROGRESS,
                code="CYCLE_IN_PROGRESS",
                message=(
                    "a cycle is already running for this account; a second one would "
                    "duplicate the order"
                ),
            )

        stages: list[StageVerdict] = []
        try:
            verdict, _ = self._stage("data", data)
            stages.append(verdict)
            self._record_guard(request, verdict, approved_code="DATA_APPROVED")
            if not verdict.ok:
                return self._stop(verdict, stages)

            verdict, proposal_value = self._stage("proposal", proposal, request)
            stages.append(verdict)
            if not verdict.ok:
                return self._stop(verdict, stages)

            #: Agent review runs after the strategy has proposed and before the risk
            #: gate. A veto, failure or timeout stops the cycle here: no risk decision
            #: is consulted and no authorisation exists to submit.
            for name, agent_stage in (
                ("scout", scout),
                ("analyst", analyst),
                ("skeptic", skeptic),
            ):
                if agent_stage is None:
                    continue
                verdict, _agent_value = self._stage(name, agent_stage, request)
                stages.append(verdict)
                if not verdict.ok:
                    return self._stop(verdict, stages)

            verdict, _risk = self._stage("risk", risk, proposal_value)
            stages.append(verdict)
            if not verdict.ok:
                return self._stop(verdict, stages)

            volume = float(request.volume)
            evidence: dict[str, Any] = dict(request.evidence or {})

            verdict, portfolio_verdict = self._stage(
                "portfolio", self._portfolio_stage(request, volume), optional=True
            )
            stages.append(verdict)
            if not verdict.ok:
                self._record_guard(
                    request,
                    verdict,
                    approved_code="PORTFOLIO_APPROVED",
                    detail={"volume": volume},
                )
                return self._stop(verdict, stages)
            if portfolio_verdict is not None:
                volume = float(getattr(portfolio_verdict, "volume", volume) or volume)
                describe = getattr(portfolio_verdict, "to_dict", None)
                evidence["portfolio"] = describe() if callable(describe) else {}
                if volume < float(request.volume):
                    evidence["portfolio_reduced_from"] = float(request.volume)
            self._record_guard(
                request,
                verdict,
                approved_code="PORTFOLIO_APPROVED",
                detail={
                    "volume": volume,
                    "reduced": volume < float(request.volume),
                },
            )

            verdict, token = self._stage(
                "authorisation", self._issue(request, volume, evidence)
            )
            stages.append(verdict)
            if not verdict.ok:
                return self._stop(verdict, stages)

            verdict, result = self._stage(
                "execution", execute, proposal_value, token=token
            )
            stages.append(verdict)
            if not verdict.ok:
                return self._stop(verdict, stages, volume=volume, token=token)

            return CycleOutcome(
                status=STATUS_EXECUTED,
                stage="execution",
                code="EXECUTED",
                message="the cycle completed and the order was submitted",
                stages=tuple(stages),
                authorisation=token.describe() if token is not None else None,
                volume=volume,
                result=result,
            )
        finally:
            self._release(request.account_id)


    # --- internals -------------------------------------------------------
    def _record_guard(
        self,
        request: CycleRequest,
        verdict: StageVerdict,
        *,
        approved_code: str,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        """Append the data/portfolio verdict to the lifecycle log, when configured.

        A SKIPPED optional portfolio stage is not activity: no guard was consulted.
        An audit failure must not stop a protective decision, so it is logged here
        rather than raised into the cycle.
        """

        if self.events is None or verdict.stage not in ("data", "portfolio"):
            return
        if verdict.code == "SKIPPED":
            return
        if verdict.status == "ok":
            outcome = "ok"
            code = verdict.code or approved_code
            message = verdict.message or f"the {verdict.stage} guard approved this order"
        elif verdict.status in ("blocked", "error"):
            outcome = "rejected"
            code = verdict.code or "STAGE_REFUSED"
            message = verdict.message or f"the {verdict.stage} guard refused this order"
        else:
            outcome = "uncertain"
            code = verdict.code or "STAGE_TIMEOUT"
            message = verdict.message or f"the {verdict.stage} guard did not finish"

        try:
            self.events.append(
                ExecutionEvent(
                    account_id=request.account_id,
                    client_order_id=request.client_order_id,
                    broker=request.broker,
                    stage=verdict.stage,
                    outcome=outcome,
                    symbol=request.instrument,
                    side=request.direction,
                    code=code,
                    message=message,
                    detail={
                        "status": verdict.status,
                        "duration_ms": round(verdict.duration_ms, 2),
                        **dict(detail or {}),
                    },
                )
            )
        except Exception:  # noqa: BLE001 - an audit outage must not stop the cycle
            logger.exception(
                "Could not record the %s guard verdict", verdict.stage,
                extra={
                    "event": "execution_event_unavailable",
                    "stage": verdict.stage,
                    "client_order_id": request.client_order_id,
                },
            )

    def _stop(
        self,
        verdict: StageVerdict,
        stages: list[StageVerdict],
        *,
        volume: float | None = None,
        token: ExecutionAuthorisationToken | None = None,
    ) -> CycleOutcome:
        status = (
            STATUS_TIMEOUT
            if verdict.status == "timeout"
            else STATUS_ERROR
            if verdict.status == "error"
            else STATUS_BLOCKED
        )
        logger.warning(
            "Trading cycle stopped at %s: %s",
            verdict.stage,
            verdict.code,
            extra={
                "event": "cycle_stopped",
                "stage": verdict.stage,
                "code": verdict.code,
                "status": status,
            },
        )
        return CycleOutcome(
            status=status,
            stage=verdict.stage,
            code=verdict.code or "STAGE_REFUSED",
            message=verdict.message,
            stages=tuple(stages),
            authorisation=None if token is None else token.describe(),
            volume=volume,
        )

    def _stage(
        self,
        name: str,
        call: Callable[..., Any] | None,
        argument: Any = _NO_ARGUMENT,
        *,
        token: ExecutionAuthorisationToken | None = None,
        optional: bool = False,
    ) -> tuple[StageVerdict, Any]:
        """Run one stage under a deadline, converting every failure into a verdict."""

        import time

        if call is None:
            if optional:
                return StageVerdict(name, "ok", code="SKIPPED"), None
            return (
                StageVerdict(
                    name,
                    "blocked",
                    code="STAGE_MISSING",
                    message=f"no {name} stage was supplied, so the cycle cannot run",
                ),
                None,
            )

        def invoke() -> Any:
            if token is not None:
                return call(argument, token)
            if argument is _NO_ARGUMENT:
                return call()
            return call(argument)


        started = time.monotonic()
        #: A fresh pool per stage: a timed-out thread must not poison the next stage.
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"cycle-{name}")
        try:
            future = pool.submit(invoke)
            try:
                value = future.result(timeout=self.stage_timeout_seconds)
            except FutureTimeout:
                return (
                    StageVerdict(
                        name,
                        "timeout",
                        code="STAGE_TIMEOUT",
                        message=(
                            f"the {name} stage did not finish within "
                            f"{self.stage_timeout_seconds:g}s; the cycle is refused"
                        ),
                        duration_ms=(time.monotonic() - started) * 1000.0,
                    ),
                    None,
                )
            except Exception as exc:  # noqa: BLE001 - any stage failure is a refusal
                return (
                    StageVerdict(
                        name,
                        "error",
                        code=getattr(exc, "code", type(exc).__name__),
                        message=str(exc) or type(exc).__name__,
                        duration_ms=(time.monotonic() - started) * 1000.0,
                    ),
                    None,
                )
        finally:
            # ``wait=False`` so a hung stage cannot hold the cycle open for ever.
            pool.shutdown(wait=False)

        duration = (time.monotonic() - started) * 1000.0
        refusal = _refusal(value)
        if refusal is not None:
            code, message = refusal
            return (
                StageVerdict(
                    name, "blocked", code=code, message=message, duration_ms=duration
                ),
                value,
            )
        return StageVerdict(name, "ok", duration_ms=duration), value

    def _portfolio_stage(

        self, request: CycleRequest, volume: float
    ) -> Callable[[], Any] | None:
        if self.portfolio is None:
            return None

        def evaluate() -> Any:
            return self.portfolio.evaluate(
                symbol=request.instrument,
                side=request.direction,
                volume=volume,
                #: The entry the proposal prices at. The executor uses the broker's own
                #: quote and re-evaluates before submitting, so a few pips of difference
                #: here cannot turn a refusal into an approval.
                price=float(request.reference_price or 0.0),
                account_id=request.account_id,
                environment=request.environment,
                planned_loss=float(request.planned_loss),
                spec=request.instrument_spec,
            )


        return evaluate

    def _issue(
        self, request: CycleRequest, volume: float, evidence: Mapping[str, Any]
    ) -> Callable[[], Any]:
        def issue() -> ExecutionAuthorisationToken:
            kwargs: dict[str, Any] = {}
            if self.authorisation_ttl_seconds:
                kwargs["ttl_seconds"] = self.authorisation_ttl_seconds
            return self.authority.issue(
                AuthorisationRequest(
                    account_id=request.account_id,
                    broker=request.broker,
                    environment=request.environment,
                    instrument=request.instrument,
                    direction=request.direction,
                    volume=volume,
                    client_order_id=request.client_order_id,
                    stop_price=request.stop_price,
                    target_price=request.target_price,
                    evidence=dict(evidence),
                    **kwargs,
                )
            )

        return issue

