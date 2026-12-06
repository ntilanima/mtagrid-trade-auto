"""cTrader OAuth endpoints: authorisation link, code exchange and refresh.

Tokens are never returned.  An exchange stores the encrypted pair on the
account and, by default, immediately verifies the session so the operator sees a
real snapshot instead of a promise.

Path segments avoid ``live``/``orders``/``execute``/``execution``/``funding`` on
purpose: the safety middleware stays untouched.
"""

from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app.accounts import AccountError, AccountService
from app.broker.ctrader_oauth import (
    AUTHORISATION_URL,
    TOKEN_URL,
    CTraderOAuth,
    OAuthError,
)
from app.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ctrader/oauth", tags=["ctrader-oauth"])

#: Pending authorisation flows, keyed by state.  Process-local and short-lived:
#: a code lives one minute, so persistence here would only leak state.  The
#: manual token exchange exists precisely so a restart is not a dead end.
_PENDING: dict[str, dict[str, Any]] = {}
PENDING_TTL_SECONDS = 900


def reset_pending() -> None:
    """Tests call this between cases."""

    _PENDING.clear()


def _actor(request: Request) -> str:
    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, AccountError):
        return HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc), "errors": exc.errors},
        )
    if isinstance(exc, OAuthError):
        return HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": exc.description or str(exc)},
        )
    return HTTPException(status_code=500, detail={"code": "INTERNAL_ERROR", "message": str(exc)})


def _prune() -> None:
    cutoff = time.monotonic() - PENDING_TTL_SECONDS
    for state in [key for key, value in _PENDING.items() if value["at"] < cutoff]:
        _PENDING.pop(state, None)


def _oauth_for(account_id: str) -> tuple[CTraderOAuth, dict[str, Any]]:
    """OAuth client using the account's client credentials when present."""

    service = AccountService()
    account = service.get_account(account_id)
    credentials: dict[str, str] = {}
    if account["credentials"]["present"]:
        try:
            credentials = service.get_credentials(account_id)
        except AccountError:
            credentials = {}
    client_id = (credentials.get("client_id") or settings.ctrader_client_id or "").strip()
    client_secret = (
        credentials.get("client_secret")
        or settings.ctrader_client_secret.get_secret_value()
    ).strip()
    if not client_id or not client_secret:
        raise _http(
            OAuthError(
                "OAUTH_CLIENT_NOT_CONFIGURED",
                "set CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET in the deployment",
            )
        )
    try:
        oauth = CTraderOAuth(
            client_id,
            client_secret,
            redirect_uri=settings.ctrader_oauth_redirect_uri,
        )
    except OAuthError as exc:
        raise _http(exc) from exc
    return oauth, account


class TokenExchange(BaseModel):
    account_id: str
    code: str
    redirect_uri: str | None = None
    acknowledge_live: bool = False
    verify: bool = True


class RefreshRequest(BaseModel):
    account_id: str


@router.get("/status")
def oauth_status() -> dict[str, Any]:
    """What is configured.  Never a secret, never a token."""

    _prune()
    return {
        "authorisation_url": AUTHORISATION_URL,
        "token_url": TOKEN_URL,
        "client_id_configured": bool((settings.ctrader_client_id or "").strip()),
        "client_secret_configured": bool(
            settings.ctrader_client_secret.get_secret_value().strip()
        ),
        "redirect_uri_configured": bool(
            (settings.ctrader_oauth_redirect_uri or "").strip()
        ),
        "redirect_uri": settings.ctrader_oauth_redirect_uri or "",
        "scopes": ["trading", "accounts"],
        "pending_flows": len(_PENDING),
        "demo_host": "demo.ctraderapi.com",
        "live_host": "live.ctraderapi.com",
        "live_permitted": bool(settings.live_trading_permitted),
        "live_blocking_reasons": settings.live_blocking_reasons,
        "note": (
            "Register the redirect URI on https://openapi.ctrader.com/apps, then set "
            "CTRADER_OAUTH_REDIRECT_URI. An authorisation code expires in about a "
            "minute, so exchange it immediately."
        ),
    }


