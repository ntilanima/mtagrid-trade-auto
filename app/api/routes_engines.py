"""Engine control and monitoring.

Every operation is a control action on an existing account engine: start, pause,
resume, stop, restart, reconcile, and one global emergency stop.  None of them
creates an order, sets a side or a volume, and none can widen an authorisation:
the worker's adapter was already built inside the execution gates.

Path segments avoid ``orders``/``execute``/``execution``/``live``/``funding`` on
purpose, so the safety middleware is never relaxed for a control surface.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.engines.service import EngineService
from app.engines.state import EngineStateError, EngineTransitionError
from app.engines.supervisor import SupervisorError, supervisor

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/engines", tags=["engines"])


def _actor(request: Request) -> str:
    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, SupervisorError):
        return HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        )
    if isinstance(exc, EngineStateError):
        return HTTPException(
            status_code=404, detail={"code": exc.code, "message": str(exc)}
        )
    if isinstance(exc, EngineTransitionError):
        return HTTPException(
            status_code=409, detail={"code": exc.code, "message": str(exc)}
        )
    return HTTPException(
        status_code=400, detail={"code": "ENGINE_CONTROL_ERROR", "message": str(exc)}
    )


class StopRequest(BaseModel):
    reason: str = "operator"


class EmergencyStopRequest(BaseModel):
    reason: str = "operator emergency stop"


@router.get("")
def list_engines() -> dict[str, Any]:
    """Every registered engine with its durable and live state."""

    return supervisor.status()


@router.get("/accounts/{account_id}")
def engine_for_account(account_id: str) -> dict[str, Any]:
    service = EngineService()
    engine = service.for_account(account_id)
    if engine is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "ENGINE_NOT_REGISTERED",
                "message": "no engine is registered for this account",
            },
        )
    engine["thread_alive"] = supervisor.live(engine["engine_id"])
    return engine


@router.get("/{engine_id}")
def read_engine(engine_id: str) -> dict[str, Any]:
    try:
        engine = EngineService().get(engine_id)
    except EngineStateError as exc:
        raise _http(exc) from exc
    engine["thread_alive"] = supervisor.live(engine_id)
    return engine


@router.post("/{engine_id}/start")
def start_engine(engine_id: str, request: Request) -> dict[str, Any]:
    try:
        result = supervisor.start_engine(engine_id)
    except (SupervisorError, EngineStateError, EngineTransitionError) as exc:
        raise _http(exc) from exc
    logger.info(
        "Engine start requested",
        extra={"event": "engine_start_requested", "engine": engine_id, "actor": _actor(request)},
    )
    return result


@router.post("/{engine_id}/pause")
def pause_engine(engine_id: str, request: Request) -> dict[str, Any]:
    try:
        return supervisor.pause_engine(engine_id, reason=f"operator {_actor(request)}")
    except (SupervisorError, EngineStateError, EngineTransitionError) as exc:
        raise _http(exc) from exc


@router.post("/{engine_id}/resume")
def resume_engine(engine_id: str, request: Request) -> dict[str, Any]:
    try:
        return supervisor.resume_engine(engine_id)
    except (SupervisorError, EngineStateError, EngineTransitionError) as exc:
        raise _http(exc) from exc


@router.post("/{engine_id}/stop")
def stop_engine(
    engine_id: str, request: Request, payload: StopRequest | None = None
) -> dict[str, Any]:
    reason = (payload.reason if payload else "") or f"operator {_actor(request)}"
    try:
        return supervisor.stop_engine(engine_id, reason=reason)
    except (SupervisorError, EngineStateError, EngineTransitionError) as exc:
        raise _http(exc) from exc


@router.post("/{engine_id}/restart")
def restart_engine(engine_id: str, request: Request) -> dict[str, Any]:
    try:
        return supervisor.restart_engine(engine_id)
    except (SupervisorError, EngineStateError, EngineTransitionError) as exc:
        raise _http(exc) from exc


@router.post("/{engine_id}/reconcile")
def reconcile_engine(engine_id: str, request: Request) -> dict[str, Any]:
    try:
        return supervisor.reconcile_engine(engine_id)
    except (SupervisorError, EngineStateError, EngineTransitionError) as exc:
        raise _http(exc) from exc


@router.get("/{engine_id}/universe")
def engine_universe(engine_id: str) -> dict[str, Any]:
    """The engine's latest market-universe scan (AUTOMATIC mode).

    Returns the live scan the running engine last produced: which instruments are
    available, eligible, monitored, holding opportunities, blocked, and holding
    positions. In MANUAL mode, or when the engine is not running here, there is
    no automatic universe to report and ``available`` is false with a reason.
    """

    try:
        EngineService().get(engine_id)
    except EngineStateError as exc:
        raise _http(exc) from exc
    report = supervisor.universe_report(engine_id)
    return {
        "engine_id": engine_id,
        "available": report is not None,
        "universe": report,
        "note": (
            None
            if report is not None
            else (
                "No automatic universe: the engine is stopped, or its market "
                "selection mode is MANUAL."
            )
        ),
    }


@router.post("/emergency-stop")
def emergency_stop(payload: EmergencyStopRequest | None = None) -> dict[str, Any]:
    """Halt the durable kill switch and stop every engine."""

    reason = (payload.reason if payload else "") or "operator emergency stop"
    result = supervisor.emergency_stop(reason)
    logger.warning(
        "Emergency stop engaged",
        extra={"event": "engine_emergency_stop", "stopped": result["stopped"]},
    )
    return result


class BulkRequest(BaseModel):
    """One control action applied to many engines.

    ``account_ids`` narrows the set; omitting it means every registered engine.
    The action is attempted *per engine* and each outcome is reported on its own:
    one account's refusal must not stop the others, and a bulk start is not a
    new authority — every engine still passes the supervisor's own gates
    (execution mode, registered strategy, credential and environment checks).
    """

    action: Literal["start", "pause", "resume", "stop", "restart", "reconcile"]
    account_ids: list[str] | None = None
    reason: str = "operator bulk action"


#: The supervisor method behind each bulk action, resolved on the call rather
#: than at import time, so a patched supervisor (tests, drills) is the one used.
_BULK_METHODS = {
    "start": "start_engine",
    "pause": "pause_engine",
    "resume": "resume_engine",
    "stop": "stop_engine",
    "restart": "restart_engine",
    "reconcile": "reconcile_engine",
}


@router.post("/bulk")
def bulk_control(payload: BulkRequest, request: Request) -> dict[str, Any]:
    """Apply one control action to many engines, one outcome per engine."""

    method = getattr(supervisor, _BULK_METHODS[payload.action])
    reason = (payload.reason or "").strip() or f"operator bulk {payload.action}"
    wanted = {str(item) for item in (payload.account_ids or []) if str(item).strip()}
    engines = list((supervisor.status() or {}).get("engines") or [])
    targets = [
        engine
        for engine in engines
        if not wanted or str(engine.get("account_id")) in wanted
    ]

    accepted: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    for engine in targets:
        engine_id = str(engine.get("engine_id"))
        label = (engine.get("account") or {}).get("name") or engine_id
        try:
            if payload.action in ("pause", "stop"):
                result = method(engine_id, reason=reason)
            else:
                result = method(engine_id)
        except (SupervisorError, EngineStateError, EngineTransitionError) as exc:
            refused.append(
                {
                    "engine_id": engine_id,
                    "account": label,
                    "code": getattr(exc, "code", "ENGINE_CONTROL_ERROR"),
                    "message": str(exc),
                }
            )
            continue
        accepted.append(
            {
                "engine_id": engine_id,
                "account": label,
                "state": (result or {}).get("state") if isinstance(result, dict) else None,
            }
        )

    logger.info(
        "Bulk engine control",
        extra={
            "event": "engine_bulk_control",
            "action": payload.action,
            "accepted": len(accepted),
            "refused": len(refused),
            "actor": _actor(request),
        },
    )
    return {
        "action": payload.action,
        "requested": len(targets),
        "accepted": accepted,
        "refused": refused,
        "scope": sorted(wanted) if wanted else "every registered engine",
        "note": (
            "Each engine was attempted independently: a refusal names its own "
            "reason and never stops the others. None of these actions closes a "
            "broker position."
        ),
    }
