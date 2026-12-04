"""Per-account risk state, exposure and the account halt scope.

M5 makes the money limits *per account*.  This router exposes what the engine is
measuring and gives an operator the two controls that go with it:

* ``GET  /api/accounts/{id}/risk-state`` — the trading day (opening balance, equity
  high-water, realised P&L, streak), the policies that have fired, and the halt
  scopes;
* ``GET  /api/accounts/{id}/exposure`` — open notional by symbol and currency leg,
  against the configured caps, read from the account's own broker session;
* ``POST /api/accounts/{id}/risk-halt`` — halt *this* account (not the platform) and
  pause its engine;
* ``POST /api/accounts/{id}/risk-release`` — release that halt and clear today's
  policy flags, with the account name as the confirmation.

Nothing here creates, sizes or sends an order, and no path uses a forbidden
segment, so the safety middleware stays untouched.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.accounts import AccountError, AccountService
from app.execution.control import DatabaseExecutionControl, GLOBAL_SCOPE
from app.risk.account_state import AccountDailyStateService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/accounts", tags=["risk"])


class HaltRequest(BaseModel):
    reason: str = Field(default="operator risk halt", max_length=200)


class ReleaseRequest(BaseModel):
    confirmation: str = Field(min_length=1, max_length=200)


def _account(account_id: str) -> dict:
    try:
        return AccountService().get_account(account_id)
    except AccountError as exc:
        status = 404 if getattr(exc, "code", "") in ("ACCOUNT_NOT_FOUND",) else 400
        raise HTTPException(
            status_code=status, detail={"code": exc.code, "message": str(exc)}
        ) from exc


def _control_view(account_id: str) -> dict[str, Any]:
    control = DatabaseExecutionControl()
    scope = f"account:{account_id}"
    try:
        global_record = control.load(GLOBAL_SCOPE).to_dict()
    except Exception:  # noqa: BLE001 - report an unreadable switch honestly
        global_record = {"halted": True, "halt_reason": "CONTROL_STATE_UNAVAILABLE"}
    try:
        account_record = control.load(scope).to_dict()
    except Exception:  # noqa: BLE001
        account_record = {"halted": True, "halt_reason": "CONTROL_STATE_UNAVAILABLE"}
    return {
        "account_scope": scope,
        "account": account_record,
        "global": global_record,
        "blocked": bool(global_record.get("halted") or account_record.get("halted")),
    }



@router.get("/{account_id}/risk-state")
def risk_state(account_id: str) -> dict[str, Any]:
    """What the engine knows about this account's trading day."""

    account = _account(account_id)
    state = AccountDailyStateService()
    today = state.read(account_id)
    from app.engines.service import EngineService

    engine = EngineService().for_account(account_id)
    return {
        "account_id": account_id,
        "name": account["name"],
        "currency": account.get("currency"),
        "execution_mode": account.get("execution_mode"),
        "environment": account.get("environment"),
        "trading_day": today,
        "policies": {} if today is None else today.get("policy_state", {}),
        "history": state.history(account_id, days=14),
        "control": _control_view(account_id),
        "engine": None
        if engine is None
        else {
            "engine_id": engine["engine_id"],
            "state": engine["state"],
            "desired_state": engine["desired_state"],
            "pause_reason": engine["pause_reason"],
            "last_error": engine["last_error"],
            "reconcile_status": engine["reconcile_status"],
        },
        "note": (
            "Opening balance and the equity high-water mark are captured by the "
            "engine; realised P&L is the broker's own deal history. Without a "
            "running engine the trading day may not exist yet."
        ),
    }


