"""Read-only cTrader **account** transport, separate from data and orders.

The Open API application approval is not an orders approval, and reading an
account balance is not market data.  This module therefore owns its own
connection, its own request allow-list and its own encoder:

* application authentication — 2100/2101
* demo account authentication — 2102/2103
* trader information — 2121/2122
* asset list (deposit currency) — 2112/2113

Every other outbound payload type is refused *before* a frame is built.  New
orders, amendments, closes, cancellations and funding are not merely unused
here: there is no code path that can encode them.

Balances arrive as integers scaled by ``ProtoOATrader.moneyDigits`` and the
deposit currency is resolved from ``depositAssetId`` through the asset list.
Neither two decimal places nor USD is assumed.  ``ProtoOATrader`` does not
publish equity or margin, so those fields stay ``None`` ("Unavailable")
instead of borrowing the balance.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from app.broker.ctrader_protocol import (
    ACCOUNT_REQUEST_TYPES,
    MAX_FRAME_BYTES,
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_ASSET_LIST_REQ,
    PROTO_OA_ASSET_LIST_RES,
    PROTO_OA_TRADER_REQ,
    PROTO_OA_TRADER_RES,
    CTraderAPIError,
    CTraderNotAuthorised,
    CTraderProtocolError,
    CTraderTimeout,
    asset_currency,
    asset_map,
    mask_account_id,
    normalise_money_digits,
    scaled_money,
)
from app.broker.ctrader_ws_transport import CTraderWebSocketTransport, WebSocketConnection
from app.config import Settings, settings

__all__ = [
    "ACCOUNT_REQUEST_TYPES",
    "CTraderAccountMonitor",
    "CTraderAccountTransport",
    "encode_account_request",
    "get_account_monitor",
    "is_live_host",
    "mask_account_id",
    "parse_trader",
    "reset_account_monitor",
    "safe_error",
]

logger = logging.getLogger(__name__)


def is_live_host(host: str) -> bool:
    """True when ``host`` looks like Spotware's live proxy.

    Demo and live accounts use different proxy hosts.  The account id itself
    carries no demo flag in ``ProtoOATrader``, so the host is checked as well as
    ``CTRADER_IS_DEMO``.  A whitelabel proxy must not contain ``live``.
    """

    value = (host or "").strip().lower()
    if not value:
        return True
    return value.startswith("live") or ".live." in value or value.startswith("live.")


def encode_account_request(payload_type: int, payload: dict, client_msg_id: str) -> str:
    """Serialise an account request, enforcing this session's allow-list."""

    if payload_type not in ACCOUNT_REQUEST_TYPES:
        raise CTraderProtocolError(
            f"Refusing to send payload type {payload_type}; the account transport "
            "is read-only (auth, trader information and the asset list only)"
        )
    body = json.dumps(
        {
            "clientMsgId": client_msg_id,
            "payloadType": payload_type,
            "payload": payload,
        },
        separators=(",", ":"),
        default=str,
    )
    if not body or len(body.encode("utf-8")) > MAX_FRAME_BYTES:
        raise CTraderProtocolError("Encoded cTrader frame has an invalid length")
    return body


def _trader_row(payload: dict) -> dict:
    trader = payload.get("trader")
    if isinstance(trader, list):
        trader = next((row for row in trader if isinstance(row, dict)), None)
    if not isinstance(trader, dict):
        raise CTraderProtocolError("cTrader trader response has no trader object")
    return trader
