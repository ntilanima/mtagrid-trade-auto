"""cTrader orders-scope socket session.

The real execution session: one TLS connection to the Open API proxy that

1. authenticates the application (``ProtoOAApplicationAuthReq``),
2. authenticates a **demo** account (``ProtoOAAccountAuthReq``),
3. subscribes spots so the engine can price orders from the broker's own
   bid/ask,
4. sends ``ProtoOANewOrderReq``, ``ProtoOAAmendPositionSLTPReq``,
   ``ProtoOAClosePositionReq`` and ``ProtoOAOrderCancelReq``,
5. reads ``ProtoOAExecutionEvent`` replies and ``ProtoOAReconcileRes`` for
   positions and pending orders.

It reuses the framing, TLS, pacing and error model of
:mod:`app.broker.ctrader_transport`, but keeps its own payload allow-list.
That separation is the point: the read-only transport can still only ask for
trendbars, and this session cannot send funding, deposit or withdrawal
messages.

Order messages are **never retried**. A dropped connection or a reply that
never arrives means the broker's state is unknown, so the error surfaces and
the ledger keeps its reservation open for ``reconcile`` to resolve. Only the
connect/authenticate step is retried, where nothing has been sent yet.

Payload type numbers come from the cTrader Open API ``.proto``. As with the
read-only transport, the scripted-socket tests cover the framing and the
request sequence; the first connection to Spotware's proxy must be a
supervised run against a demo account.
"""

from __future__ import annotations

import json
import logging
import socket
import struct
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any, Protocol

from app.broker.ctrader_orders import (
    CTRADER_EXECUTION_REQUEST_TYPES,
    AMEND_POSITION_SLTP_REQ,
    CANCEL_ORDER_REQ,
    CLOSE_POSITION_REQ,
    NEW_ORDER_REQ,
    lots_to_volume_units,
)
from app.broker.ctrader_protocol import (
    MAX_FRAME_BYTES,
    PAYLOAD_TYPE_ERROR,
    PAYLOAD_TYPE_HEARTBEAT,
    PRICE_SCALE,
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_ASSET_LIST_REQ,
    PROTO_OA_ASSET_LIST_RES,
    CTraderAPIError,
    CTraderProtocolError,
    CTraderTimeout,
    InboundMessage,
    RateLimiter,
    asset_currency,
    asset_map,
    normalise_money_digits,
    scaled_money,
    read_frame,
)
from app.broker.ctrader_transport import Connection, SocketConnection
from app.broker.ctrader_account import is_live_host
from app.broker.errors import (
    BrokerConnectionError,
    BrokerNotConfigured,
    BrokerRejected,
    BrokerTimeout,
    BrokerUnavailable,
    LiveTradingRefused,
)
from app.config import Settings, settings
from app.market_data.instruments import get_instrument

__all__ = [
    "ALLOWED_SESSION_TYPES",
    "CTraderSocketExecutionBackend",
    "PROTO_OA_EXECUTION_EVENT",
    "PROTO_OA_RECONCILE_REQ",
    "PROTO_OA_RECONCILE_RES",
    "PROTO_OA_SPOT_EVENT",
    "PROTO_OA_SUBSCRIBE_SPOTS_REQ",
    "PROTO_OA_SUBSCRIBE_SPOTS_RES",
    "PROTO_OA_TRADER_REQ",
    "PROTO_OA_TRADER_RES",
    "encode_execution_frame",
]

logger = logging.getLogger(__name__)

PROTO_OA_TRADER_REQ = 2121
PROTO_OA_TRADER_RES = 2122
PROTO_OA_RECONCILE_REQ = 2124
PROTO_OA_RECONCILE_RES = 2125
PROTO_OA_EXECUTION_EVENT = 2126
PROTO_OA_SUBSCRIBE_SPOTS_REQ = 2127
PROTO_OA_SUBSCRIBE_SPOTS_RES = 2128
PROTO_OA_SPOT_EVENT = 2131

#: Everything this session may send.  Funding, deposit, withdrawal and
#: transfer messages are absent, as they are in the read-only transport.
ALLOWED_SESSION_TYPES = frozenset(
    {
        PROTO_OA_APPLICATION_AUTH_REQ,
        PROTO_OA_ACCOUNT_AUTH_REQ,
        PROTO_OA_TRADER_REQ,
        PROTO_OA_ASSET_LIST_REQ,
        PROTO_OA_RECONCILE_REQ,
        PROTO_OA_SUBSCRIBE_SPOTS_REQ,
        *CTRADER_EXECUTION_REQUEST_TYPES,
    }
)

