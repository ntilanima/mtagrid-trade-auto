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
from typing import Any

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
