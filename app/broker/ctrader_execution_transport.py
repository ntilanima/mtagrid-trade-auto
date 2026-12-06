"""cTrader orders-scope session over the **JSON WebSocket** endpoint.

Spotware exposes the Open API in two wire formats:

* length-prefixed **Protobuf** over TLS on port ``5035``;
* **JSON** over a WebSocket on port ``5036`` (``wss://<host>:5036``).

This session speaks JSON, so it must use the WebSocket endpoint.  The previous
implementation opened TLS on ``5035`` and wrote JSON frames, which the proxy
answered by closing the socket -- the orders path could never authenticate.
The framing, TLS handshake and reconnect policy are shared with
:mod:`app.broker.ctrader_ws_transport`.

The session

1. authenticates the application (``ProtoOAApplicationAuthReq``, 2100),
2. authenticates a **demo** account (``ProtoOAAccountAuthReq``, 2102),
3. reads ``ProtoOATraderRes`` (2121) and ``ProtoOAAssetListRes`` (2112),
4. resolves the broker's real symbol spec via ``ProtoOASymbolsListReq`` (2114)
   and ``ProtoOASymbolByIdReq`` (2116) -- lot size, min/step volume, digits and
   the minimum stop distance are never assumed from configuration,
5. subscribes spots (2127) so orders are priced from the broker's own bid/ask,
6. sends ``ProtoOANewOrderReq`` (2106), ``ProtoOAAmendPositionSLTPReq`` (2110),
   ``ProtoOAClosePositionReq`` (2111) and ``ProtoOAOrderCancelReq`` (2108),
7. reconciles (``ProtoOAReconcileReq``, 2124) for positions and pending orders,
8. derives equity from ``ProtoOAGetPositionUnrealizedPnLReq`` (2187) when a
   position is open, instead of pretending balance is equity.

A **heartbeat** (payload type 51) is sent at least every
``CTRADER_HEARTBEAT_SECONDS`` seconds, because a proxy drops a connection that
stays silent.  Order messages are never retried: an unanswered send leaves the
broker state unknown, so the error surfaces and the ledger keeps its
reservation open for ``reconcile``.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from app.broker.ctrader_account import is_live_host
from app.broker.ctrader_orders import (
    CTRADER_EXECUTION_REQUEST_TYPES,
    CTRADER_READ_REQUEST_TYPES,
    AMEND_POSITION_SLTP_REQ,
    CANCEL_ORDER_REQ,
    CLOSE_POSITION_REQ,
    DEAL_LIST_REQ,
    DEAL_LIST_RES,
    NEW_ORDER_REQ,
    ORDER_ERROR_EVENT,
    order_type_name,
    trade_side_name,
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
    CTraderProtocolError,
    CTraderTimeout,
    InboundMessage,
    RateLimiter,
    asset_currency,
    asset_map,
    decode_message,
    normalise_money_digits,
    scaled_money,
)
from app.broker.ctrader_ws_transport import WebSocketClient, WebSocketConnection
from app.broker.errors import (
    BrokerConnectionError,
    BrokerNotConfigured,
    BrokerRejected,
    BrokerTimeout,
    BrokerUnavailable,
    LiveTradingRefused,
)
from app.config import Settings, settings
from app.market_data.instruments import SUPPORTED_SYMBOLS, get_instrument

__all__ = [
    "ALLOWED_SESSION_TYPES",
    "CTraderSocketExecutionBackend",
    "CTraderWebSocketExecutionBackend",
    "PROTO_OA_EXECUTION_EVENT",
    "PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ",
    "PROTO_OA_ORDER_ERROR_EVENT",
    "PROTO_OA_RECONCILE_REQ",
    "PROTO_OA_RECONCILE_RES",
    "PROTO_OA_SPOT_EVENT",
    "PROTO_OA_SUBSCRIBE_SPOTS_REQ",
    "PROTO_OA_SUBSCRIBE_SPOTS_RES",
    "PROTO_OA_SYMBOLS_LIST_REQ",
    "PROTO_OA_SYMBOLS_LIST_RES",
    "PROTO_OA_SYMBOL_BY_ID_REQ",
    "PROTO_OA_SYMBOL_BY_ID_RES",
    "PROTO_OA_TRADER_REQ",
    "PROTO_OA_TRADER_RES",
    "encode_execution_frame",
]

logger = logging.getLogger(__name__)

PROTO_OA_SYMBOLS_LIST_REQ = 2114
PROTO_OA_SYMBOLS_LIST_RES = 2115
PROTO_OA_SYMBOL_BY_ID_REQ = 2116
PROTO_OA_SYMBOL_BY_ID_RES = 2117
PROTO_OA_TRADER_REQ = 2121
PROTO_OA_TRADER_RES = 2122
PROTO_OA_RECONCILE_REQ = 2124
PROTO_OA_RECONCILE_RES = 2125
PROTO_OA_EXECUTION_EVENT = 2126
PROTO_OA_SUBSCRIBE_SPOTS_REQ = 2127
PROTO_OA_SUBSCRIBE_SPOTS_RES = 2128
PROTO_OA_SPOT_EVENT = 2131
PROTO_OA_ORDER_ERROR_EVENT = ORDER_ERROR_EVENT
PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ = 2187
PROTO_OA_GET_POSITION_UNREALIZED_PNL_RES = 2188
#: The OA-level error response.  It is *not* the common frame error (50):
#: a rejected close/amend arrives here with an errorCode and description.
PROTO_OA_ERROR_RES = 2142

#: Everything this session may send.  Funding, deposit, withdrawal and
#: transfer messages are absent, as they are in the read-only transport.
ALLOWED_SESSION_TYPES = frozenset(
    {
        PROTO_OA_APPLICATION_AUTH_REQ,
        PROTO_OA_ACCOUNT_AUTH_REQ,
        PROTO_OA_TRADER_REQ,
        PROTO_OA_ASSET_LIST_REQ,
        PROTO_OA_SYMBOLS_LIST_REQ,
        PROTO_OA_SYMBOL_BY_ID_REQ,
        PROTO_OA_RECONCILE_REQ,
        PROTO_OA_SUBSCRIBE_SPOTS_REQ,
        PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ,
        PAYLOAD_TYPE_HEARTBEAT,
        *CTRADER_EXECUTION_REQUEST_TYPES,
        # Read-only realised-deal history: it belongs to the trading scope, but
        # it cannot change broker state, so it is allowed separately from the
        # order messages (which invalidate the position snapshot).
        *CTRADER_READ_REQUEST_TYPES,
    }
)

_EXPECTED_BY_REQUEST = {
    PROTO_OA_TRADER_REQ: PROTO_OA_TRADER_RES,
    PROTO_OA_ASSET_LIST_REQ: PROTO_OA_ASSET_LIST_RES,
    PROTO_OA_SYMBOLS_LIST_REQ: PROTO_OA_SYMBOLS_LIST_RES,
    PROTO_OA_SYMBOL_BY_ID_REQ: PROTO_OA_SYMBOL_BY_ID_RES,
    PROTO_OA_RECONCILE_REQ: PROTO_OA_RECONCILE_RES,
    PROTO_OA_SUBSCRIBE_SPOTS_REQ: PROTO_OA_SUBSCRIBE_SPOTS_RES,
    PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ: PROTO_OA_GET_POSITION_UNREALIZED_PNL_RES,
    DEAL_LIST_REQ: DEAL_LIST_RES,
}


def encode_execution_frame(
    payload_type: int, payload: Mapping[str, Any], message_id: str | None = None
) -> str:
    """Serialise one execution request into a JSON WebSocket text frame."""

    if payload_type not in ALLOWED_SESSION_TYPES:
        raise BrokerRejected(
            f"refusing to send payload type {payload_type}; this session may "
            "only authenticate, read the account and symbol spec, reconcile "
            "and manage orders",
            code="PAYLOAD_TYPE_NOT_ALLOWED",
        )
    message: dict[str, Any] = {
        "payloadType": int(payload_type),
        "payload": dict(payload),
    }
    if message_id:
        message["clientMsgId"] = message_id
    body = json.dumps(message, separators=(",", ":"), default=str)
    if not body or len(body.encode("utf-8")) > MAX_FRAME_BYTES:
        raise CTraderProtocolError("Encoded cTrader frame has an invalid length")
    return body


def _price(value: Any) -> float | None:
    """A quoted price from either a scaled integer or a decimal."""

    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0 or number == float("inf"):
        return None
    return number / PRICE_SCALE if number > 1000 else number


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class ExecutionConnection(Protocol):
    def send(self, text: str) -> None: ...

    def recv(self, timeout: float) -> str: ...

    def close(self) -> None: ...


class CTraderWebSocketExecutionBackend:
    """A real cTrader session for orders, stops, closes and reconciliation."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        #: A read-only session speaks the same protocol for spots and reads, and
        #: refuses every order call. It exists so a quote feed does not need
        #: ``CTRADER_EXECUTION_ENABLED`` — reading prices must not require
        #: permission to trade.
        read_only: bool = False,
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
        self.read_only = bool(read_only)
        cfg = self.config
        if not self.read_only and not cfg.ctrader_execution_enabled:
            raise BrokerNotConfigured(
                "CTRADER_EXECUTION_ENABLED is required for the orders scope"
            )
        if not cfg.ctrader_api_approved:
            raise BrokerNotConfigured(
                "CTRADER_API_APPROVED is required before an order can be sent"
            )
        if not cfg.ctrader_is_demo and not cfg.live_trading_permitted:
            raise LiveTradingRefused(
                "Live cTrader execution needs the full live conjunction: "
                + "; ".join(cfg.live_blocking_reasons),
                code="LIVE_ACCOUNT_LOCKED",
            )
        if is_live_host(cfg.ctrader_host) != (not cfg.ctrader_is_demo):
            raise LiveTradingRefused(
                f"CTRADER_HOST={cfg.ctrader_host!r} does not match "
                f"CTRADER_IS_DEMO={cfg.ctrader_is_demo}: the host and the "
                "declared environment must agree",
                code="ENVIRONMENT_MISMATCH",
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
        #: JSON lives on the WebSocket endpoint, never on the protobuf port.
        self._port = int(cfg.ctrader_ws_port)
        self._timeout = float(cfg.ctrader_timeout_seconds)
        self._max_retries = int(cfg.ctrader_max_retries)
        self._heartbeat_seconds = float(cfg.ctrader_heartbeat_seconds)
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
        self.heartbeats_sent = 0
        self._message_count = 0
        self._subscribed: set[int] = set()
        self._spots: dict[int, dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._order_errors: list[dict[str, Any]] = []
        self._currency: str | None = None
        self._assets_loaded = False
        self._account: dict[str, Any] | None = None
        self._account_at = 0.0
        self._snapshot_data: dict[str, Any] | None = None
        self._snapshot_at = 0.0
        self._symbol_records: dict[int, dict[str, Any]] | None = None
        self._last_outbound = 0.0

    # --- connection ---------------------------------------------------
    def _default_factory(self) -> ExecutionConnection:
        return WebSocketClient.connect(
            f"wss://{self._host}:{self._port}", self._timeout
        )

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
        self._last_outbound = self._clock()
        self.requests_sent += 1
        self._await(connection, expected)

    # --- heartbeat ----------------------------------------------------
    def _maybe_heartbeat(self, connection: ExecutionConnection) -> None:
        """Keep the proxy from dropping an idle orders session.

        Spotware's guidance is to send ``ProtoHeartbeatEvent`` (payload type 51)
        every 10 seconds; silence is treated as a dead client.
        """

        if self._clock() - self._last_outbound < self._heartbeat_seconds:
            return
        try:
            connection.send(encode_execution_frame(PAYLOAD_TYPE_HEARTBEAT, {}, None))
        except OSError:
            return  # the next read reports the failure
        self._last_outbound = self._clock()
        self.heartbeats_sent += 1

    # --- inbound frames -----------------------------------------------
    def _read_frame(self, connection: ExecutionConnection) -> InboundMessage:
        try:
            self._maybe_heartbeat(connection)
            raw = connection.recv(self._timeout)
        except TimeoutError as exc:
            raise BrokerTimeout(
                "cTrader did not answer within the socket timeout; the broker "
                "state is unknown"
            ) from exc
        except (OSError, ConnectionError) as exc:
            self._drop_connection()
            raise BrokerConnectionError(
                "cTrader closed the connection; the broker state is unknown"
            ) from exc
        if isinstance(raw, bytes):  # tolerate a binary-framed reply
            raw = raw.decode("utf-8")
        return decode_message(str(raw).encode("utf-8"))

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

    @staticmethod
    def _event_client_order_id(payload: Mapping[str, Any]) -> str:
        order = payload.get("order")
        if not isinstance(order, Mapping):
            return ""
        return str(order.get("clientOrderId") or "")

    def _await(
        self,
        connection: ExecutionConnection,
        expected: int,
        *,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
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
            if inbound.payload_type in (PAYLOAD_TYPE_ERROR, PROTO_OA_ERROR_RES):
                raise self._api_error(inbound)
            if inbound.payload_type == PROTO_OA_SPOT_EVENT:
                self._record_spot(inbound.payload)
                continue
            if inbound.payload_type == PROTO_OA_ORDER_ERROR_EVENT:
                self._order_errors.append(dict(inbound.payload))
                event_id = self._event_client_order_id(inbound.payload)
                if expected == PROTO_OA_EXECUTION_EVENT and (
                    client_order_id is None or not event_id or event_id == client_order_id
                ):
                    code = str(inbound.payload.get("errorCode") or "ORDER_ERROR")
                    message = str(
                        inbound.payload.get("description")
                        or "the broker refused the order"
                    )
                    raise BrokerRejected(f"cTrader {code}: {message}", code=code)
                continue
            if inbound.payload_type == PROTO_OA_EXECUTION_EVENT:
                payload = dict(inbound.payload)
                self._events.append(payload)
                if expected != PROTO_OA_EXECUTION_EVENT:
                    continue
                # An execution event can belong to another position (a stop or
                # target filling while this order is in flight).  Attribution
                # is by the client order id the broker echoes back.
                event_id = self._event_client_order_id(payload)
                if client_order_id is None or event_id == client_order_id:
                    return payload
                if not event_id and not payload.get("isServerEvent"):
                    return payload
                continue
            if inbound.payload_type != expected:
                raise BrokerRejected(
                    f"Unexpected cTrader payload type {inbound.payload_type}; "
                    f"expected {expected}",
                    code="UNEXPECTED_PAYLOAD",
                )
            return dict(inbound.payload)

    def _send(
        self,
        payload_type: int,
        payload: Mapping[str, Any],
        *,
        client_order_id: str | None = None,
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
            self._last_outbound = self._clock()
            self.requests_sent += 1
            expected = _EXPECTED_BY_REQUEST.get(payload_type, PROTO_OA_EXECUTION_EVENT)
            reply = self._await(
                connection,
                expected,
                client_order_id=(
                    client_order_id if expected == PROTO_OA_EXECUTION_EVENT else None
                ),
            )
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
            # Fail the connection early if the broker will not answer a
            # reconcile or the symbol spec: an execution session that cannot
            # read its own state must not be reported as usable.
            self._snapshot()
            self.symbol_records()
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

    @staticmethod
    def _symbol_rows(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        rows = payload.get("symbol") or []
        if isinstance(rows, Mapping):
            rows = [rows]
        if not isinstance(rows, list):
            raise CTraderProtocolError("cTrader symbol response is not a list")
        return [row for row in rows if isinstance(row, Mapping)]

    def symbol_records(self) -> dict[int, dict[str, Any]]:
        """The broker's own spec for each configured symbol id.

        ``minVolume``/``stepVolume``/``maxVolume``/``lotSize`` are the numbers
        the order message is validated against, so they are read from the
        broker instead of being derived from application configuration.
        """

        with self._lock:
            if self._symbol_records is not None:
                return dict(self._symbol_records)
            self._ensure_connected()
            ids = sorted(self._symbol_ids.values())
            wanted = set(ids)
            names: dict[int, str] = {}
            list_payload = self._send(
                PROTO_OA_SYMBOLS_LIST_REQ,
                {"ctidTraderAccountId": self._account_id},
            )
            for row in self._symbol_rows(list_payload):
                symbol_id = _int(row.get("symbolId"))
                if symbol_id in wanted:
                    names[symbol_id] = str(row.get("symbolName") or "")
            spec_payload = self._send(
                PROTO_OA_SYMBOL_BY_ID_REQ,
                {"ctidTraderAccountId": self._account_id, "symbolId": ids},
            )
            records: dict[int, dict[str, Any]] = {}
            for row in self._symbol_rows(spec_payload):
                symbol_id = _int(row.get("symbolId"))
                if symbol_id is None:
                    continue
                record = dict(row)
                record.setdefault("symbolName", names.get(symbol_id, ""))
                records[symbol_id] = record
            self._symbol_records = records
            return dict(records)

    def _snapshot_positions(self) -> list[Mapping[str, Any]]:
        rows = self._snapshot().get("position") or []
        if isinstance(rows, Mapping):
            rows = [rows]
        return [row for row in rows if isinstance(row, Mapping)]

    def _unrealised_pnl(self) -> float | None:
        """``ProtoOAGetPositionUnrealizedPnLRes`` as a deposit-currency float."""

        payload = self._send(
            PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ,
            {"ctidTraderAccountId": self._account_id},
        )
        digits = normalise_money_digits(payload.get("moneyDigits"))
        rows = payload.get("positionUnrealizedPnL") or []
        if isinstance(rows, Mapping):
            rows = [rows]
        if not isinstance(rows, list):
            raise CTraderProtocolError("cTrader unrealized P&L field is not a list")
        total = 0.0
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            value = scaled_money(row.get("netUnrealizedPnL"), digits)
            if value is None:
                return None
            total += value
        return round(total, 8)

    def _refresh_account(self) -> dict[str, Any]:
        payload = self._send(
            PROTO_OA_TRADER_REQ, {"ctidTraderAccountId": self._account_id}
        )
        trader = payload.get("trader")
        if isinstance(trader, list):
            trader = next((row for row in trader if isinstance(row, Mapping)), None)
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

        positions = self._snapshot_positions()
        used_margin: float | None = None
        for row in positions:
            digits = normalise_money_digits(row.get("moneyDigits")) or money_digits
            value = scaled_money(row.get("usedMargin"), digits)
            if value is not None:
                used_margin = round((used_margin or 0.0) + value, 8)

        if positions:
            pnl = self._unrealised_pnl()
            if pnl is None:
                raise BrokerUnavailable(
                    "cTrader did not report an unrealized P&L for the open "
                    "positions, so equity cannot be derived",
                    code="EQUITY_UNAVAILABLE",
                )
            equity = round(balance + pnl, 8)
            equity_source = "balance+netUnrealizedPnL"
        else:
            # With no open position the only moving parts (unrealized P&L,
            # swaps, commissions) do not exist yet: equity is the balance.
            equity = balance
            equity_source = "balance (no open positions)"

        free_margin = None if used_margin is None else round(equity - used_margin, 8)

        leverage = 0.0
        leverage_raw = trader.get("leverageInCents")
        if leverage_raw is not None:
            leverage = round(float(leverage_raw) / 100.0, 2)

        self._account = {
            "ctidTraderAccountId": self._account_id,
            "balance": balance,
            "equity": equity,
            "equity_source": equity_source,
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
        """Broker symbol records for the configured ids, with real specs.

        A configuration may name a broker symbol this platform does not model
        (a stock, an index, a CFD): those are skipped rather than passed to
        ``get_instrument``, which raises. The engine factory already restricts the
        per-account map, so this is the second half of the same rule — one of the
        two is enough, and neither guesses a specification for a symbol it does
        not know.
        """

        suffix = self.config.ctrader_symbol_suffix or ""
        specs = self.symbol_records()
        records: list[dict[str, Any]] = []
        for symbol, symbol_id in sorted(self._symbol_ids.items()):
            if symbol not in SUPPORTED_SYMBOLS:
                continue
            spec = specs.get(symbol_id, {})
            instrument = get_instrument(symbol)
            name = str(spec.get("symbolName") or "") or symbol + suffix
            records.append(
                {
                    "symbolId": symbol_id,
                    "symbolName": name,
                    "digits": _int(spec.get("digits")) or instrument.digits,
                    "pipPosition": _int(spec.get("pipPosition")),
                    # Broker truth, in protocol volume cents.
                    "minVolume": _int(spec.get("minVolume")),
                    "maxVolume": _int(spec.get("maxVolume")),
                    "stepVolume": _int(spec.get("stepVolume")),
                    "lotSize": _int(spec.get("lotSize")),
                    "slDistance": _int(spec.get("slDistance")),
                    "tpDistance": _int(spec.get("tpDistance")),
                    "distanceSetIn": _int(spec.get("distanceSetIn")),
                    "tradingMode": _int(spec.get("tradingMode")),
                    "enableShortSelling": spec.get("enableShortSelling"),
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
                if inbound.payload_type in (PAYLOAD_TYPE_ERROR, PROTO_OA_ERROR_RES):
                    raise self._api_error(inbound)
                if inbound.payload_type == PROTO_OA_EXECUTION_EVENT:
                    self._events.append(dict(inbound.payload))
                    continue
                if inbound.payload_type == PROTO_OA_ORDER_ERROR_EVENT:
                    self._order_errors.append(dict(inbound.payload))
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
            side = trade_side_name(trade.get("tradeSide"))
            price = _price(row.get("price"))
            if (
                symbol_id is None
                or position_id is None
                or volume is None
                or price is None
                or side not in ("BUY", "SELL")
                or symbol_id not in self._symbols_by_id
            ):
                # Never drop a broker position silently: a hidden position is
                # hidden risk.  A freshly created position can briefly report
                # price 0, which is exactly the case an operator must see.
                logger.warning(
                    "Skipping a cTrader position that cannot be represented",
                    extra={
                        "event": "ctrader_position_skipped",
                        "position_id": position_id,
                        "symbol_id": symbol_id,
                        "has_price": price is not None,
                        "side": side,
                    },
                )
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
                    # ``label`` is the client order id we send; ``comment`` is
                    # the human-readable strategy tag.
                    "clientOrderId": str(
                        trade.get("label") or row.get("clientOrderId") or ""
                    ),
                    "comment": str(trade.get("comment") or ""),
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
            side = trade_side_name(trade.get("tradeSide"))
            order_type = order_type_name(row.get("orderType"))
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
                    "clientOrderId": str(row.get("clientOrderId") or ""),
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

    def _refuse_if_read_only(self) -> None:
        """A read-only session cannot place, amend, close or cancel anything."""

        if self.read_only:
            raise BrokerRejected(
                "this cTrader session is read-only (quote feed); it cannot place or change an order"
            )

    def send_new_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._refuse_if_read_only()
        body = self._body(payload)
        return self._send(
            self._payload_type(payload, NEW_ORDER_REQ),
            body,
            client_order_id=str(body.get("clientOrderId") or "") or None,
        )

    def amend_stop_take_profit(
        self, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self._refuse_if_read_only()
        return self._send(
            self._payload_type(payload, AMEND_POSITION_SLTP_REQ),
            self._body(payload),
        )

    def close_position(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._refuse_if_read_only()
        return self._send(
            self._payload_type(payload, CLOSE_POSITION_REQ), self._body(payload)
        )

    def cancel_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._refuse_if_read_only()
        return self._send(
            self._payload_type(payload, CANCEL_ORDER_REQ), self._body(payload)
        )

    def deal_list(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        """``ProtoOADealListReq``: realised deals for a bounded window.

        Read-only, so unlike an order it does not invalidate the position
        snapshot, and the reply is validated as a deal list rather than being
        mistaken for an execution event.
        """

        return self._send(DEAL_LIST_REQ, self._body(payload))

    # --- diagnostics ---------------------------------------------------
    def buffered_events(self) -> list[dict[str, Any]]:
        """Execution events seen while waiting for quotes (read-only view)."""

        return [dict(event) for event in self._events]

    def order_errors(self) -> list[dict[str, Any]]:
        """``ProtoOAOrderErrorEvent`` payloads seen so far (read-only view)."""

        return [dict(event) for event in self._order_errors]

    def order_result(self, client_order_id: str) -> Mapping[str, Any] | None:
        for event in reversed(self._events):
            if self._event_client_order_id(event) == client_order_id:
                return dict(event)
        return None


#: Backwards-compatible name: the session is a WebSocket session, not a raw
#: socket one, but existing imports keep working.
CTraderSocketExecutionBackend = CTraderWebSocketExecutionBackend