_EXPECTED_BY_REQUEST = {
    PROTO_OA_TRADER_REQ: PROTO_OA_TRADER_RES,
    PROTO_OA_ASSET_LIST_REQ: PROTO_OA_ASSET_LIST_RES,
    PROTO_OA_RECONCILE_REQ: PROTO_OA_RECONCILE_RES,
    PROTO_OA_SUBSCRIBE_SPOTS_REQ: PROTO_OA_SUBSCRIBE_SPOTS_RES,
}


def encode_execution_frame(
    payload_type: int, payload: Mapping[str, Any], message_id: str
) -> bytes:
    """Serialise one execution request into a length-prefixed JSON frame."""

    if payload_type not in ALLOWED_SESSION_TYPES:
        raise BrokerRejected(
            f"refusing to send payload type {payload_type}; this session may "
            "only authenticate, subscribe to spots, reconcile and manage orders",
            code="PAYLOAD_TYPE_NOT_ALLOWED",
        )
    body = json.dumps(
        {
            "clientMsgId": message_id,
            "payloadType": int(payload_type),
            "payload": dict(payload),
        },
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    if not body or len(body) > MAX_FRAME_BYTES:
        raise CTraderProtocolError("Encoded cTrader frame has an invalid length")
    return struct.pack(">I", len(body)) + body


def _price(value: Any) -> float | None:
    """A quoted price from either a scaled integer or a decimal.

    Prices arrive as integers scaled by 100000 in some messages and as
    doubles in others; a quoted FX price is never above 1000, so the two are
    unambiguous.
    """

    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0 or number in (float("inf"),):
        return None
    return number / PRICE_SCALE if number > 1000 else number


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class ExecutionConnection(Protocol):
    def send(self, data: bytes) -> None: ...

    def recv_exact(self, size: int) -> bytes: ...

    def close(self) -> None: ...


class CTraderSocketExecutionBackend:
    """A real cTrader session for orders, stops, closes and reconciliation."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        connection_factory: Callable[[], ExecutionConnection] | None = None,
        limiter: RateLimiter | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        backoff_base: float = 0.5,
        backoff_max: float = 8.0,
        account_ttl: float = 30.0,
        snapshot_ttl: float = 2.0,
        quote_ttl: float = 5.0,
    ) -> None:
        self.config = config or settings
        cfg = self.config
        if not cfg.ctrader_execution_enabled:
            raise BrokerNotConfigured(
                "CTRADER_EXECUTION_ENABLED is required for the orders scope"
            )
        if not cfg.ctrader_api_approved:
            raise BrokerNotConfigured(
                "CTRADER_API_APPROVED is required before an order can be sent"
            )
        if not cfg.ctrader_is_demo:
            raise LiveTradingRefused(
                "Only demo cTrader accounts are supported by this build"
            )
        if is_live_host(cfg.ctrader_host):
            raise LiveTradingRefused(
                "the configured cTrader host looks live; this build is demo-only"
            )
        if not cfg.ctrader_credentials_present:
            raise BrokerNotConfigured(
                "cTrader credentials are incomplete; set client id, client "
                "secret and access token in the environment"
            )
        account_id = (cfg.ctrader_account_id or "").strip()
        if not account_id.isdigit():
            raise BrokerNotConfigured(
                "CTRADER_ACCOUNT_ID must be the numeric demo account id"
            )

        try:
            symbol_ids = cfg.ctrader_symbol_map
        except ValueError as exc:
            raise BrokerNotConfigured(f"Invalid CTRADER_SYMBOL_IDS: {exc}") from exc
        if not symbol_ids:
            raise BrokerNotConfigured(
                "CTRADER_SYMBOL_IDS is required: the session never guesses a "
                'symbol id (e.g. "EURUSD=1,GBPUSD=2")'
            )

        self._host = cfg.ctrader_host
        self._port = int(cfg.ctrader_port)
        self._timeout = float(cfg.ctrader_timeout_seconds)
        self._max_retries = int(cfg.ctrader_max_retries)
        self._factory = connection_factory or self._default_factory
        self._clock = clock
        self._sleep = sleep
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._account_ttl = account_ttl
        self._snapshot_ttl = snapshot_ttl
        self._quote_ttl = quote_ttl
        self._limiter = limiter or RateLimiter(
            cfg.ctrader_rate_limit_per_second, clock=clock, sleep=sleep
        )

        self._lock = threading.RLock()
        self._connection: ExecutionConnection | None = None
        self._account_id = int(account_id)
        self._symbol_ids = dict(symbol_ids)
        self._symbols_by_id = {value: key for key, value in symbol_ids.items()}

        self.connects = 0
        self.requests_sent = 0
        self._message_count = 0
        self._subscribed: set[int] = set()
        self._spots: dict[int, dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._currency: str | None = None
        self._assets_loaded = False
        self._account: dict[str, Any] | None = None
        self._account_at = 0.0
        self._snapshot_data: dict[str, Any] | None = None
        self._snapshot_at = 0.0

    # --- connection ---------------------------------------------------
    def _default_factory(self) -> ExecutionConnection:
        return SocketConnection.connect(self._host, self._port, self._timeout)

    def _next_id(self) -> str:
        self._message_count += 1
        return f"mtaagrid-exec-{self._message_count}"

    def _drop_connection(self) -> None:
        connection, self._connection = self._connection, None
        self._subscribed.clear()
        if connection is not None:
            connection.close()

    def _connect_with_retries(self) -> ExecutionConnection:
        """Connect and authenticate.  Safe to retry: nothing is sent yet."""

        attempts = self._max_retries + 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                return self._open_authenticated()
            except BrokerTimeout:
                raise
            except (OSError, TimeoutError, ConnectionError, CTraderProtocolError) as exc:
                last_error = exc
            if attempt == attempts - 1:
                break
            delay = min(self._backoff_base * (2**attempt), self._backoff_max)
            logger.warning(
                "cTrader execution session failed to connect (%s); retrying in %.1fs",
                type(last_error).__name__,
                delay,
                extra={"event": "ctrader_execution_retry", "broker": "ctrader"},
            )
            self._sleep(delay)
        raise BrokerConnectionError(
            "cTrader execution session could not connect: "
            f"{type(last_error).__name__}"
        )

    def _open_authenticated(self) -> ExecutionConnection:
        connection = self._factory()
        try:
            self._auth_exchange(
                connection,
                PROTO_OA_APPLICATION_AUTH_REQ,
                {
                    "clientId": self.config.ctrader_client_id,
                    "clientSecret": (
                        self.config.ctrader_client_secret.get_secret_value()
                    ),
                },
                PROTO_OA_APPLICATION_AUTH_RES,
            )
            self._auth_exchange(
                connection,
                PROTO_OA_ACCOUNT_AUTH_REQ,
                {
                    "ctidTraderAccountId": self._account_id,
                    "accessToken": self.config.ctrader_access_token.get_secret_value(),
                },
                PROTO_OA_ACCOUNT_AUTH_RES,
            )
        except Exception:
            connection.close()
            raise
        self.connects += 1
        logger.info(
            "cTrader execution session established",
            extra={"event": "ctrader_execution_connected", "broker": "ctrader"},
        )
        return connection

    def _ensure_connected(self) -> ExecutionConnection:
        if self._connection is not None:
            return self._connection
        self._connection = self._connect_with_retries()
        return self._connection

    def _auth_exchange(
        self,
        connection: ExecutionConnection,
        request_type: int,
        payload: Mapping[str, Any],
        expected: int,
    ) -> None:
        frame = encode_execution_frame(request_type, payload, self._next_id())
        self._limiter.acquire()
        try:
            connection.send(frame)
        except OSError as exc:
            raise BrokerConnectionError(
                "cTrader closed the connection during authentication"
            ) from exc
        self.requests_sent += 1
        self._await(connection, expected)

    # --- inbound frames -----------------------------------------------
    def _read_frame(self, connection: ExecutionConnection) -> InboundMessage:
        try:
            return read_frame(connection)
        except (TimeoutError, socket.timeout) as exc:
            self._drop_connection()
            raise BrokerTimeout(
                "cTrader did not answer within the socket timeout; the broker "
                "state is unknown"
            ) from exc
        except (OSError, ConnectionError) as exc:
            self._drop_connection()
            raise BrokerConnectionError(
                "cTrader closed the connection; the broker state is unknown"
            ) from exc

    def _api_error(self, inbound: InboundMessage) -> Exception:
        code = str(inbound.payload.get("errorCode") or "UNKNOWN")
        description = str(inbound.payload.get("description") or "")
        if code in ("REQUEST_FREQUENCY_EXCEEDED", "SERVER_BUSY"):
            return BrokerUnavailable(f"cTrader API error {code}")
        return BrokerRejected(
            f"cTrader API error {code}: {description}" if description else
            f"cTrader API error {code}",
            code=code,
        )

    def _record_spot(self, payload: Mapping[str, Any]) -> None:
        symbol_id = _int(payload.get("symbolId"))
        bid = _price(payload.get("bid"))
        ask = _price(payload.get("ask"))
        if symbol_id is None or bid is None or ask is None:
            return
        self._spots[symbol_id] = {
            "bid": bid,
            "ask": ask,
            "at": self._clock(),
            "time": time.time(),
        }

    def _await(self, connection: ExecutionConnection, expected: int) -> dict[str, Any]:
        """Read frames until the reply for ``expected`` arrives."""

        deadline = self._clock() + self._timeout
        while True:
            if self._clock() > deadline:
                raise BrokerTimeout(
                    f"cTrader did not answer payload {expected} within "
                    f"{self._timeout:.0f}s"
                )
            inbound = self._read_frame(connection)
            if inbound.payload_type == PAYLOAD_TYPE_HEARTBEAT:
                continue
            if inbound.payload_type == PAYLOAD_TYPE_ERROR:
                raise self._api_error(inbound)
            if inbound.payload_type == PROTO_OA_SPOT_EVENT:
                self._record_spot(inbound.payload)
                continue
            if inbound.payload_type == PROTO_OA_EXECUTION_EVENT:
                # Execution events carry no reliable request id, so order
                # requests are serialised and the first event is the reply.
                self._events.append(dict(inbound.payload))
                if expected == PROTO_OA_EXECUTION_EVENT:
                    return dict(inbound.payload)
                continue
            if inbound.payload_type != expected:
                raise BrokerRejected(
                    f"Unexpected cTrader payload type {inbound.payload_type}; "
                    f"expected {expected}",
                    code="UNEXPECTED_PAYLOAD",
                )
            return dict(inbound.payload)

    def _send(
        self, payload_type: int, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Send one request and read its reply.

        An order is never retried here: if the send or the reply fails, the
        broker may already have the order, so the error is surfaced and the
        ledger keeps the reservation open for reconciliation.
        """

        with self._lock:
            # Validate ``payload_type`` before opening a session: a refused
            # message must not even reach the broker.
            frame = encode_execution_frame(payload_type, payload, self._next_id())
            connection = self._ensure_connected()
            self._limiter.acquire()
            try:
                connection.send(frame)
            except OSError as exc:
                self._drop_connection()
                raise BrokerConnectionError(
                    "cTrader connection failed while sending; the order state "
                    "is unknown and it will not be resent"
                ) from exc
            self.requests_sent += 1
            expected = _EXPECTED_BY_REQUEST.get(
                payload_type, PROTO_OA_EXECUTION_EVENT
            )
            reply = self._await(connection, expected)
            if payload_type in CTRADER_EXECUTION_REQUEST_TYPES:
                # The broker state changed: never serve a pre-trade snapshot.
                self._snapshot_data = None
                self._snapshot_at = 0.0
                self._account = None
            return reply

    # --- backend protocol ---------------------------------------------
    def connect(self) -> Mapping[str, Any]:
        with self._lock:
            self._ensure_connected()
            account = self._refresh_account()
        return dict(account)

    def shutdown(self) -> None:
        with self._lock:
            self._drop_connection()
            self._subscribed.clear()
            self._spots.clear()

    def account(self) -> Mapping[str, Any]:
        with self._lock:
            self._ensure_connected()
            cached = self._account
            if cached is not None and self._clock() - self._account_at <= (
                self._account_ttl
            ):
                return dict(cached)
            return dict(self._refresh_account())

    def _refresh_account(self) -> dict[str, Any]:
        payload = self._send(
            PROTO_OA_TRADER_REQ, {"ctidTraderAccountId": self._account_id}
        )
        trader = payload.get("trader")
        if not isinstance(trader, Mapping):
            raise CTraderProtocolError("cTrader trader response has no trader")

        money_digits = normalise_money_digits(trader.get("moneyDigits"))
        balance = scaled_money(trader.get("balance"), money_digits)
        if balance is None:
            raise CTraderProtocolError(
                "cTrader did not report both balance and moneyDigits; the account "
                "transport refuses to assume two decimal places"
            )

        if not self._assets_loaded or not self._currency:
            assets_payload = self._send(
                PROTO_OA_ASSET_LIST_REQ, {"ctidTraderAccountId": self._account_id}
            )
            self._currency = asset_currency(
                asset_map(assets_payload), trader.get("depositAssetId")
            )
            self._assets_loaded = True
        if not self._currency:
            raise CTraderProtocolError(
                "cTrader depositAssetId did not resolve in the asset list; the "
                "deposit currency is unknown"
            )

        equity = (
            scaled_money(trader.get("equity"), money_digits)
            if trader.get("equity") is not None
            else None
        )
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

        leverage = 0.0
        leverage_raw = trader.get("leverageInCents")
        if leverage_raw is not None:
            leverage = round(float(leverage_raw) / 100.0, 2)

        self._account = {
            "ctidTraderAccountId": self._account_id,
            "balance": balance,
            "equity": equity,
            "marginFree": free_margin,
            "margin": used_margin,
            "currency": self._currency,
            "isLive": bool(trader.get("isLive", False))
            or not self.config.ctrader_is_demo,
            "leverage": leverage,
            "leverageInCents": int(round(leverage * 100)),
            "brokerName": str(trader.get("brokerName", "") or ""),
            "moneyDigits": money_digits,
        }
        self._account_at = self._clock()
        return self._account

    def symbols(self) -> list[Mapping[str, Any]]:
        cfg = self.config
        suffix = cfg.ctrader_symbol_suffix or ""
        records = []
        for symbol, symbol_id in sorted(self._symbol_ids.items()):
            digits = get_instrument(symbol).digits
            records.append(
                {
                    "symbolId": symbol_id,
                    "symbolName": symbol + suffix,
                    "digits": digits,
                    "minVolume": int(round(cfg.min_lot_size * 100)),
                    "maxVolume": int(round(cfg.max_lot_size * 100)),
                    "stepVolume": int(round(cfg.lot_step * 100)),
                }
            )
        return records

    def quote(self, symbol_id: int) -> Mapping[str, Any]:
        key = int(symbol_id)
        with self._lock:
            connection = self._ensure_connected()
            cached = self._spots.get(key)
            if cached is not None and self._clock() - cached["at"] <= self._quote_ttl:
                return {"bid": cached["bid"], "ask": cached["ask"]}

            if key not in self._subscribed:
                self._send(
                    PROTO_OA_SUBSCRIBE_SPOTS_REQ,
                    {
                        "ctidTraderAccountId": self._account_id,
                        "symbolId": [key],
                    },
                )
                self._subscribed.add(key)
                cached = self._spots.get(key)
                if cached is not None:
                    return {"bid": cached["bid"], "ask": cached["ask"]}

            deadline = self._clock() + self._timeout
            while True:
                if self._clock() > deadline:
                    raise BrokerUnavailable(
                        f"cTrader sent no spot for symbol id {key} within "
                        f"{self._timeout:.0f}s"
                    )
                inbound = self._read_frame(connection)
                if inbound.payload_type == PAYLOAD_TYPE_HEARTBEAT:
                    continue
                if inbound.payload_type == PAYLOAD_TYPE_ERROR:
                    raise self._api_error(inbound)
                if inbound.payload_type == PROTO_OA_EXECUTION_EVENT:
                    self._events.append(dict(inbound.payload))
                    continue
                if inbound.payload_type != PROTO_OA_SPOT_EVENT:
                    continue
                self._record_spot(inbound.payload)
                spot = self._spots.get(key)
                if spot is not None:
                    return {"bid": spot["bid"], "ask": spot["ask"]}

    def _snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_connected()
            if (
                self._snapshot_data is not None
                and self._clock() - self._snapshot_at <= self._snapshot_ttl
            ):
                return self._snapshot_data
            payload = self._send(
                PROTO_OA_RECONCILE_REQ, {"ctidTraderAccountId": self._account_id}
            )
            self._snapshot_data = dict(payload)
            self._snapshot_at = self._clock()
            return self._snapshot_data

    @staticmethod
    def _rows(payload: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
        rows = payload.get(key) or []
        if isinstance(rows, Mapping):
            rows = [rows]
        if not isinstance(rows, list):
            raise CTraderProtocolError(f"cTrader {key} field is not a list")
        return [row for row in rows if isinstance(row, Mapping)]

    def positions(self) -> list[Mapping[str, Any]]:
        result = []
        for row in self._rows(self._snapshot(), "position"):
            trade = row.get("tradeData")
            if not isinstance(trade, Mapping):
                continue
            symbol_id = _int(trade.get("symbolId"))
            position_id = _int(row.get("positionId"))
            volume = _int(trade.get("volume"))
            side = str(trade.get("tradeSide", "")).upper()
            price = _price(row.get("price"))
            if (
                symbol_id is None
                or position_id is None
                or volume is None
                or price is None
                or side not in ("BUY", "SELL")
                or symbol_id not in self._symbols_by_id
            ):
                continue
            result.append(
                {
                    "positionId": position_id,
                    "symbolId": symbol_id,
                    "tradeSide": side,
                    "volume": volume,
                    "price": price,
                    "stopLoss": _price(row.get("stopLoss")),
                    "takeProfit": _price(row.get("takeProfit")),
                    "clientOrderId": str(row.get("clientOrderId", "") or ""),
                }
            )
        return result

    def orders(self) -> list[Mapping[str, Any]]:
        result = []
        for row in self._rows(self._snapshot(), "order"):
            trade = row.get("tradeData")
            if not isinstance(trade, Mapping):
                continue
            symbol_id = _int(trade.get("symbolId"))
            order_id = _int(row.get("orderId"))
            volume = _int(trade.get("volume"))
            side = str(trade.get("tradeSide", "")).upper()
            order_type = str(row.get("orderType", "")).upper()
            price = _price(row.get("limitPrice")) or _price(row.get("stopPrice"))
            if (
                symbol_id is None
                or order_id is None
                or volume is None
                or price is None
                or side not in ("BUY", "SELL")
                or symbol_id not in self._symbols_by_id
            ):
                continue
            result.append(
                {
                    "orderId": order_id,
                    "symbolId": symbol_id,
                    "tradeSide": side,
                    "orderType": "STOP" if "STOP" in order_type else "LIMIT",
                    "volume": volume,
                    "price": price,
                    "stopLoss": _price(row.get("stopLoss")),
                    "takeProfit": _price(row.get("takeProfit")),
                }
            )
        return result

    @staticmethod
    def _body(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        body = payload.get("payload")
        return body if isinstance(body, Mapping) else payload

    @staticmethod
    def _payload_type(payload: Mapping[str, Any], default: int) -> int:
        """An explicit payloadType is validated, never silently replaced."""

        raw = payload.get("payloadType")
        return default if raw is None else int(raw)

    def send_new_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._send(
            self._payload_type(payload, NEW_ORDER_REQ), self._body(payload)
        )

    def amend_stop_take_profit(
        self, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        return self._send(
            self._payload_type(payload, AMEND_POSITION_SLTP_REQ),
            self._body(payload),
        )

    def close_position(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._send(
            self._payload_type(payload, CLOSE_POSITION_REQ), self._body(payload)
        )

    def cancel_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._send(
            self._payload_type(payload, CANCEL_ORDER_REQ), self._body(payload)
        )

    # --- diagnostics ---------------------------------------------------
    def buffered_events(self) -> list[dict[str, Any]]:
        """Execution events seen while waiting for quotes (read-only view)."""

        return [dict(event) for event in self._events]

    def order_result(self, client_order_id: str) -> Mapping[str, Any] | None:
        for event in reversed(self._events):
            report = event.get("executionReport")
            if not isinstance(report, Mapping):
                continue
            order = report.get("order")
            if (
                isinstance(order, Mapping)
                and str(order.get("clientOrderId", "")) == client_order_id
            ):
                return dict(event)
        return None