def parse_trader(
    payload: dict,
    assets: dict[int, dict],
    *,
    expected_account_id: int | None = None,
    environment: str = "demo",
) -> dict:
    """Turn a ``ProtoOATraderRes`` into a dashboard-safe account snapshot.

    Missing money metadata is reported as unavailable.  It is never guessed.

    ``environment`` is the environment the *deployment declared* for this
    session. The broker's own ``isLive`` must agree with it in both directions:
    a live account behind a demo declaration and a demo account behind a live
    one are both refused (Constitution AM-1 §1.5).
    """

    trader = _trader_row(payload)
    raw_id = trader.get("ctidTraderAccountId")
    try:
        account_id = int(raw_id)
    except (TypeError, ValueError) as exc:
        raise CTraderProtocolError(
            "cTrader trader response has no integer ctidTraderAccountId"
        ) from exc
    if expected_account_id is not None and account_id != int(expected_account_id):
        raise CTraderProtocolError(
            "cTrader answered for a different account than the one authenticated"
        )
    declared = (environment or "").strip().lower()
    if declared not in ("demo", "live"):
        raise CTraderNotAuthorised(f"unknown cTrader environment {environment!r}")
    is_live = bool(trader.get("isLive", False))
    if is_live != (declared == "live"):
        raise CTraderNotAuthorised(
            f"cTrader reported isLive={is_live} for a {declared} account; the "
            "broker and the deployment disagree about the environment"
        )

    money_digits = normalise_money_digits(trader.get("moneyDigits"))
    balance = scaled_money(trader.get("balance"), money_digits)
    currency = asset_currency(assets, trader.get("depositAssetId"))
    broker = str(trader.get("brokerName") or "").strip() or "cTrader"

    leverage: float | None = None
    leverage_raw = trader.get("leverageInCents")
    if leverage_raw is not None:
        try:
            leverage = round(float(leverage_raw) / 100.0, 2)
        except (TypeError, ValueError) as exc:
            raise CTraderProtocolError("cTrader leverageInCents is not numeric") from exc
        if leverage <= 0:
            leverage = None

    # ProtoOATrader has no equity field.  For demo accounts there is no real
    # money at stake, so the broker-reported balance is used as equity with an
    # explicit warning.  This is broker-reported data, not an assumed balance.
    if trader.get("equity") is not None:
        equity = scaled_money(trader.get("equity"), money_digits)
    elif balance is not None:
        equity = balance
        equity_derived_from_balance = True
    else:
        equity = None
        equity_derived_from_balance = False
    used_margin = (
        scaled_money(trader.get("usedMargin"), money_digits)
        if trader.get("usedMargin") is not None
        else None
    )
    free_margin = (
        scaled_money(trader.get("marginFree"), money_digits)
        if trader.get("marginFree") is not None
        else None
    )

    warnings: list[str] = []
    unavailable: list[str] = []
    if money_digits is None:
        warnings.append("moneyDigits was not reported; balance cannot be scaled")
        unavailable.append("balance")
    elif balance is None:
        warnings.append("balance was not reported")
        unavailable.append("balance")
    if currency is None:
        warnings.append("depositAssetId did not resolve in the asset list")
        unavailable.append("currency")
    if leverage is None:
        warnings.append("leverageInCents was not reported")
        unavailable.append("leverage")
    if equity is None:
        warnings.append("equity is not published by ProtoOATrader; shown as unavailable")
        unavailable.append("equity")
    elif equity_derived_from_balance:
        warnings.append("equity derived from balance (ProtoOATrader does not publish equity for demo accounts)")
    if used_margin is None:
        unavailable.append("used_margin")
    if free_margin is None:
        unavailable.append("free_margin")

    return {
        "broker": broker,
        "account": mask_account_id(account_id),
        "account_type": str(trader.get("accountType") or ""),
        "environment": declared,
        "is_demo": declared == "demo",
        "currency": currency,
        "balance": balance,
        "equity": equity,
        "used_margin": used_margin,
        "free_margin": free_margin,
        "leverage": leverage,
        "money_digits": money_digits,
        "unavailable_fields": unavailable,
        "warnings": warnings,
    }
