"""HTTP surface of the provider bridge — the same contract as ``mt5_bridge/app.py``.

Every path, method and payload here is the one ``app/broker/mt5_gateway.py``
already calls, which is why the application needs no change to use this transport.
Two differences are deliberate and visible:

* ``/health`` reports ``transport: "provider"``, the provider's name, its
  **custody** and whether it is ``simulated`` — a managed provider holds the MT5
  login, and the platform says so instead of implying the gateway's guarantee;
* the legacy single-account routes (``/connect``, ``/account``, ...) do not exist:
  this bridge is multi-account only. A caller that needs a session must name the
  account; a default account would be a second identity nobody audited.
"""

from __future__ import annotations

import hmac
import logging
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .provider import ProviderClient, ProviderError, SimulatedProvider
from .service import ProviderGateway, SessionError
from .settings import ProviderConfigError, ProviderSettings

__all__ = ["VERSION", "create_app"]

logger = logging.getLogger("mt5_provider.app")

VERSION = "0.1.0"


class SessionStartPayload(BaseModel):
    """Credentials for one account session; never echoed back."""

    login: str
    password: str = Field(min_length=1)
    server: str
    environment: Literal["demo", "live"] = "demo"
    live_authorised: bool = False
    symbols: list[str] = Field(default_factory=list)
    #: Accepted for contract compatibility; the provider decides how to use them.
    terminal_path: str = ""
    symbol_suffix: str = ""
    magic: int = 770001


class OrderPayload(BaseModel):
    action: Literal["deal", "pending"] = "deal"
    order_type: str = "market"
    symbol: str
    side: Literal["buy", "sell"]
    volume: float = Field(gt=0, le=1_000)
    price: float | None = None
    sl: float | None = None
    tp: float | None = None
    client_order_id: str = ""
    comment: str = ""


class ModifyPayload(BaseModel):
    ticket: int = Field(gt=0)
    sl: float | None = None
    tp: float | None = None


class ClosePayload(BaseModel):
    ticket: int = Field(gt=0)
    volume: float | None = Field(default=None, gt=0, le=1_000)


class CancelPayload(BaseModel):
    ticket: int = Field(gt=0)


def _build_client(cfg: ProviderSettings) -> ProviderClient:
    """The simulator when configured, and only then.

    There is no silent fallback: a deployment that says ``SIMULATED=false`` and
    ships no real client gets a start-up failure, not a simulator that looks like
    a broker.
    """

    if not cfg.mt5_provider_simulated:  # pragma: no cover - replaced in P2
        raise ProviderConfigError(
            "MT5_PROVIDER_SIMULATED=false needs a real ProviderClient; install the "
            "vendor client and pass it to create_app(). The simulator is not a "
            "fallback."
        )
    return SimulatedProvider(
        environment=cfg.mt5_provider_environment,
        server=cfg.mt5_provider_server,
        balance=cfg.mt5_provider_balance,
        currency=cfg.mt5_provider_currency,
        leverage=cfg.mt5_provider_leverage,
        symbols_allowed=cfg.symbols,
    )