@router.get("/{account_id}/exposure")
def exposure(account_id: str) -> dict[str, Any]:
    """Open notional by symbol and currency leg, against the configured caps."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable
    from app.config import settings
    from app.market_data.instruments import get_instrument
    from app.risk.exposure import compute_exposure

    account = _account(account_id)
    try:
        snapshot = AccountSessionService().snapshot(account_id)
    except (AccountError, SessionUnavailable) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "SESSION_UNAVAILABLE", "message": str(exc)},
        ) from exc

    class _Spec:
        #: The application instrument table publishes a pip size but not a
        #: contract size; 100,000 units per lot is the documented convention for
        #: the supported FX pairs.  A broker-specific contract size arrives with
        #: the adapter, not with this read-only view.
        contract_size = 100_000.0

    def resolver(symbol: str):
        try:
            get_instrument(symbol)
        except (KeyError, ValueError):
            # Not in the application table: unmeasured, never guessed.
            return None
        return _Spec()

    equity = float(snapshot.get("equity") or snapshot.get("balance") or 0.0)
    currency = str(snapshot.get("currency") or account.get("currency") or "USD")
    report = compute_exposure(
        snapshot.get("positions") or [],
        resolver=resolver,
        equity=equity,
        currency=currency,
        config=settings,
    )
    return {
        "account_id": account_id,
        "name": account["name"],
        "captured_at": snapshot.get("captured_at"),
        "exposure": report.to_dict(),
        "limits": report.limits(settings),
        "spec_source": (
            "application instrument table: pip size and a 100,000 unit contract "
            "size; a symbol outside that table is reported as unmeasured"
        ),
        "unmeasured": report.unknown,
    }


@router.post("/{account_id}/risk-halt")
def risk_halt(account_id: str, payload: HaltRequest | None = None) -> dict[str, Any]:
    """Halt this account's orders and pause its engine. Positions are untouched."""

    account = _account(account_id)
    reason = (payload.reason if payload else "") or "operator risk halt"
    record = DatabaseExecutionControl().halt(f"account:{account_id}", reason)

    paused = False
    from app.engines.supervisor import SupervisorError, supervisor

    engine = supervisor.service.for_account(account_id)
    if engine is not None and supervisor.live(engine["engine_id"]):
        try:
            supervisor.pause_engine(engine["engine_id"], reason=f"risk halt: {reason}")
            paused = True
        except SupervisorError as exc:
            logger.warning(
                "Account halt could not pause the engine",
                extra={
                    "event": "risk_halt_pause_refused",
                    "account": account_id,
                    "code": exc.code,
                },
            )
    logger.warning(
        "Account risk halt engaged",
        extra={"event": "account_risk_halt", "account": account_id, "reason": reason},
    )
    return {
        "account_id": account_id,
        "name": account["name"],
        "halted": record.halted,
        "reason": record.halt_reason,
        "engine_paused": paused,
        "control": _control_view(account_id),
        "note": (
            "The account's orders are now refused, including through a restarted "
            "engine. Positions stay with the broker; closing them remains an "
            "explicit action elsewhere."
        ),
    }


@router.post("/{account_id}/risk-release")
def risk_release(account_id: str, payload: ReleaseRequest) -> dict[str, Any]:
    """Release the account halt and clear today's policy flags."""

    account = _account(account_id)
    if payload.confirmation.strip() != account["name"]:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CONFIRMATION_MISMATCH",
                "message": (
                    f"type the account name (\"{account['name']}\") to release the halt"
                ),
            },
        )
    control = DatabaseExecutionControl()
    record = control.release(f"account:{account_id}")
    cleared = AccountDailyStateService().clear_policy(account_id)
    logger.warning(
        "Account risk halt released",
        extra={"event": "account_risk_release", "account": account_id},
    )
    return {
        "account_id": account_id,
        "name": account["name"],
        "halted": record.halted,
        "control": _control_view(account_id),
        "policies": {} if cleared is None else cleared.get("policy_state", {}),
        "note": (
            "The halt is released and today's policy flags are cleared. If the loss "
            "that triggered the policy still stands, the engine will pause again on "
            "its next tick: the limits are re-checked, not remembered away."
        ),
    }