@router.get("/authorisation")
def authorisation_link(
    account_id: str = Query(...), scope: str = Query(default="trading")
) -> dict[str, Any]:
    """A URL the operator opens to grant this application access."""

    _prune()
    oauth, account = _oauth_for(account_id)
    state = secrets.token_urlsafe(24)
    try:
        url = oauth.authorisation_url(scope=scope, state=state)
    except OAuthError as exc:
        raise _http(exc) from exc
    _PENDING[state] = {
        "account_id": account_id,
        "scope": scope,
        "at": time.monotonic(),
        "redirect_uri": oauth.redirect_uri,
    }
    return {
        "account_id": account_id,
        "account": account["name"],
        "environment": account["environment"],
        "scope": scope,
        "state": state,
        "url": url,
        "expires_at": (
            datetime.now(timezone.utc) + timedelta(seconds=PENDING_TTL_SECONDS)
        ).isoformat(),
        "note": (
            "Open the URL, approve access, then exchange the returned code with "
            "POST /api/ctrader/oauth/token within about a minute."
        ),
    }


def _exchange(
    *,
    account_id: str,
    code: str,
    redirect_uri: str | None,
    acknowledge_live: bool,
    verify: bool,
    actor: str,
) -> dict[str, Any]:
    oauth, account = _oauth_for(account_id)
    try:
        token = oauth.exchange_code(code, redirect_uri=redirect_uri)
    except OAuthError as exc:
        logger.warning(
            "cTrader code exchange failed",
            extra={"event": "ctrader_oauth_exchange_failed", "code": exc.code},
        )
        raise _http(exc) from exc

    service = AccountService()
    fields = dict(token.to_credentials())
    # Store the application identity alongside the tokens so a later refresh does
    # not depend on the deployment environment having been edited.
    try:
        credentials = (
            service.get_credentials(account_id)
            if account["credentials"]["present"]
            else {}
        )
    except AccountError:
        # An unreadable old blob must not block a fresh exchange: the new pair
        # replaces it below.
        credentials = {}
    application = oauth.application_credentials()
    if not credentials.get("client_id"):
        fields["client_id"] = application["client_id"]
    if not credentials.get("client_secret"):
        fields["client_secret"] = application["client_secret"]

    try:
        if account["credentials"]["present"]:
            service.merge_credentials(account_id, fields, actor=actor)
        else:
            service.set_credentials(
                account_id,
                fields,
                actor=actor,
                acknowledge_live=acknowledge_live,
            )
    except AccountError as exc:
        raise _http(exc) from exc

    result: dict[str, Any] = {
        "account_id": account_id,
        "token": token.masked(),
        "stored": True,
        "note": (
            "Both tokens are stored encrypted. The previous refresh token, if any, "
            "is now invalid."
        ),
    }
    if verify:
        try:
            result["verification"] = service.verify_connection(account_id, actor=actor)
        except AccountError as exc:
            result["verification"] = {
                "verified": False,
                "code": exc.code,
                "detail": str(exc),
            }
    return result


@router.get("/callback")
def oauth_callback(
    request: Request,
    code: str = Query(default=""),
    state: str = Query(default=""),
    acknowledge_live: bool = Query(default=False),
    verify: bool = Query(default=True),
) -> dict[str, Any]:
    """The redirect target.  ``state`` must match a flow this process started."""

    _prune()
    pending = _PENDING.pop(state, None) if state else None
    if not code:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "AUTHORISATION_CODE_MISSING",
                "message": "the provider did not return a code",
            },
        )
    if pending is None:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "AUTHORISATION_STATE_UNKNOWN",
                "message": (
                    "no pending flow matches this state. Start again with "
                    "GET /api/ctrader/oauth/authorisation, or use "
                    "POST /api/ctrader/oauth/token with the account id."
                ),
            },
        )
    return _exchange(
        account_id=pending["account_id"],
        code=code,
        redirect_uri=pending.get("redirect_uri") or None,
        acknowledge_live=acknowledge_live,
        verify=verify,
        actor=_actor(request),
    )


@router.post("/token")
def oauth_token(payload: TokenExchange, request: Request) -> dict[str, Any]:
    """Manual exchange: paste a code when the redirect cannot be reached."""

    return _exchange(
        account_id=payload.account_id,
        code=payload.code,
        redirect_uri=payload.redirect_uri,
        acknowledge_live=payload.acknowledge_live,
        verify=payload.verify,
        actor=_actor(request),
    )


@router.post("/refresh")
def oauth_refresh(payload: RefreshRequest, request: Request) -> dict[str, Any]:
    """Refresh an expiring access token; the secret is preserved."""

    service = AccountService()
    try:
        return service.refresh_access_token(payload.account_id, actor=_actor(request))
    except AccountError as exc:
        raise _http(exc) from exc