def create_app(
    settings: ProviderSettings | None = None,
    client: ProviderClient | None = None,
    gateway: ProviderGateway | None = None,
) -> FastAPI:
    """Build the service. Collaborators are injectable so it is testable."""

    cfg = settings or ProviderSettings()
    try:
        cfg.require_usable()
    except ProviderConfigError as exc:
        raise RuntimeError(str(exc)) from exc

    provider = client or _build_client(cfg)
    sessions = gateway or ProviderGateway(cfg, provider)

    app = FastAPI(
        title="MtaaGrid MT5 Provider Bridge",
        version=VERSION,
        # No public schema: this port can place orders, so it publishes nothing.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = cfg
    app.state.client = provider
    app.state.gateway = sessions

    @app.exception_handler(HTTPException)
    async def _http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict):
            code = str(detail.get("code", "PROVIDER_ERROR"))
            message = str(detail.get("detail") or detail.get("message") or "")
        else:
            code = "PROVIDER_ERROR"
            message = str(detail)
        return JSONResponse(
            status_code=exc.status_code, content={"code": code, "detail": message}
        )

    @app.exception_handler(SessionError)
    async def _session_error(_request: Request, exc: SessionError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status, content={"code": exc.code, "detail": str(exc)}
        )

    @app.exception_handler(ProviderError)
    async def _provider_error(_request: Request, exc: ProviderError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status, content={"code": exc.code, "detail": str(exc)}
        )

    @app.exception_handler(Exception)
    async def _unexpected(_request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "provider bridge internal error",
            extra={"event": "mt5_provider_error", "error": type(exc).__name__},
        )
        return JSONResponse(
            status_code=500,
            content={
                "code": "PROVIDER_INTERNAL_ERROR",
                "detail": f"internal bridge error ({type(exc).__name__})",
            },
        )

    def _require_token(request: Request) -> None:
        """Deny everything unless the bearer token matches, in constant time."""

        expected = cfg.token()
        header = request.headers.get("authorization") or ""
        supplied = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not expected or not supplied or not hmac.compare_digest(supplied, expected):
            raise HTTPException(
                status_code=401,
                detail={
                    "code": "UNAUTHORIZED",
                    "message": "a valid bearer token is required",
                },
            )

    protected = [Depends(_require_token)]

    @app.get("/livez")
    def livez() -> dict[str, Any]:
        """Process liveness only: no account, no symbols, no secrets."""

        return {"ok": True, "service": "mt5-provider", "version": VERSION}

    @app.get("/health", dependencies=protected)
    def health() -> dict[str, Any]:
        return sessions.health()

    @app.get("/accounts", dependencies=protected)
    def list_sessions() -> dict[str, Any]:
        return sessions.list_sessions()

    @app.post("/accounts/{account_id}", dependencies=protected)
    def start_session(account_id: str, payload: SessionStartPayload) -> dict[str, Any]:
        body = payload.model_dump()
        body["account_id"] = account_id
        return sessions.start(body)

    @app.delete("/accounts/{account_id}", dependencies=protected)
    def stop_session(account_id: str) -> dict[str, Any]:
        return sessions.stop(account_id)

    @app.get("/accounts/{account_id}/status", dependencies=protected)
    def session_status(account_id: str) -> dict[str, Any]:
        return sessions.status(account_id)

    @app.get("/accounts/{account_id}/account", dependencies=protected)
    def session_account(account_id: str) -> dict[str, Any]:
        return sessions.account(account_id)

    @app.get("/accounts/{account_id}/symbols", dependencies=protected)
    def session_symbols(account_id: str) -> list[dict[str, Any]]:
        return sessions.symbols(account_id)

    @app.get("/accounts/{account_id}/quote", dependencies=protected)
    def session_quote(account_id: str, symbol: str) -> dict[str, Any]:
        return sessions.quote(account_id, symbol)

    @app.get("/accounts/{account_id}/candles", dependencies=protected)
    def session_candles(
        account_id: str, symbol: str, timeframe: str = "H1", count: int = 300
    ) -> list[dict[str, Any]]:
        return sessions.candles(account_id, symbol, timeframe, count)

    @app.get("/accounts/{account_id}/positions", dependencies=protected)
    def session_positions(account_id: str) -> list[dict[str, Any]]:
        return sessions.positions(account_id)

    @app.get("/accounts/{account_id}/orders", dependencies=protected)
    def session_orders(account_id: str) -> list[dict[str, Any]]:
        return sessions.orders(account_id)

    @app.get("/accounts/{account_id}/history", dependencies=protected)
    def session_history(account_id: str, days: int = 7) -> list[dict[str, Any]]:
        return sessions.history(account_id, days)

    @app.get("/accounts/{account_id}/order/{client_order_id}", dependencies=protected)
    def session_order_result(account_id: str, client_order_id: str) -> dict[str, Any]:
        raw = sessions.order_result(account_id, client_order_id)
        if raw is None:
            # The Ubuntu client treats a 404 as "the bridge has never seen it".
            raise HTTPException(
                status_code=404,
                detail={"code": "ORDER_NOT_FOUND", "message": "unknown order"},
            )
        return raw

    @app.post("/accounts/{account_id}/order", dependencies=protected)
    def session_order(account_id: str, payload: OrderPayload) -> dict[str, Any]:
        return sessions.order(account_id, payload.model_dump())

    @app.post("/accounts/{account_id}/modify", dependencies=protected)
    def session_modify(account_id: str, payload: ModifyPayload) -> dict[str, Any]:
        return sessions.modify(account_id, payload.model_dump())

    @app.post("/accounts/{account_id}/close", dependencies=protected)
    def session_close(account_id: str, payload: ClosePayload) -> dict[str, Any]:
        return sessions.close(account_id, payload.model_dump())

    @app.post("/accounts/{account_id}/cancel", dependencies=protected)
    def session_cancel(account_id: str, payload: CancelPayload) -> dict[str, Any]:
        return sessions.cancel(account_id, payload.model_dump())

    @app.post("/accounts/{account_id}/reconcile", dependencies=protected)
    def session_reconcile(account_id: str) -> dict[str, Any]:
        return sessions.reconcile(account_id)

    return app
