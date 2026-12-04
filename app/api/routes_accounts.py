"""Account registry API.

Route names avoid the forbidden ``orders``/``execute``/``execution``/``live``/
``funding`` segments, so the safety middleware never has to be relaxed for an
account feature.

Everything here is a *registry* operation.  No route opens a broker session,
reads a balance, or sends an order: connection verification says exactly what
it did (M1 verifies the stored secret only) and live authorisation records a
request that this deployment cannot activate.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.accounts import (
    BROKER_TYPES,
    ENVIRONMENTS,
    EXECUTION_MODES,
    AccountError,
    AccountService,
)
from app.config import settings
from app.credentials import CREDENTIAL_FIELDS

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


def _actor(request: Request) -> str:
    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


def _http(exc: AccountError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={
            "code": exc.code,
            "message": str(exc),
            "errors": exc.errors,
        },
    )


class AccountCreate(BaseModel):
    name: str
    broker: str
    environment: str
    currency: str = "USD"
    account_number: str = ""
    leverage: float = 0.0
    execution_mode: str = "disabled"
    strategy_key: str = "ema_trend"
    risk_profile: str = "default"
    symbols: list[str] | None = None
    timeframes: list[str] | None = None
    broker_connection_id: str | None = None
    is_enabled: bool = True
    settings: dict[str, Any] = Field(default_factory=dict)


class AccountUpdate(BaseModel):
    name: str | None = None
    account_number: str | None = None
    currency: str | None = None
    leverage: float | None = None
    strategy_key: str | None = None
    risk_profile: str | None = None
    symbols: list[str] | None = None
    timeframes: list[str] | None = None
    execution_mode: str | None = None
    is_enabled: bool | None = None
    settings: dict[str, Any] | None = None


class CredentialWrite(BaseModel):
    credentials: dict[str, str]
    acknowledge_live: bool = False


class AuthorisationRequest(BaseModel):
    acknowledgement: str = Field(default="")


class EngineRegistration(BaseModel):
    config: dict[str, Any] | None = None


@router.get("/options")
def account_options() -> dict:
    """Vocabulary for the account form, straight from the enforcing layer."""

    return {
        "brokers": list(BROKER_TYPES),
        "environments": list(ENVIRONMENTS),
        "execution_modes": list(EXECUTION_MODES),
        "credential_fields": {key: list(value) for key, value in CREDENTIAL_FIELDS.items()},
        "default_symbols": settings.symbol_list,
        "default_timeframes": settings.timeframe_list,
        "credential_storage_configured": settings.credential_key_configured,
        "live_trading_permitted_by_deployment": bool(settings.live_trading_enabled),
        "owner_scope": settings.owner_scope,
        "note": (
            "A demo account cannot run a live execution mode and vice versa. Live "
            "authorisation is a separate workflow and cannot be activated while "
            "LIVE_TRADING_ENABLED is false."
        ),
    }


@router.get("/engines")
def list_engines() -> dict:
    """Registered engines (registration only; supervision arrives in M4)."""

    service = AccountService()
    engines = service.list_engines()
    return {
        "count": len(engines),
        "engines": engines,
        "note": "Registration only. Starting and stopping engines arrives in M4.",
    }


@router.get("")
def list_accounts() -> dict:
    service = AccountService()
    accounts = service.list_accounts()
    return {
        "count": len(accounts),
        "accounts": accounts,
        "summary": service.summary(),
        "credential_storage_configured": settings.credential_key_configured,
    }


@router.post("", status_code=201)
def create_account(payload: AccountCreate, request: Request) -> dict:
    service = AccountService()
    try:
        return service.create_account(
            payload.model_dump(exclude_none=True), actor=_actor(request)
        )
    except AccountError as exc:
        logger.warning(
            "Account creation refused",
            extra={"event": "account_create_refused", "code": exc.code},
        )
        raise _http(exc) from exc


@router.get("/{account_id}")
def read_account(account_id: str) -> dict:
    service = AccountService()
    try:
        return service.get_account(account_id)
    except AccountError as exc:
        raise _http(exc) from exc


@router.patch("/{account_id}")
def update_account(account_id: str, payload: AccountUpdate, request: Request) -> dict:
    service = AccountService()
    patch = payload.model_dump(exclude_unset=True, exclude_none=True)
    try:
        return service.update_account(account_id, patch, actor=_actor(request))
    except AccountError as exc:
        raise _http(exc) from exc


@router.delete("/{account_id}")
def retire_account(
    account_id: str, request: Request, confirm: str = ""
) -> dict:
    """Retire an account.  Its positions are left untouched by design."""

    service = AccountService()
    try:
        return service.delete_account(
            account_id, confirm=confirm, actor=_actor(request)
        )
    except AccountError as exc:
        raise _http(exc) from exc


@router.put("/{account_id}/credentials")
def write_credentials(
    account_id: str, payload: CredentialWrite, request: Request
) -> dict:
    """Store secrets encrypted.  The response contains no secret value."""

    service = AccountService()
    try:
        return service.set_credentials(
            account_id,
            payload.credentials,
            actor=_actor(request),
            acknowledge_live=payload.acknowledge_live,
        )
    except AccountError as exc:
        raise _http(exc) from exc


@router.delete("/{account_id}/credentials")
def remove_credentials(account_id: str, request: Request) -> dict:
    service = AccountService()
    try:
        return service.delete_credentials(account_id, actor=_actor(request))
    except AccountError as exc:
        raise _http(exc) from exc


@router.post("/{account_id}/verification")
def verify_account(account_id: str, request: Request) -> dict:
    """Check what can be checked, and state what was not.

    In M1 that is the stored secret (present, decryptable) — no broker session
    is opened, so the account is never reported as *verified*.
    """

    service = AccountService()
    try:
        return service.verify_connection(account_id, actor=_actor(request))
    except AccountError as exc:
        raise _http(exc) from exc


@router.post("/{account_id}/authorisation", status_code=202)
def request_live_authorisation(
    account_id: str, payload: AuthorisationRequest, request: Request, response: Response
) -> dict:
    """Record a per-account live-authorisation request.

    Returns ``202 Accepted`` when the request is recorded but activation is
    refused by the deployment, and ``200`` only in a deployment that permits
    live trading (not this one).
    """

    service = AccountService()
    try:
        result = service.request_live_authorisation(
            account_id,
            acknowledgement=payload.acknowledgement,
            actor=_actor(request),
        )
    except AccountError as exc:
        raise _http(exc) from exc
    if result.get("activated"):
        response.status_code = 200
    return result


@router.delete("/{account_id}/authorisation")
def revoke_live_authorisation(account_id: str, request: Request) -> dict:
    service = AccountService()
    try:
        return service.revoke_live_authorisation(account_id, actor=_actor(request))
    except AccountError as exc:
        raise _http(exc) from exc


@router.post("/{account_id}/engine", status_code=201)
def register_engine(
    account_id: str,
    request: Request,
    response: Response,
    payload: EngineRegistration = Body(default=EngineRegistration()),
) -> dict:
    """Register the account's single engine (idempotent)."""

    service = AccountService()
    try:
        result = service.register_engine(
            account_id, actor=_actor(request), config=payload.config
        )
    except AccountError as exc:
        raise _http(exc) from exc
    if not result.get("created"):
        response.status_code = 200
    return result


@router.get("/{account_id}/engine")
def read_engine(account_id: str) -> dict:
    service = AccountService()
    try:
        engine = service.get_engine(account_id)
    except AccountError as exc:
        raise _http(exc) from exc
    if engine is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "ENGINE_NOT_REGISTERED",
                "message": "no engine is registered for this account",
            },
        )
    return engine