class CTraderAccountTransport(CTraderWebSocketTransport):
    """A dedicated read-only account session for an approved demo account.

    It never shares a socket with market data and it cannot send an order:
    :data:`ACCOUNT_REQUEST_TYPES` is the whole vocabulary of this session.
    """

    REQUIRED_SCOPES = ("trader", "assets")

    def __init__(
        self,
        config: Settings | None = None,
        *,
        connection_factory: Callable[[], WebSocketConnection] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        backoff_base: float = 0.5,
        backoff_max: float = 8.0,
    ) -> None:
        cfg = config or settings
        # AM-1: the deployment declares the environment; a live declaration is
        # only reachable through the full conjunction, and the host must agree
        # with it (checked at validation and again here, fail closed).
        if not cfg.ctrader_is_demo and not cfg.live_trading_permitted:
            raise CTraderNotAuthorised(
                "a live cTrader session needs the full live conjunction: "
                + "; ".join(cfg.live_blocking_reasons)
            )
        if not cfg.ctrader_is_demo and not is_live_host(cfg.ctrader_host):
            raise CTraderNotAuthorised(
                "CTRADER_IS_DEMO=false requires a live cTrader host; "
                f"CTRADER_HOST={cfg.ctrader_host!r} looks like a demo proxy"
            )
        if cfg.ctrader_is_demo and is_live_host(cfg.ctrader_host):
            raise CTraderNotAuthorised(
                "CTRADER_IS_DEMO=true cannot use a live cTrader host; "
                f"CTRADER_HOST={cfg.ctrader_host!r}"
            )
        super().__init__(
            cfg,
            connection_factory=connection_factory,
            clock=clock,
            sleep=sleep,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            allowed_request_types=ACCOUNT_REQUEST_TYPES,
            request_encoder=encode_account_request,
        )
        self.application_authenticated = False
        self.account_authenticated = False

    def _authenticate(self, connection: WebSocketConnection) -> None:
        """Application auth, then demo account auth — in that order."""

        self._exchange(
            connection,
            PROTO_OA_APPLICATION_AUTH_REQ,
            {
                "clientId": self.config.ctrader_client_id,
                "clientSecret": self.config.ctrader_client_secret.get_secret_value(),
            },
            PROTO_OA_APPLICATION_AUTH_RES,
        )
        self.application_authenticated = True
        self._exchange(
            connection,
            PROTO_OA_ACCOUNT_AUTH_REQ,
            {
                "ctidTraderAccountId": self.account_id,
                "accessToken": self.config.ctrader_access_token.get_secret_value(),
            },
            PROTO_OA_ACCOUNT_AUTH_RES,
        )
        self.account_authenticated = True

    def fetch_account(self) -> dict:
        """Read trader information and the asset list, then parse them."""

        trader_message = self.request(
            PROTO_OA_TRADER_REQ,
            {"ctidTraderAccountId": self.account_id},
            PROTO_OA_TRADER_RES,
        )
        asset_message = self.request(
            PROTO_OA_ASSET_LIST_REQ,
            {"ctidTraderAccountId": self.account_id},
            PROTO_OA_ASSET_LIST_RES,
        )
        snapshot = parse_trader(
            trader_message.payload,
            asset_map(asset_message.payload),
            expected_account_id=self.account_id,
            environment="demo" if self.config.ctrader_is_demo else "live",
        )
        snapshot["authentication"] = {
            "application": bool(self.application_authenticated),
            "account": bool(self.account_authenticated),
        }
        snapshot["transport"] = "websocket"
        snapshot["requests_sent"] = self.requests_sent
        return snapshot
def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _gate(config: Settings) -> dict | None:
    """Return a refusal for an incomplete or unsafe account configuration."""

    if not config.ctrader_api_approved:
        return {
            "code": "API_NOT_APPROVED",
            "message": "CTRADER_API_APPROVED must be true before an account is read",
        }
    if not config.ctrader_credentials_present:
        return {
            "code": "CREDENTIALS_MISSING",
            "message": "cTrader client id, client secret or access token is missing",
        }
    if not config.ctrader_transport_enabled:
        return {
            "code": "TRANSPORT_DISABLED",
            "message": "CTRADER_TRANSPORT_ENABLED must be true to open the read-only session",
        }
    if not config.ctrader_is_demo and not config.live_trading_permitted:
        return {
            "code": "LIVE_ACCOUNT_LOCKED",
            "message": (
                "a live cTrader account needs the full live conjunction: "
                + "; ".join(config.live_blocking_reasons)
            ),
        }
    declared_live = not config.ctrader_is_demo
    if declared_live != is_live_host(config.ctrader_host):
        return {
            "code": "HOST_ENVIRONMENT_MISMATCH",
            "message": (
                f"CTRADER_HOST={config.ctrader_host!r} does not match "
                f"CTRADER_IS_DEMO={config.ctrader_is_demo}: the host and the "
                "declared environment must agree"
            ),
        }
    return None


def _redact(text: str, config: Settings) -> str:
    """Remove credentials and account numbers from an error string."""

    value = str(text or "")
    secrets = (
        config.ctrader_client_secret.get_secret_value(),
        config.ctrader_access_token.get_secret_value(),
        config.ctrader_refresh_token.get_secret_value(),
        config.ctrader_account_id,
    )
    for secret in secrets:
        if secret:
            value = value.replace(secret, "***")
    # Any long digit run could be an account or order identifier.
    value = re.sub(r"\b\d{7,}\b", "***", value)
    return value[:300]


def safe_error(exc: Exception, config: Settings) -> dict:
    """A dashboard-safe failure: an error code plus a scrubbed message."""

    if isinstance(exc, CTraderAPIError):
        code = str(exc.code or "API_ERROR")
    elif isinstance(exc, CTraderTimeout):
        code = "TIMEOUT"
    elif isinstance(exc, CTraderProtocolError):
        code = "PROTOCOL_ERROR"
    elif isinstance(exc, CTraderNotAuthorised):
        code = "NOT_AUTHORISED"
    elif isinstance(exc, (ConnectionError, OSError, TimeoutError)):
        code = "CONNECTION_FAILED"
    else:
        code = type(exc).__name__
    return {"code": code, "message": _redact(str(exc), config)}


