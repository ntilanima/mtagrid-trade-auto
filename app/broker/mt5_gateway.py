"""HTTP client for the multi-account MetaTrader 5 gateway.

The gateway runs on the Windows host because the official ``MetaTrader5``
package cannot run on Linux.  It holds one OS process per account; this client
talks to one account at a time and never stores a credential.

Two things are deliberately different from a generic HTTP wrapper:

* an order send is **never retried** here.  A timeout leaves the broker state
  unknown, and the execution ledger is the only thing allowed to decide what
  happens next;
* refusals keep the gateway's own code (``SESSION_NOT_FOUND``,
  ``LIVE_ACCOUNT_REFUSED``, ...) so a caller can react without parsing prose.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import httpx

from app.broker.errors import (
    BrokerConnectionError,
    BrokerError,
    BrokerNotConfigured,
    BrokerRejected,
    BrokerTimeout,
    BrokerUnavailable,
    LiveTradingRefused,
)
from app.config import Settings, settings

__all__ = ["GatewayError", "MT5GatewayClient", "gateway_configured"]

logger = logging.getLogger(__name__)


class GatewayError(BrokerError):
    """A gateway refusal whose code the caller can act on."""

    code = "GATEWAY_ERROR"


#: Gateway code -> the error type the rest of the platform already handles.
_ERROR_TYPES: dict[str, type[BrokerError]] = {
    "LIVE_ACCOUNT_REFUSED": LiveTradingRefused,
    "ACCOUNT_MISMATCH": BrokerRejected,
    "INVALID_ORDER": BrokerRejected,
    "INVALID_ARGUMENT": BrokerRejected,
    "INVALID_ACCOUNT_REQUEST": BrokerRejected,
    "SYMBOL_NOT_ALLOWED": BrokerRejected,
    "SESSION_CONFLICT": BrokerRejected,
    "SESSION_NOT_FOUND": BrokerRejected,
    "TOO_MANY_SESSIONS": BrokerUnavailable,
    "TERMINAL_NOT_AUTHENTICATED": BrokerRejected,
    "TERMINAL_UNAVAILABLE": BrokerUnavailable,
    "WORKER_FAILED": BrokerUnavailable,
    "WORKER_TIMEOUT": BrokerTimeout,
    "ORDER_OUTCOME_UNKNOWN": BrokerUnavailable,
    "UNAUTHORIZED": BrokerNotConfigured,
}


def gateway_configured(config: Settings | None = None) -> bool:
    cfg = config or settings
    return bool(
        (cfg.mt5_bridge_url or "").strip()
        and cfg.mt5_bridge_token.get_secret_value().strip()
    )


def _refusal(code: str, message: str, status: int) -> BrokerError:
    error_type = _ERROR_TYPES.get(code)
    text = message or code
    if error_type is None:
        error = GatewayError(text)
        error.code = code
        return error
    try:
        error = error_type(text, code=code)
    except TypeError:  # pragma: no cover - a type without a code argument
        error = error_type(text)
        error.code = code
    logger.warning(
        "MT5 gateway refused a request",
        extra={"event": "mt5_gateway_refusal", "code": code, "status": status},
    )
    return error


class MT5GatewayClient:
    """One account's view of the Windows gateway."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 15.0,
        max_retries: int = 2,
        client: httpx.Client | None = None,
    ) -> None:
        url = (base_url or "").strip().rstrip("/")
        secret = (token or "").strip()
        if not url or not secret:
            raise BrokerNotConfigured(
                "MT5_BRIDGE_URL and MT5_BRIDGE_TOKEN are required for the gateway",
                # The same code the session service and the account verification
                # report, so an engine start, a console read and the operator
                # runbook all name this gap identically instead of surfacing a
                # generic BROKER_NOT_CONFIGURED.
                code="MT5_GATEWAY_NOT_CONFIGURED",
            )
        self.base_url = url
        self._token = secret
        self.timeout = float(timeout)
        self.max_retries = max(0, int(max_retries))
        self._client = client
        self.requests = 0

    def __repr__(self) -> str:  # pragma: no cover - defensive
        return f"MT5GatewayClient(base_url={self.base_url!r})"

    @classmethod
    def from_settings(cls, config: Settings | None = None) -> MT5GatewayClient:
        cfg = config or settings
        return cls(
            cfg.mt5_bridge_url,
            cfg.mt5_bridge_token.get_secret_value(),
            timeout=float(cfg.mt5_timeout_seconds),
            max_retries=int(cfg.mt5_max_retries),
        )

    # --- transport -----------------------------------------------------
    def _send(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        attempts: int,
        allow_404: bool = False,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"Authorization": f"Bearer {self._token}"}
        last_error: Exception | None = None
        for attempt in range(attempts):
            self.requests += 1
            try:
                if self._client is None:
                    response = httpx.request(
                        method,
                        url,
                        json=None if json is None else dict(json),
                        params=None if params is None else dict(params),
                        headers=headers,
                        timeout=self.timeout,
                    )
                else:
                    response = self._client.request(
                        method,
                        url,
                        json=None if json is None else dict(json),
                        params=None if params is None else dict(params),
                        headers=headers,
                    )
            except httpx.TimeoutException as exc:
                last_error = exc
                continue
            except httpx.HTTPError as exc:
                last_error = exc
                continue

            if response.status_code == 404 and allow_404:
                return None
            try:
                body = response.json()
            except ValueError:
                body = {}
            if response.status_code < 400:
                return body
            # A 5xx is the gateway having a bad moment (a worker restart, an
            # overloaded host).  Reads retry; a write never does, because
            # ``attempts`` is already 1 for those.
            if response.status_code >= 500 and attempt < attempts - 1:
                continue
            code = "GATEWAY_ERROR"
            message = ""
            if isinstance(body, Mapping):
                code = str(body.get("code") or code)
                message = str(body.get("detail") or body.get("message") or "")
            if response.status_code == 404 and code == "GATEWAY_ERROR":
                code = "SESSION_NOT_FOUND"
            raise _refusal(code, message, response.status_code)

        if isinstance(last_error, httpx.TimeoutException):
            raise BrokerTimeout(
                f"the MT5 gateway did not answer {method} {path} within "
                f"{self.timeout:.0f}s"
            ) from last_error
        raise BrokerConnectionError(
            "the MT5 gateway could not be reached "
            f"({type(last_error).__name__ if last_error else 'unknown error'})"
        ) from last_error

    def _read(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._send(method, path, attempts=self.max_retries + 1, **kwargs)

    def _write(self, path: str, *, json: Mapping[str, Any], retry: bool = True) -> Any:
        attempts = self.max_retries + 1 if retry else 1
        return self._send("POST", path, json=json, attempts=attempts)

    # --- discovery and sessions ---------------------------------------
    def health(self) -> dict[str, Any]:
        """Gateway liveness, without retrying: a stuck probe must answer now."""

        return self._send("GET", "/health", attempts=1)

    def sessions(self) -> dict[str, Any]:
        return self._read("GET", "/accounts")

    def start_session(
        self,
        account_id: str,
        *,
        login: str,
        password: str,
        server: str,
        environment: str = "demo",
        live_authorised: bool = False,
        symbols: list[str] | None = None,
        terminal_path: str = "",
        symbol_suffix: str = "",
        magic: int | None = None,
    ) -> dict[str, Any]:
        """Authenticate one terminal.  The password is sent, never stored here.

        AM-2: a ``live`` session also carries the caller's authorisation claim,
        which the gateway checks against its own ``MT5_BRIDGE_ALLOW_LIVE``.
        """

        payload: dict[str, Any] = {
            "login": str(login),
            "password": str(password),
            "server": str(server),
            "environment": str(environment),
            "live_authorised": bool(live_authorised),
            "terminal_path": terminal_path or "",
            "symbol_suffix": symbol_suffix or "",
        }
        if symbols:
            payload["symbols"] = list(symbols)
        if magic is not None:
            payload["magic"] = int(magic)
        return self._write(f"/accounts/{account_id}", json=payload)

    def stop_session(self, account_id: str) -> dict[str, Any]:
        return self._send("DELETE", f"/accounts/{account_id}", attempts=1)

    # --- reads ---------------------------------------------------------
    def status(self, account_id: str) -> dict[str, Any]:
        return self._read("GET", f"/accounts/{account_id}/status")

    def account(self, account_id: str) -> dict[str, Any]:
        return self._read("GET", f"/accounts/{account_id}/account")

    def symbols(self, account_id: str) -> list[dict[str, Any]]:
        return self._read("GET", f"/accounts/{account_id}/symbols")

    def quote(self, account_id: str, symbol: str) -> dict[str, Any]:
        return self._read(
            "GET", f"/accounts/{account_id}/quote", params={"symbol": symbol}
        )

    def candles(
        self,
        account_id: str,
        symbol: str,
        timeframe: str = "H1",
        count: int = 300,
    ) -> list[dict[str, Any]]:
        return self._read(
            "GET",
            f"/accounts/{account_id}/candles",
            params={"symbol": symbol, "timeframe": timeframe, "count": int(count)},
        )

    def positions(self, account_id: str) -> list[dict[str, Any]]:
        return self._read("GET", f"/accounts/{account_id}/positions")

    def orders(self, account_id: str) -> list[dict[str, Any]]:
        return self._read("GET", f"/accounts/{account_id}/orders")

    def history(self, account_id: str, days: int = 7) -> list[dict[str, Any]]:
        return self._read(
            "GET", f"/accounts/{account_id}/history", params={"days": int(days)}
        )

    def reconcile(self, account_id: str) -> dict[str, Any]:
        return self._send(
            "POST", f"/accounts/{account_id}/reconcile", json={}, attempts=1
        )

    # --- writes --------------------------------------------------------
    def send_order(self, account_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Submit one order.  Never retried: a duplicate is worse than an error."""

        return self._write(
            f"/accounts/{account_id}/order", json=dict(payload), retry=False
        )

    def modify_position(
        self,
        account_id: str,
        ticket: int | str,
        *,
        stop_price: float | None = None,
        target_price: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"ticket": int(ticket)}
        if stop_price is not None:
            payload["sl"] = float(stop_price)
        if target_price is not None:
            payload["tp"] = float(target_price)
        return self._write(f"/accounts/{account_id}/modify", json=payload)

    def close_position(
        self, account_id: str, ticket: int | str, volume: float | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"ticket": int(ticket)}
        if volume is not None:
            payload["volume"] = float(volume)
        return self._write(f"/accounts/{account_id}/close", json=payload)

    def cancel_order(self, account_id: str, ticket: int | str) -> dict[str, Any]:
        return self._write(
            f"/accounts/{account_id}/cancel", json={"ticket": int(ticket)}
        )

    def order_result(
        self, account_id: str, client_order_id: str
    ) -> dict[str, Any] | None:
        """The gateway's memory of an order, or ``None`` when it never saw it."""

        return self._send(
            "GET",
            f"/accounts/{account_id}/order/{client_order_id}",
            attempts=1,
            allow_404=True,
        )
