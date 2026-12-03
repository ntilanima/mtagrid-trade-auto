"""Read-only cTrader Open API transport over the JSON WebSocket endpoint.

Spotware exposes the Open API in two wire formats:

* length-prefixed **Protobuf** over TLS on port ``5035``;
* **JSON** over a WebSocket on port ``5036`` (``wss://<host>:5036``).

JSON frames are not protobuf messages, so the proxy closes the socket when they
arrive on the protobuf port; the JSON flavour must use the WebSocket endpoint.
This module implements that flavour with the same guarantees as the TLS
transport:

1. ``ProtoOAApplicationAuthReq`` (2100) — client id + secret,
2. ``ProtoOAAccountAuthReq`` (2102) — demo account id + access token,
3. ``ProtoOAGetTrendbarsReq`` (2137) — historical candles.

The transport can only send the payload types in
:data:`app.broker.ctrader_protocol.ALLOWED_REQUEST_TYPES`; there is no order,
position or funding path.  Requests are paced by the shared rate limiter,
transient failures reconnect with exponential backoff, and failures surface as
errors instead of fabricated candles.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Protocol

from app.broker.ctrader_protocol import (
    ALLOWED_REQUEST_TYPES,
    MAX_FRAME_BYTES,
    PAYLOAD_TYPE_ERROR,
    PAYLOAD_TYPE_HEARTBEAT,
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_GET_TRENDBARS_REQ,
    PROTO_OA_GET_TRENDBARS_RES,
    CTraderAPIError,
    CTraderError,
    CTraderProtocolError,
    CTraderTimeout,
    CTraderTransportUnavailable,
    InboundMessage,
    RateLimiter,
    decode_message,
    trendbar_period,
)
from app.config import Settings, settings
from app.market_data.instruments import TIMEFRAMES

logger = logging.getLogger(__name__)

#: Default WebSocket port for the cTrader Open API JSON endpoint.
DEFAULT_WEBSOCKET_PORT = 5036


class WebSocketConnection(Protocol):
    """Minimal blocking WebSocket used by the transport (injectable in tests)."""

    def send(self, text: str) -> None: ...

    def recv(self, timeout: float) -> str: ...

    def close(self) -> None: ...


def encode_websocket_request(payload_type: int, payload: dict, client_msg_id: str) -> str:
    """Serialise one request into a JSON WebSocket text frame."""

    if payload_type not in ALLOWED_REQUEST_TYPES:
        raise CTraderProtocolError(
            f"Refusing to send payload type {payload_type}; the adapter is read-only"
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


class WebSocketClient:
    """Thin adapter over :mod:`websockets`' synchronous client.

    Vendor exceptions are translated into the built-in ``TimeoutError`` and
    ``ConnectionError`` types so the transport's retry policy is identical to
    the TLS one and no third-party exception leaks into the broker layer.
    """

    def __init__(self, socket) -> None:
        self._socket = socket

    @classmethod
    def connect(cls, url: str, timeout: float) -> "WebSocketClient":
        try:
            from websockets.exceptions import WebSocketException
            from websockets.sync.client import connect
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise CTraderTransportUnavailable(
                "The websockets package is required for CTRADER_TRANSPORT_KIND=websocket. "
                "Install it with 'pip install websockets'."
            ) from exc

        try:
            socket = connect(
                url,
                open_timeout=timeout,
                close_timeout=timeout,
                max_size=MAX_FRAME_BYTES,
            )
        except (WebSocketException, OSError) as exc:  # pragma: no cover - network
            raise ConnectionError(f"cTrader WebSocket connect failed: {exc}") from exc
        return cls(socket)

    def send(self, text: str) -> None:
        from websockets.exceptions import WebSocketException

        try:
            self._socket.send(text)
        except WebSocketException as exc:
            raise ConnectionError(f"cTrader WebSocket send failed: {exc}") from exc

    def recv(self, timeout: float) -> str:
        from websockets.exceptions import WebSocketException

        try:
            data = self._socket.recv(timeout=timeout)
        except TimeoutError:
            raise
        except WebSocketException as exc:
            raise ConnectionError(f"cTrader WebSocket receive failed: {exc}") from exc
        # Text frames arrive as str; a binary frame is decoded rather than
        # stringified, so a mis-framed message fails as a protocol error.
        return data.decode("utf-8") if isinstance(data, bytes) else data

    def close(self) -> None:
        try:
            self._socket.close()
        except Exception:  # pragma: no cover - already closed
            pass


class CTraderWebSocketTransport:
    """Read-only request/response transport for an approved demo account."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        connection_factory: Callable[[], WebSocketConnection] | None = None,
        limiter: RateLimiter | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        backoff_base: float = 0.5,
        backoff_max: float = 8.0,
        allowed_request_types: frozenset[int] | None = None,
        request_encoder: Callable[[int, dict, str], str] | None = None,
    ) -> None:
        self.config = config or settings
        self._host = self.config.ctrader_host
        self._port = int(self.config.ctrader_ws_port)
        self._timeout = float(self.config.ctrader_timeout_seconds)
        self._max_retries = int(self.config.ctrader_max_retries)
        self._factory = connection_factory or self._default_factory
        self._clock = clock
        self._sleep = sleep
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        #: The allow-list is per session, never global.  A subclass (account
        #: monitoring) passes its own list and encoder, so opening that channel
        #: cannot widen what the market-data channel may send.
        self._allowed_request_types = frozenset(
            allowed_request_types or ALLOWED_REQUEST_TYPES
        )
        self._encode_request = request_encoder or encode_websocket_request
        self._limiter = limiter or RateLimiter(
            self.config.ctrader_rate_limit_per_second, clock=clock, sleep=sleep
        )
        self._connection: WebSocketConnection | None = None
        self._authenticated = False
        self._lock = threading.RLock()
        self.connects = 0
        self.requests_sent = 0

    # --- connection lifecycle -------------------------------------------
    @property
    def allowed_request_types(self) -> frozenset[int]:
        """The request types this specific session may send."""

        return self._allowed_request_types

    @property
    def authenticated(self) -> bool:
        """True only after application *and* account authentication succeeded."""

        return self._authenticated
    @property
    def url(self) -> str:
        return f"wss://{self._host}:{self._port}"

    def _default_factory(self) -> WebSocketConnection:
        return WebSocketClient.connect(self.url, self._timeout)

    @property
    def account_id(self) -> int:
        raw = (self.config.ctrader_account_id or "").strip()
        if not raw.isdigit():
            raise CTraderError(
                "CTRADER_ACCOUNT_ID must be the numeric cTrader demo account id"
            )
        return int(raw)

    def _ensure_connection(self) -> WebSocketConnection:
        if self._connection is not None:
            return self._connection

        connection = self._factory()
        try:
            self._authenticate(connection)
        except Exception:
            connection.close()
            self._authenticated = False
            raise

        self._connection = connection
        self._authenticated = True
        self.connects += 1
        logger.info(
            "cTrader read-only WebSocket session established",
            extra={"event": "ctrader_connected"},
        )
        return connection

    def _drop_connection(self) -> None:
        connection, self._connection = self._connection, None
        self._authenticated = False
        if connection is not None:
            connection.close()

    def _authenticate(self, connection: WebSocketConnection) -> None:
        self._exchange(
            connection,
            PROTO_OA_APPLICATION_AUTH_REQ,
            {
                "clientId": self.config.ctrader_client_id,
                "clientSecret": self.config.ctrader_client_secret.get_secret_value(),
            },
            PROTO_OA_APPLICATION_AUTH_RES,
        )
        self._exchange(
            connection,
            PROTO_OA_ACCOUNT_AUTH_REQ,
            {
                "ctidTraderAccountId": self.account_id,
                "accessToken": self.config.ctrader_access_token.get_secret_value(),
            },
            PROTO_OA_ACCOUNT_AUTH_RES,
        )

    # --- request/response -----------------------------------------------
    def _exchange(
        self,
        connection: WebSocketConnection,
        request_type: int,
        payload: dict,
        expected_type: int,
    ) -> InboundMessage:
        message_id = f"mtaagrid-ws-{self._clock():.6f}-{self.requests_sent}"
        if request_type not in self._allowed_request_types:
            raise CTraderProtocolError(
                f"Refusing to send payload type {request_type}; this session's "
                "allow-list does not include it"
            )
        frame = self._encode_request(request_type, payload, message_id)

        self._limiter.acquire()
        connection.send(frame)
        self.requests_sent += 1

        deadline = self._clock() + self._timeout
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise CTraderTimeout(
                    f"cTrader did not answer payload {request_type} "
                    f"within {self._timeout:.0f}s"
                )
            raw = connection.recv(remaining)
            if isinstance(raw, bytes):  # tolerate a binary-framed reply
                raw = raw.decode("utf-8")
            inbound = decode_message(raw.encode("utf-8"))

            if inbound.payload_type == PAYLOAD_TYPE_HEARTBEAT:
                continue
            if inbound.payload_type == PAYLOAD_TYPE_ERROR:
                raise CTraderAPIError(
                    str(inbound.payload.get("errorCode") or "UNKNOWN"),
                    str(inbound.payload.get("description") or ""),
                )
            if inbound.client_msg_id and inbound.client_msg_id != message_id:
                # A stale reply to an earlier (abandoned) request.
                continue
            if inbound.payload_type != expected_type:
                raise CTraderProtocolError(
                    f"Unexpected cTrader payload type {inbound.payload_type}; "
                    f"expected {expected_type}"
                )
            return inbound

    def request(self, request_type: int, payload: dict, expected_type: int) -> InboundMessage:
        """Send one request, reconnecting and retrying transient failures."""

        if request_type not in self._allowed_request_types:
            # Refuse before opening (or authenticating) a socket: a disallowed
            # message must not even create a session.
            raise CTraderProtocolError(
                f"Refusing to send payload type {request_type}; this session's "
                "allow-list does not include it"
            )
        attempts = self._max_retries + 1
        last_error: Exception | None = None

        for attempt in range(attempts):
            try:
                with self._lock:
                    connection = self._ensure_connection()
                    return self._exchange(connection, request_type, payload, expected_type)
            except CTraderAPIError as exc:
                last_error = exc
                if not exc.retryable:
                    raise
            except (OSError, TimeoutError, CTraderProtocolError) as exc:
                last_error = exc
                with self._lock:
                    self._drop_connection()
                if isinstance(exc, CTraderProtocolError) and not exc.retryable:
                    raise

            if attempt == attempts - 1:
                break
            delay = min(self._backoff_base * (2**attempt), self._backoff_max)
            logger.warning(
                "cTrader request failed (%s); retrying in %.1fs",
                type(last_error).__name__,
                delay,
                extra={"event": "ctrader_retry"},
            )
            self._sleep(delay)

        if isinstance(last_error, CTraderError):
            raise last_error
        raise CTraderError(
            f"cTrader request failed after {attempts} attempt(s): {last_error}"
        ) from last_error


    # --- market data -----------------------------------------------------
    def get_trendbars(
        self,
        symbol_id: int,
        timeframe: str,
        limit: int = 300,
        end: datetime | None = None,
    ) -> list[dict]:
        """Return raw trendbars for one instrument (read-only)."""

        if limit < 1:
            raise ValueError("limit must be at least 1")
        period = trendbar_period(timeframe)
        moment = end or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)

        minutes = TIMEFRAMES.get((timeframe or "").strip().upper())
        if minutes is None:
            raise CTraderError(f"Unknown timeframe {timeframe!r}")

        to_timestamp = int(moment.timestamp() * 1000)
        # Two extra periods are requested so the in-progress bar (dropped by the
        # caller) never eats into the requested history.
        window_minutes = (int(limit) + 2) * int(minutes)
        payload = {
            "ctidTraderAccountId": self.account_id,
            "symbolId": int(symbol_id),
            "period": period,
            "fromTimestamp": to_timestamp - window_minutes * 60 * 1000,
            "toTimestamp": to_timestamp,
            "count": int(limit) + 2,
        }
        message = self.request(
            PROTO_OA_GET_TRENDBARS_REQ, payload, PROTO_OA_GET_TRENDBARS_RES
        )

        bars = message.payload.get("trendbar") or []
        if isinstance(bars, dict):
            bars = [bars]
        if not isinstance(bars, list):
            raise CTraderProtocolError("cTrader trendbar field is not a list")
        clean = [bar for bar in bars if isinstance(bar, dict)]
        # The proxy may return the whole requested window; keep the newest bars.
        return clean[-int(limit) :]

    # --- teardown --------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._drop_connection()

    def __enter__(self) -> "CTraderWebSocketTransport":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