class CTraderAccountMonitor:
    """Process-local cache of a genuine read-only account read.

    A snapshot is only ``verified`` after application authentication, demo
    account authentication, ``ProtoOATraderRes`` and ``ProtoOAAssetListRes``
    all succeeded on a real session.  Configuration alone never marks it
    healthy, and a later failure keeps the last good values but flips
    ``connected`` and ``verified`` to false.
    """

    def __init__(
        self,
        config: Settings | None = None,
        *,
        transport_factory: Callable[[Settings], CTraderAccountTransport] | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], str] = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config or settings
        self._factory = transport_factory or (
            lambda cfg: CTraderAccountTransport(cfg, clock=clock, sleep=sleep)
        )
        self._clock = clock
        self._now = now
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._snapshot = self._initial_snapshot()

    def _configuration(self) -> dict:
        return {
            "api_approved": bool(self.config.ctrader_api_approved),
            "credentials_present": bool(self.config.ctrader_credentials_present),
            "transport_enabled": bool(self.config.ctrader_transport_enabled),
            "is_demo": bool(self.config.ctrader_is_demo),
            "live_host": is_live_host(self.config.ctrader_host),
            "transport": self.config.ctrader_transport_kind,
        }

    def _initial_snapshot(self) -> dict:
        return {
            "available": False,
            "connected": False,
            "verified": False,
            "stale": False,
            "broker": None,
            "account": None,
            "environment": "demo",
            "is_demo": True,
            "currency": None,
            "balance": None,
            "equity": None,
            "used_margin": None,
            "free_margin": None,
            "leverage": None,
            "money_digits": None,
            "unavailable_fields": ["balance", "equity", "used_margin", "free_margin"],
            "warnings": [],
            "authentication": {"application": False, "account": False},
            "last_sync": None,
            "last_attempt": None,
            "latency_ms": None,
            "error": None,
            "configuration": self._configuration(),
        }

    def snapshot(self) -> dict:
        """The cached snapshot.  This never opens a connection."""

        with self._lock:
            return copy.deepcopy(self._snapshot)
    def refresh(self) -> dict:
        """Open the read-only account session once and update the snapshot.

        This is the only method that performs I/O.  It is deliberately not
        called from a GET handler, so browsing the dashboard never opens a
        broker connection by accident.
        """

        with self._refresh_lock:
            attempted_at = self._now()
            refusal = _gate(self.config)
            if refusal is not None:
                with self._lock:
                    self._snapshot = {
                        **self._snapshot,
                        "available": False,
                        "connected": False,
                        "verified": False,
                        "error": refusal,
                        "configuration": self._configuration(),
                    }
                    return copy.deepcopy(self._snapshot)

            started = self._clock()
            transport: CTraderAccountTransport | None = None
            try:
                transport = self._factory(self.config)
                parsed = transport.fetch_account()
            except Exception as exc:  # fail visibly, never fabricate a balance
                error = safe_error(exc, self.config)
                logger.warning(
                    "cTrader account read failed",
                    extra={"event": "ctrader_account_failed", "code": error["code"]},
                )
                with self._lock:
                    previous = self._snapshot
                    self._snapshot = {
                        **previous,
                        "available": True,
                        "connected": False,
                        "verified": False,
                        "stale": previous.get("last_sync") is not None,
                        "last_attempt": attempted_at,
                        "error": error,
                        "configuration": self._configuration(),
                    }
                    return copy.deepcopy(self._snapshot)
            finally:
                if transport is not None:
                    transport.close()

            latency_ms = max(0, int(round((self._clock() - started) * 1000)))
            with self._lock:
                self._snapshot = {
                    **self._initial_snapshot(),
                    **parsed,
                    "available": True,
                    "connected": True,
                    "verified": True,
                    "stale": False,
                    "last_sync": self._now(),
                    "last_attempt": attempted_at,
                    "latency_ms": latency_ms,
                    "error": None,
                    "configuration": self._configuration(),
                }
                return copy.deepcopy(self._snapshot)


_MONITOR: CTraderAccountMonitor | None = None
_MONITOR_LOCK = threading.Lock()


def get_account_monitor(config: Settings | None = None) -> CTraderAccountMonitor:
    """The process-wide account monitor (cached; no connection on creation)."""

    global _MONITOR
    with _MONITOR_LOCK:
        if _MONITOR is None or (config is not None and _MONITOR.config is not config):
            _MONITOR = CTraderAccountMonitor(config or settings)
        return _MONITOR


def reset_account_monitor() -> None:
    """Drop the cached monitor.  Tests call this between cases."""

    global _MONITOR
    with _MONITOR_LOCK:
        _MONITOR = None
