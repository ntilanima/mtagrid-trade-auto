"""The bridge's HTTP surface.

Every route except ``/livez`` requires ``Authorization: Bearer <token>``. The
token is compared with :func:`hmac.compare_digest`, and an empty configured
token denies every request, so a misconfigured bridge fails closed instead of
accepting orders from anyone who can reach the port.

Error mapping (the Ubuntu client depends on these status classes):

===========================  ==========  ==================================
Refusal                      HTTP        Client behaviour
===========================  ==========  ==================================
``LIVE_ACCOUNT_REFUSED``     403         ``BrokerNotConfigured``
``ACCOUNT_MISMATCH``         409         ``BrokerRejected``
``TERMINAL_NOT_AUTHENTICATED`` 409       ``BrokerRejected``
``SYMBOL_NOT_ALLOWED``       422         ``BrokerRejected``
``INVALID_ORDER``            422         ``BrokerRejected``
``TERMINAL_UNAVAILABLE``     503         ``BrokerUnavailable``
``ORDER_OUTCOME_UNKNOWN``    502         ``BrokerUnavailable``
===========================  ==========  ==================================
"""

from __future__ import annotations

import hmac
import logging
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from . import __version__
from .manager import SessionManager
from .settings import BridgeSettings
from .terminal import BridgeError, MT5Terminal

logger = logging.getLogger("mt5_bridge")

__all__ = ["create_app"]


class OrderPayload(BaseModel):
    """One order request, exactly as the Ubuntu adapter sends it."""

    action: Literal["deal", "pending"] = "deal"
    order_type: str = "limit"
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

    @model_validator(mode="after")
    def _one_leg(self) -> "ModifyPayload":
        if self.sl is None and self.tp is None:
            raise ValueError("a modification needs a stop, a target or both")
        return self


class ClosePayload(BaseModel):
    ticket: int = Field(gt=0)
    volume: float | None = Field(default=None, gt=0, le=1_000)


class CancelPayload(BaseModel):
    ticket: int = Field(gt=0)


class SessionStartPayload(BaseModel):
    """Credentials for one account session; never echoed back."""

    login: str
    password: str = Field(min_length=1)
    server: str
    environment: Literal["demo", "live"] = "demo"
    #: AM-2: the caller's claim that this account is authorised for live money.
    #: It is checked against ``MT5_BRIDGE_ALLOW_LIVE`` by the request layer.
    live_authorised: bool = False
    terminal_path: str = ""
    symbol_suffix: str = ""
    magic: int = 770001
    symbols: list[str] = Field(default_factory=list)


def _manager_of(request: Request) -> SessionManager:
    return request.app.state.manager


def _settings_of(request: Request) -> BridgeSettings:
    return request.app.state.settings


def _terminal_of(request: Request) -> MT5Terminal:
    return request.app.state.terminal


def _require_token(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    """Reject anything without the shared bearer token."""

    settings: BridgeSettings = _settings_of(request)
    expected = settings.token()
    if not expected:  # fail closed: an unconfigured bridge accepts nothing
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "the bridge has no token configured"},
        )
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "a bearer token is required"},
        )
    presented = authorization.split(" ", 1)[1].strip()
    if not hmac.compare_digest(presented.encode(), expected.encode()):
        logger.warning(
            "MT5 bridge rejected a request with a bad token",
            extra={"event": "mt5_bridge_unauthorized", "path": request.url.path},
        )
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "the bridge token is not valid"},
        )


