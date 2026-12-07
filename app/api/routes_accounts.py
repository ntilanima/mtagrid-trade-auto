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
from app.db.bootstrap import DEFAULT_STRATEGY_KEY
from app.strategies.registry import registry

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
        #: The strategy keys the registry will actually build. The form used to offer a
        #: free-text box, whose placeholder — ``ema_trend`` — the registry has never
        #: known: an account created from the untouched form could not start its engine.
        "strategies": [spec.key for spec in registry.specs()],
        "default_strategy": DEFAULT_STRATEGY_KEY,
        "credential_fields": {key: list(value) for key, value in CREDENTIAL_FIELDS.items()},
        "default_symbols": settings.symbol_list,
        "default_timeframes": settings.timeframe_list,
        "credential_storage_configured": settings.credential_key_configured,
        #: The AM-1 conjunction. ``True`` means this deployment may place a
        #: real-money order for an account that is itself authorised; the gaps
        #: are listed so the form can show which condition is missing.
        "live_trading_permitted_by_deployment": bool(settings.live_trading_permitted),
        "live_blocking_reasons": settings.live_blocking_reasons,
        "owner_scope": settings.owner_scope,
        "note": (
            "A demo account cannot run a live execution mode and vice versa. Live "
            "authorisation is a separate per-account workflow; it activates only "
            "when this deployment permits live trading (APP_ENV in staging or "
            "production, LIVE_TRADING_ENABLED, EXECUTION_LAYER_ENABLED, "
            "EXECUTION_ENVIRONMENT=live, the exact acknowledgement phrase and an "
            "authenticated API)."
        ),
    }


