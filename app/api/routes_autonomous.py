"""Autonomous trading service control surface.

These endpoints let the operator enable and disable autonomous trading per
account and inspect the persistent service that keeps enabled accounts running.

None of these endpoints creates an order, sets a side or a volume.  They only
change the durable intent (``desired_state``) of an account's engine and ask the
supervisor to start or stop the worker that honours it.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.autonomous.service import autonomous_service
from app.engines.service import EngineService
from app.engines.state import EngineStateError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/autonomous", tags=["autonomous"])


def _actor(request: Request) -> str:
    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


@router.get("")
def autonomous_status() -> dict[str, Any]:
    """The autonomous service status: whether it is running and per-engine state."""
    return autonomous_service.status()


@router.post("/reconcile")
def autonomous_reconcile(request: Request) -> dict[str, Any]:
    """Reconcile persisted intent with actual worker state.

    Starts every enabled account whose engine is not already running. Idempotent
    and safe to call on demand; used after a restart or when the operator
    suspects an engine is not where it should be.
    """
    logger.info(
        "Autonomous reconcile requested",
        extra={"event": "autonomous_reconcile_requested", "actor": _actor(request)},
    )
    return autonomous_service.reconcile()


@router.post("/accounts/{account_id}/enable")
def enable_autonomous(account_id: str, request: Request) -> dict[str, Any]:
    """Enable autonomous trading for one account and start its engine.

    Sets ``desired_state = RUNNING`` on the account's engine record and starts
    the supervised worker if it is not already live.  Persists across restarts.
    """
    logger.info(
        "Autonomous trading enabled for account",
        extra={
            "event": "autonomous_account_enabled",
            "account": account_id,
            "actor": _actor(request),
        },
    )
    try:
        return autonomous_service.enable_account(account_id)
    except EngineStateError as exc:
        raise HTTPException(
            status_code=404, detail={"code": exc.code, "message": str(exc)}
        ) from exc


@router.post("/accounts/{account_id}/disable")
def disable_autonomous(account_id: str, request: Request) -> dict[str, Any]:
    """Disable autonomous trading for one account and stop its engine.

    Sets ``desired_state = STOPPED`` on the account's engine record and stops
    the supervised worker if it is running.  Open positions are left untouched.
    """
    logger.info(
        "Autonomous trading disabled for account",
        extra={
            "event": "autonomous_account_disabled",
            "account": account_id,
            "actor": _actor(request),
        },
    )
    try:
        return autonomous_service.disable_account(account_id)
    except EngineStateError as exc:
        raise HTTPException(
            status_code=404, detail={"code": exc.code, "message": str(exc)}
        ) from exc