def _guard(call, *args: Any, **kwargs: Any) -> Any:
    """Run a terminal call, turning a refusal into the mapped status code."""

    try:
        return call(*args, **kwargs)
    except BridgeError as exc:
        logger.warning(
            "MT5 bridge refused an operation",
            extra={
                "event": "mt5_bridge_refusal",
                "code": exc.code,
                "operation": getattr(call, "__name__", "unknown"),
            },
        )
        raise HTTPException(
            status_code=exc.status,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc



def create_app(
    settings: BridgeSettings | None = None,
    terminal: MT5Terminal | None = None,
    manager: SessionManager | None = None,
) -> FastAPI:
    """Build the service. Collaborators are injectable so it is testable.

    Two surfaces are served from one port:

    * the legacy single-account routes (``/connect``, ``/account``, ...) for the
      one terminal configured in ``.env.bridge``;
    * the multi-account gateway (``/accounts/{account_id}/...``), which runs one
      process per account.  Both share the same token check and the same
      refusal codes, and neither can trade a live account.
    """

    cfg = settings or BridgeSettings()
    app = FastAPI(
        title="MtaaGrid MT5 Bridge",
        version=__version__,
        # No public schema: this port can place orders, so it publishes nothing.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = cfg
    app.state.terminal = terminal or MT5Terminal(cfg)
    app.state.manager = manager or SessionManager(cfg)

    @app.exception_handler(HTTPException)
    async def _http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict):
            code = str(detail.get("code", "BRIDGE_ERROR"))
            message = str(detail.get("message") or detail)
        else:
            code = "BRIDGE_ERROR"
            message = str(detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": code, "detail": message},
        )

    @app.exception_handler(Exception)
    async def _unexpected(_request: Request, exc: Exception) -> JSONResponse:
        # A traceback never leaves the host: the operator gets the class name.
        logger.error(
            "MT5 bridge internal error",
            extra={"event": "mt5_bridge_error", "error": type(exc).__name__},
        )
        return JSONResponse(
            status_code=500,
            content={
                "code": "BRIDGE_INTERNAL_ERROR",
                "detail": f"internal bridge error ({type(exc).__name__})",
            },
        )

    protected = [Depends(_require_token)]

    @app.get("/livez")
    def livez() -> dict[str, Any]:
        """Process liveness only: no account, no symbols, no secrets."""

        return {"ok": True, "service": "mt5-bridge", "version": __version__}

    @app.get("/health", dependencies=protected)
    def health(request: Request) -> dict[str, Any]:
        """Diagnostics the dashboard uses to tell the failure states apart."""

        state: MT5Terminal = _terminal_of(request)
        snapshot = state.status()
        snapshot.update(
            {
                "service": "mt5-bridge",
                "version": __version__,
                "symbols": list(_settings_of(request).broker_symbols()),
                "bridge": "ok",
            }
        )
        return snapshot

    @app.post("/connect", dependencies=protected)
    def connect(request: Request) -> dict[str, Any]:
        return _guard(_terminal_of(request).connect)

    @app.post("/disconnect", dependencies=protected)
    def disconnect(request: Request) -> dict[str, Any]:
        _guard(_terminal_of(request).shutdown)
        return {"disconnected": True}

    @app.get("/account", dependencies=protected)
    def account(request: Request) -> dict[str, Any]:
        return _guard(_terminal_of(request).account)

    @app.get("/symbols", dependencies=protected)
    def symbols(request: Request) -> list[dict[str, Any]]:
        return _guard(_terminal_of(request).symbols)

    @app.get("/quote", dependencies=protected)
    def quote(request: Request, symbol: str) -> dict[str, Any]:
        return _guard(_terminal_of(request).quote, symbol)

    @app.get("/positions", dependencies=protected)
    def positions(request: Request) -> list[dict[str, Any]]:
        return _guard(_terminal_of(request).positions)

    @app.get("/orders", dependencies=protected)
    def orders(request: Request) -> list[dict[str, Any]]:
        return _guard(_terminal_of(request).orders)

    @app.get("/history", dependencies=protected)
    def history(request: Request, days: int = 7) -> list[dict[str, Any]]:
        return _guard(_terminal_of(request).history, days)

    @app.post("/order", dependencies=protected)
    def order(request: Request, payload: OrderPayload) -> dict[str, Any]:
        return _guard(_terminal_of(request).send, payload.model_dump())

    @app.get("/order/{client_order_id}", dependencies=protected)
    def order_result(request: Request, client_order_id: str) -> dict[str, Any]:
        recorded = _guard(_terminal_of(request).order_result, client_order_id)
        if recorded is None:
            # The Ubuntu client treats a 404 as "the terminal has never seen it".
            raise HTTPException(
                status_code=404,
                detail={"code": "ORDER_NOT_FOUND", "message": "unknown order"},
            )
        return recorded

    @app.post("/modify", dependencies=protected)
    def modify(request: Request, payload: ModifyPayload) -> dict[str, Any]:
        return _guard(
            _terminal_of(request).modify, payload.ticket, payload.sl, payload.tp
        )

    @app.post("/close", dependencies=protected)
    def close(request: Request, payload: ClosePayload) -> dict[str, Any]:
        return _guard(_terminal_of(request).close, payload.ticket, payload.volume)

    @app.post("/cancel", dependencies=protected)
    def cancel(request: Request, payload: CancelPayload) -> dict[str, Any]:
        return _guard(_terminal_of(request).cancel, payload.ticket)

    # --- multi-account gateway --------------------------------------
    #
    # One route family per account.  The account id is part of the path *and*
    # the session identity, so a request can never reach another account's
    # terminal.  Credentials appear only in the start body.

    @app.get("/accounts", dependencies=protected)
    def list_sessions(request: Request) -> dict[str, Any]:
        return _manager_of(request).status()

    @app.post("/accounts/{account_id}", dependencies=protected)
    def start_session(
        request: Request, account_id: str, payload: SessionStartPayload
    ) -> dict[str, Any]:
        body = payload.model_dump()
        body["account_id"] = account_id
        return _guard(_manager_of(request).start, body)

    @app.delete("/accounts/{account_id}", dependencies=protected)
    def stop_session(request: Request, account_id: str) -> dict[str, Any]:
        return _guard(_manager_of(request).stop, account_id)

    @app.get("/accounts/{account_id}/status", dependencies=protected)
    def session_status(request: Request, account_id: str) -> dict[str, Any]:
        return _guard(_manager_of(request).call, account_id, "status", {})

    @app.get("/accounts/{account_id}/account", dependencies=protected)
    def session_account(request: Request, account_id: str) -> dict[str, Any]:
        return _guard(_manager_of(request).call, account_id, "account", {})

    @app.get("/accounts/{account_id}/symbols", dependencies=protected)
    def session_symbols(request: Request, account_id: str) -> list[dict[str, Any]]:
        return _guard(_manager_of(request).call, account_id, "symbols", {})

    @app.get("/accounts/{account_id}/quote", dependencies=protected)
    def session_quote(request: Request, account_id: str, symbol: str) -> dict[str, Any]:
        return _guard(
            _manager_of(request).call, account_id, "quote", {"symbol": symbol}
        )

    @app.get("/accounts/{account_id}/candles", dependencies=protected)
    def session_candles(
        request: Request, account_id: str, symbol: str, timeframe: str = "H1", count: int = 300
    ) -> list[dict[str, Any]]:
        return _guard(
            _manager_of(request).call,
            account_id,
            "candles",
            {"symbol": symbol, "timeframe": timeframe, "count": count},
        )

    @app.get("/accounts/{account_id}/positions", dependencies=protected)
    def session_positions(request: Request, account_id: str) -> list[dict[str, Any]]:
        return _guard(_manager_of(request).call, account_id, "positions", {})

    @app.get("/accounts/{account_id}/orders", dependencies=protected)
    def session_orders(request: Request, account_id: str) -> list[dict[str, Any]]:
        return _guard(_manager_of(request).call, account_id, "orders", {})

    @app.get("/accounts/{account_id}/history", dependencies=protected)
    def session_history(
        request: Request, account_id: str, days: int = 7
    ) -> list[dict[str, Any]]:
        return _guard(
            _manager_of(request).call, account_id, "history", {"days": days}
        )

    @app.post("/accounts/{account_id}/order", dependencies=protected)
    def session_order(
        request: Request, account_id: str, payload: OrderPayload
    ) -> dict[str, Any]:
        return _guard(
            _manager_of(request).call,
            account_id,
            "send",
            {"payload": payload.model_dump()},
        )

    @app.get("/accounts/{account_id}/order/{client_order_id}", dependencies=protected)
    def session_order_result(
        request: Request, account_id: str, client_order_id: str
    ) -> dict[str, Any]:
        recorded = _guard(
            _manager_of(request).call,
            account_id,
            "order_result",
            {"client_order_id": client_order_id},
        )
        if recorded is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "ORDER_NOT_FOUND", "message": "unknown order"},
            )
        return recorded

    @app.post("/accounts/{account_id}/modify", dependencies=protected)
    def session_modify(
        request: Request, account_id: str, payload: ModifyPayload
    ) -> dict[str, Any]:
        return _guard(
            _manager_of(request).call,
            account_id,
            "modify",
            {"ticket": payload.ticket, "sl": payload.sl, "tp": payload.tp},
        )

    @app.post("/accounts/{account_id}/close", dependencies=protected)
    def session_close(
        request: Request, account_id: str, payload: ClosePayload
    ) -> dict[str, Any]:
        return _guard(
            _manager_of(request).call,
            account_id,
            "close",
            {"ticket": payload.ticket, "volume": payload.volume},
        )

    @app.post("/accounts/{account_id}/cancel", dependencies=protected)
    def session_cancel(
        request: Request, account_id: str, payload: CancelPayload
    ) -> dict[str, Any]:
        return _guard(
            _manager_of(request).call,
            account_id,
            "cancel",
            {"ticket": payload.ticket},
        )

    @app.post("/accounts/{account_id}/reconcile", dependencies=protected)
    def session_reconcile(request: Request, account_id: str) -> dict[str, Any]:
        """Account, positions and pending orders in one answer."""

        manager = _manager_of(request)
        return {
            "account_id": account_id,
            "account": _guard(manager.call, account_id, "account", {}),
            "positions": _guard(manager.call, account_id, "positions", {}),
            "orders": _guard(manager.call, account_id, "orders", {}),
        }

    return app


def app_factory() -> FastAPI:
    """``uvicorn mt5_bridge.app:app_factory --factory`` entry point."""

    return create_app()
