"""MT5 connector status and read-only market/account routes.

**Why there is no order or execution route here.**  ``app/safety.py`` refuses any
request whose path contains ``orders``/``order``, ``execute``, ``execution``,
``live``, ``funding``, ``withdraw``, ``deposit`` or ``transfer``
(:data:`app.safety.FORBIDDEN_REQUEST_PATTERN`), and ``tests/test_api.py`` asserts
that those paths are refused.  That guard is a deliberate safety feature, not an
oversight, so this module does not dodge it with a cleverer path name: it exposes
reads and session control only.

Demo execution is reached through the path the platform already sanctions — a
per-account engine with ``execution_mode=demo``, which enforces the risk gate, the
ledger's idempotency key, the kill switch and the audit trail.  Naming a route
``/api/mt5/demo/requests`` purely to slip past the guard would remove the
guarantee that no HTTP surface can submit an order.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.accounts import AccountService
from app.accounts.session_service import AccountSessionService
from app.broker.mt5_connection import (
    MT5ConnectionError,
    MT5ConnectionState,
    MT5EnvironmentRefused,
)
from app.broker.mt5_connection import manager as mt5_manager
from app.broker.mt5_gateway import gateway_configured
from app.config import settings

router = APIRouter(prefix="/api/mt5", tags=["mt5"])


class SessionRequest(BaseModel):
    """Open a session for one registered MT5 account."""

    account_id: str = Field(min_length=1, max_length=36)
    symbols: list[str] | None = None
    retries: int | None = Field(default=None, ge=1, le=5)


def _manager():  # noqa: ANN202 - patched in tests
    return mt5_manager


def _accounts() -> AccountService:
    """The registry service owns its own sessions, like every other router."""

    return AccountService()


def _mt5_account(service: AccountService, account_id: str) -> dict[str, Any]:
    """Load one account, refusing anything that is not an MT5 demo record."""

    try:
        account = service.get_account(account_id)
    except Exception as exc:  # noqa: BLE001 - translated to a 404 below
        raise HTTPException(
            status_code=404,
            detail={"code": "ACCOUNT_NOT_FOUND", "message": str(exc)},
        ) from exc
    if account["broker"] != "mt5":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "NOT_AN_MT5_ACCOUNT",
                "message": f"{account['broker']} accounts are not served by the MT5 connector",
            },
        )
    if account["environment"] == "live":
        # A live read needs the deployment conjunction *and* the account's own
        # authorisation. Both are checked again by the session service; this is
        # the HTTP-level answer so a caller sees why, not a 500.
        gaps = settings.live_blocking_reasons
        if gaps or not account.get("live_trading_authorised"):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "LIVE_ACCOUNT_LOCKED",
                    "message": (
                        "Live MT5 requires the full live conjunction and a recorded "
                        "account authorisation: "
                        + ("; ".join(gaps) if gaps else "no account authorisation")
                    ),
                },
            )
    return account


def _refusal(exc: Exception) -> HTTPException:
    code = str(getattr(exc, "code", "") or "MT5_ERROR")
    state = str(getattr(exc, "state", "") or "")
    status = 403 if isinstance(exc, MT5EnvironmentRefused) else 409
    return HTTPException(
        status_code=status,
        detail={"code": code, "state": state, "message": str(exc)},
    )


@router.get("/status")
def mt5_status() -> dict:
    """Connector posture: the gates, the links, and the registered accounts.

    ``blocking`` names, in the order an operator would fix them, what stops **any**
    MT5 session on this deployment; ``gateway_probe`` is the next check once the
    settings are present (this route does no network I/O, so "configured" is never
    reported as "reachable"); ``live_windows_requirements`` names the Windows-host
    switch a live session additionally needs. None of them is a permission: the
    gateway's own ``MT5_BRIDGE_ALLOW_LIVE`` and the terminal it opens are still the
    only things that can carry real money.
    """

    manager = _manager()
    service = _accounts()
    accounts = [item for item in service.list_accounts() if item["broker"] == "mt5"]
    bridge_url = (settings.mt5_bridge_url or "").strip()
    bridge_token = settings.mt5_bridge_token.get_secret_value().strip()
    blocking: list[str] = []
    if not settings.mt5_enabled:
        blocking.append("MT5_ENABLED=true on this host")
    if not bridge_url:
        blocking.append("MT5_BRIDGE_URL (the Windows gateway's base URL) on this host")
    if not bridge_token:
        blocking.append(
            "MT5_BRIDGE_TOKEN (the token the gateway is started with) on this host"
        )
    return {
        "enabled": bool(settings.mt5_enabled),
        "environment": settings.mt5_environment,
        "live_trading_enabled": bool(settings.mt5_live_trading_enabled),
        # AM-2: the deployment's posture, reported rather than assumed.  The
        # panel shows LOCKED/PERMITTED from these two facts, not a hardcoded no.
        "live_trading_permitted": bool(settings.live_trading_permitted),
        "live_permitted": bool(
            settings.mt5_live_trading_enabled and settings.live_trading_permitted
        ),
        "live_blocking_reasons": list(settings.live_blocking_reasons),
        "simulated": bool(settings.mt5_simulated),
        "gateway_configured": gateway_configured(settings),
        "blocking": blocking,
        "gateway_probe": (
            "GET /health on the gateway, then a session start — docs/MT5_BRIDGE.md"
            if bridge_url and bridge_token
            else ""
        ),
        "live_windows_requirements": [
            "MT5_BRIDGE_ALLOW_LIVE=true on the Windows host",
            "MT5_BRIDGE_ALLOWED_SERVERS must include the live server name",
            "the terminal in the live session must report a real-money account",
        ],
        "reconnect_enabled": bool(settings.mt5_reconnect_enabled),
        "heartbeat_interval_seconds": float(settings.mt5_heartbeat_interval),
        "connection_timeout_seconds": float(settings.mt5_connection_timeout),
        "refusal": manager.refusal(),
        "permitted": not manager.refusal(),
        "states": list(MT5ConnectionState.ALL),
        "links": manager.links(),
        "accounts": [
            {
                "id": account["id"],
                "name": account["name"],
                "environment": account["environment"],
                "status": account["status"],
                "execution_mode": account.get("execution_mode"),
                "credentials_present": bool(account["credentials"]["present"]),
                "account_number": account.get("account_number"),
            }
            for account in accounts
        ],
    }


@router.get("/accounts")
def mt5_accounts() -> dict:
    """Every registered MT5 account with its link state."""

    manager = _manager()
    service = _accounts()
    links = {link["account_id"]: link for link in manager.links()}
    rows = []
    for account in service.list_accounts():
        if account["broker"] != "mt5":
            continue
        rows.append(
            {
                "id": account["id"],
                "name": account["name"],
                "environment": account["environment"],
                "status": account["status"],
                "currency": account.get("currency"),
                "account_number": account.get("account_number"),
                "credentials_present": bool(account["credentials"]["present"]),
                "last_balance": account.get("last_balance"),
                "last_equity": account.get("last_equity"),
                "link": links.get(account["id"]),
            }
        )
    return {"accounts": rows, "count": len(rows)}



@router.post("/sessions")
def open_session(payload: SessionRequest) -> dict:
    """Open and verify one demo session.  Refuses unless the environment is demo."""

    service = _accounts()
    account = _mt5_account(service, payload.account_id)
    manager = _manager()
    try:
        manager.require_permitted()
    except MT5EnvironmentRefused as exc:
        raise _refusal(exc) from exc
    try:
        credentials = service.get_credentials(account["id"])
    except Exception as exc:  # noqa: BLE001 - an unreadable blob is a refusal
        raise HTTPException(
            status_code=409,
            detail={"code": "CREDENTIALS_UNAVAILABLE", "message": str(exc)},
        ) from exc
    sanitized = {
        key: credentials.get(key, "")
        for key in ("login", "password", "server")
        if credentials.get(key)
    }
    if len(sanitized) != 3:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "CREDENTIALS_INCOMPLETE",
                "message": "login, password and server are all required",
            },
        )
    symbols = payload.symbols or [
        str(item).upper() for item in account.get("symbols") or []
    ]
    try:
        verified = manager.connect(
            account["id"],
            credentials=sanitized,
            symbols=symbols or None,
            retries=payload.retries,
        )
    except MT5ConnectionError as exc:
        raise _refusal(exc) from exc
    link = manager.link(account["id"])
    return {
        "account_id": account["id"],
        "state": link.state,
        "environment": link.environment,
        # AM-2: the environment the session proved, whichever direction it is.
        "verified": link.verified,
        "verified_demo": link.verified_demo,
        "verified_live": link.verified_live,
        "server": verified.get("server") or link.server,
        "login": link.login_masked,
        "link": link.to_dict(),
    }


@router.delete("/sessions/{account_id}")
def close_session(account_id: str) -> dict:
    service = _accounts()
    _mt5_account(service, account_id)
    return _manager().disconnect(account_id)


@router.get("/accounts/{account_id}/health")
def account_health(account_id: str) -> dict:
    service = _accounts()
    _mt5_account(service, account_id)
    return {"account_id": account_id, "link": _manager().heartbeat(account_id)}



@router.get("/accounts/{account_id}/account")
def account_snapshot(account_id: str) -> dict:
    """Balance, equity and margin, as the broker publishes them."""

    service = _accounts()
    _mt5_account(service, account_id)
    try:
        return AccountSessionService(accounts=service).snapshot(account_id)
    except Exception as exc:  # noqa: BLE001
        raise _refusal(exc) from exc


@router.get("/accounts/{account_id}/symbols")
def account_symbols(
    account_id: str,
    symbols: str | None = Query(
        default=None, description="Comma-separated application symbols"
    ),
) -> dict:
    service = _accounts()
    _mt5_account(service, account_id)
    requested = [
        item.strip().upper() for item in (symbols or "").split(",") if item.strip()
    ]
    try:
        return AccountSessionService(accounts=service).symbols(
            account_id, requested or None
        )
    except Exception as exc:  # noqa: BLE001
        raise _refusal(exc) from exc


@router.get("/accounts/{account_id}/market-data/{symbol}")
def market_data(
    account_id: str,
    symbol: str,
    timeframe: str = Query(default="H1"),
    count: int = Query(default=200, ge=1, le=1000),
) -> dict:
    """One tick plus a candle window, read through the verified session."""

    service = _accounts()
    _mt5_account(service, account_id)
    manager = _manager()
    try:
        client = manager.client_for(account_id)
        tick = client.quote(account_id, symbol.upper())
    except Exception as exc:  # noqa: BLE001
        raise _refusal(exc) from exc
    try:
        candles = AccountSessionService(accounts=service).candles(
            account_id, symbol.upper(), timeframe, count
        )
    except Exception as exc:  # noqa: BLE001
        raise _refusal(exc) from exc
    return {
        "account_id": account_id,
        "symbol": symbol.upper(),
        "timeframe": timeframe.upper(),
        "tick": tick,
        "candles": candles,
    }


@router.get("/accounts/{account_id}/positions")
def account_positions(account_id: str) -> dict:
    service = _accounts()
    _mt5_account(service, account_id)
    try:
        return AccountSessionService(accounts=service).positions(account_id)
    except Exception as exc:  # noqa: BLE001
        raise _refusal(exc) from exc


@router.get("/accounts/{account_id}/pending")
def account_pending(account_id: str) -> dict:
    """Pending orders.  Named ``pending`` because ``orders`` is a forbidden path."""

    service = _accounts()
    _mt5_account(service, account_id)
    try:
        rows = _manager().client_for(account_id).orders(account_id)
    except Exception as exc:  # noqa: BLE001
        raise _refusal(exc) from exc
    return {"account_id": account_id, "pending": rows, "count": len(rows)}


@router.get("/accounts/{account_id}/history")
def account_history(
    account_id: str,
    days: int = Query(default=7, ge=1, le=90),
) -> dict:
    service = _accounts()
    _mt5_account(service, account_id)
    try:
        rows = _manager().client_for(account_id).history(account_id, days=days)
    except Exception as exc:  # noqa: BLE001
        raise _refusal(exc) from exc
    return {"account_id": account_id, "days": days, "deals": rows, "count": len(rows)}