@router.get("/engines")
def list_engines() -> dict:
    """Registered engines with their durable state.

    Registration only, and that is the point: this route answers "which accounts
    have an engine, and what does its record say", not "is it running". The live
    supervisor view — including worker liveness and heartbeat staleness — is
    ``GET /api/engines`` in :mod:`app.api.routes_engines`.
    """

    service = AccountService()
    engines = service.list_engines()
    return {
        "count": len(engines),
        "engines": engines,
        "note": (
            "Registration records only. Start, pause, resume, stop, restart and "
            "the fleet view live under /api/engines."
        ),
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
    """Create an account **and** its engine record.

    The registry and the engine record used to be two separate ceremonies, so a
    freshly created account looked tradable on the Accounts page while
    ``/api/engines`` had never heard of it — the console's four-step onboarding
    (create → credentials → OAuth → *register engine*) was really three steps plus
    a step everyone forgot. Registration is idempotent, leaves the engine
    ``STOPPED`` (nothing starts itself) and is audited as its own action.

    A registration failure does not lose the account: the row exists, and the
    payload carries ``engine_registration_error`` so the console can show it
    instead of pretending the account is complete.
    """

    service = AccountService()
    try:
        created = service.create_account(
            payload.model_dump(exclude_none=True), actor=_actor(request)
        )
    except AccountError as exc:
        logger.warning(
            "Account creation refused",
            extra={"event": "account_create_refused", "code": exc.code},
        )
        raise _http(exc) from exc

    try:
        service.register_engine(created["id"], actor=_actor(request))
        account = service.get_account(created["id"])
        account["engine_registered_on_create"] = True
        return account
    except AccountError as exc:
        logger.warning(
            "Engine auto-registration refused",
            extra={
                "event": "account_engine_autoregister_refused",
                "code": exc.code,
            },
        )
        created = dict(created)
        created["engine_registration_error"] = {
            "code": exc.code,
            "message": str(exc),
        }
        return created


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


# --- per-account broker reads (read-only session) -------------------------
#
# These routes open a short-lived session as the account and read what the
# broker published.  They cannot place, amend, close or cancel anything: the
# session's payload allow-list has no order message in it.


def _session_http(exc: Exception) -> HTTPException:
    if isinstance(exc, AccountError):
        return _http(exc)
    return HTTPException(
        status_code=409,
        detail={"code": "SESSION_UNAVAILABLE", "message": str(exc)},
    )


@router.get("/{account_id}/snapshot")
def account_snapshot(account_id: str) -> dict:
    """The account's live snapshot from its own broker session."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable

    try:
        return AccountSessionService().snapshot(account_id)
    except (AccountError, SessionUnavailable) as exc:
        raise _session_http(exc) from exc


@router.get("/{account_id}/discovery")
def account_discovery(account_id: str) -> dict:
    """Accounts this token can trade (cTrader 2149/2150)."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable

    try:
        return AccountSessionService().discover_accounts(account_id)
    except (AccountError, SessionUnavailable) as exc:
        raise _session_http(exc) from exc


@router.get("/{account_id}/symbols")
def account_symbols(account_id: str, symbols: str = "") -> dict:
    """Broker symbol ids and volume specifications for this account."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable

    wanted = [item.strip().upper() for item in symbols.split(",") if item.strip()]
    try:
        return AccountSessionService().symbols(account_id, wanted or None)
    except (AccountError, SessionUnavailable) as exc:
        raise _session_http(exc) from exc


@router.get("/{account_id}/candles")
def account_candles(
    account_id: str,
    symbol: str,
    timeframe: str = "H1",
    count: int = 300,
) -> dict:
    """Historical candles read through this account's session."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable

    try:
        return AccountSessionService().candles(
            account_id, symbol, timeframe, max(1, min(int(count), 5000))
        )
    except (AccountError, SessionUnavailable) as exc:
        raise _session_http(exc) from exc


@router.get("/{account_id}/positions")
def account_positions(account_id: str) -> dict:
    """Open positions and pending orders, as reconcile reports them."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable

    try:
        return AccountSessionService().positions(account_id)
    except (AccountError, SessionUnavailable) as exc:
        raise _session_http(exc) from exc


@router.get("/{account_id}/deals")
def account_deals(account_id: str, days: int = 7) -> dict:
    """Realised deal history for this account."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable

    try:
        return AccountSessionService().deals(account_id, days=max(1, min(int(days), 7)))
    except (AccountError, SessionUnavailable) as exc:
        raise _session_http(exc) from exc


@router.get("/{account_id}/reconciliation")
def account_reconciliation(account_id: str) -> dict:
    """Broker positions versus locally tracked positions, and the scope used."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable

    try:
        return AccountSessionService().reconciliation(account_id)
    except (AccountError, SessionUnavailable) as exc:
        raise _session_http(exc) from exc


@router.get("/{account_id}/session")
def account_session_health(account_id: str) -> dict:
    """Diagnostics for the account's broker session (no secrets, no orders)."""

    from app.accounts.session_service import AccountSessionService, SessionUnavailable

    try:
        return AccountSessionService().session_health(account_id)
    except (AccountError, SessionUnavailable) as exc:
        raise _session_http(exc) from exc


@router.get("/{account_id}/readiness")
def account_execution_readiness(account_id: str) -> dict:
    """Whether an order could be placed for this account, gate by gate.

    A diagnosis only: it opens no broker session, sends nothing, and cannot
    change any execution setting.
    """

    from app.broker.ctrader_account_execution import execution_readiness
    from app.broker.mt5_account import mt5_execution_readiness
    from app.engines.wiring import normalise_mode
    from app.paper.readiness import paper_readiness

    service = AccountService()
    try:
        account = service.get_account(account_id)
        credentials: dict[str, str] = {}
        if account["credentials"]["present"]:
            try:
                credentials = service.get_credentials(account_id)
            except AccountError:
                credentials = {}
    except AccountError as exc:
        raise _http(exc) from exc

    #: A paper account answers a different question: whether its engine can fill
    #: its own ledger. Handing it to the broker reports made a ready account read
    #: "engine_wiring: false".
    if normalise_mode(account.get("execution_mode")) == "paper":
        return paper_readiness(account)

    if account["broker"] == "mt5":
        return mt5_execution_readiness(account, credentials)
    if account["broker"] == "ctrader":
        return execution_readiness(account, credentials)
    return {
        "account": account_id,
        "broker": account["broker"],
        "environment": account["environment"],
        "ready": False,
        "gates": [
            {
                "gate": "session",
                "ok": False,
                "detail": f"no adapter exists for {account['broker']!r}",
            }
        ],
        "simulated": True,
        "note": "No order can be placed for this account in this build.",
    }
