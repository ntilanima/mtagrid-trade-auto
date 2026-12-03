"""Read-only cTrader Open API transport.

A single TLS connection with the documented length-prefixed JSON framing:

1. ``ProtoOAApplicationAuthReq`` (client id + secret),
2. ``ProtoOAAccountAuthReq`` (demo account id + access token),
3. ``ProtoOAGetTrendbarsReq`` for historical candles.

The transport can only send the payload types in
:data:`app.broker.ctrader_protocol.ALLOWED_REQUEST_TYPES`; there is no order,
position or funding path.  Requests are paced by a rate limiter, transient
failures are retried with exponential backoff, and failures surface as errors
instead of fabricated candles.
"""

from __future__ import annotations

import logging
import socket
import ssl
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Protocol

from app.broker.ctrader_protocol import (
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
    InboundMessage,
    RateLimiter,
    encode_request,
    read_frame,
    trendbar_period,
)
from app.config import Settings, settings

logger = logging.getLogger(__name__)


class Connection(Protocol):
    """Minimal blocking connection used by the transport (injectable in tests)."""

    def send(self, data: bytes) -> None: ...

    def recv_exact(self, size: int) -> bytes: ...

    def close(self) -> None: ...


class SocketConnection:
    """TLS socket wrapper with exact-length reads."""

    def __init__(self, sock: socket.socket) -> None:
        self._socket = sock

    @classmethod
    def connect(cls, host: str, port: int, timeout: float) -> "SocketConnection":
        context = ssl.create_default_context()
        raw = socket.create_connection((host, int(port)), timeout=timeout)
        try:
            wrapped = context.wrap_socket(raw, server_hostname=host)
        except Exception:
            raw.close()
            raise
        wrapped.settimeout(timeout)
        return cls(wrapped)

    def send(self, data: bytes) -> None:
        self._socket.sendall(data)

    def recv_exact(self, size: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < size:
            chunk = self._socket.recv(size - len(chunks))
            if not chunk:
                raise ConnectionError("cTrader closed the connection")
            chunks.extend(chunk)
        return bytes(chunks)

    def close(self) -> None:
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._socket.close()
        except OSError:  # pragma: no cover - already closed
            pass


class CTraderJSONTransport:
    """Read-only request/response transport for an approved demo account."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        connection_factory: Callable[[], Connection] | None = None,
        limiter: RateLimiter | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        backoff_base: float = 0.5,
        backoff_max: float = 8.0,
    ) -> None:
        self.config = config or settings
        self._host = self.config.ctrader_host
        self._port = int(self.config.ctrader_port)
        self._timeout = float(self.config.ctrader_timeout_seconds)
        self._max_retries = int(self.config.ctrader_max_retries)
        self._factory = connection_factory or self._default_factory
        self._clock = clock
        self._sleep = sleep
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._limiter = limiter or RateLimiter(
            self.config.ctrader_rate_limit_per_second, clock=clock, sleep=sleep
        )
        self._connection: Connection | None = None
        self._lock = threading.RLock()
        self.connects = 0
        self.requests_sent = 0

    # --- connection lifecycle -------------------------------------------
    def _default_factory(self) -> Connection:
        return SocketConnection.connect(self._host, self._port, self._timeout)

    @property
    def account_id(self) -> int:
        raw = (self.config.ctrader_account_id or "").strip()
        if not raw.isdigit():
            raise CTraderError(
                "CTRADER_ACCOUNT_ID must be the numeric cTrader demo account id"
            )
        return int(raw)

    def _ensure_connection(self) -> Connection:
        if self._connection is not None:
            return self._connection

        connection = self._factory()
        try:
            self._authenticate(connection)
        except Exception:
            connection.close()
            raise

        self._connection = connection
        self.connects += 1
        logger.info(
            "cTrader read-only session established",
            extra={"event": "ctrader_connected"},
        )
        return connection

    def _drop_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()

    def _authenticate(self, connection: Connection) -> None:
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
        connection: Connection,
        request_type: int,
        payload: dict,
        expected_type: int,
    ) -> InboundMessage:
        message_id = f"mtaagrid-{self._clock():.6f}-{self.requests_sent}"
        frame = encode_request(request_type, payload, message_id)

        self._limiter.acquire()
        connection.send(frame)
        self.requests_sent += 1

        deadline = self._clock() + self._timeout
        while True:
            if self._clock() > deadline:
                raise CTraderTimeout(
                    f"cTrader did not answer payload {request_type} "
                    f"within {self._timeout:.0f}s"
                )
            inbound = read_frame(connection)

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

        payload = {
            "ctidTraderAccountId": self.account_id,
            "symbolId": int(symbol_id),
            "period": period,
            "count": int(limit),
            "toTimestamp": int(moment.timestamp() * 1000),
        }
        message = self.request(
            PROTO_OA_GET_TRENDBARS_REQ, payload, PROTO_OA_GET_TRENDBARS_RES
        )

        bars = message.payload.get("trendbar") or []
        if isinstance(bars, dict):
            bars = [bars]
        if not isinstance(bars, list):
            raise CTraderProtocolError("cTrader trendbar field is not a list")
        return [bar for bar in bars if isinstance(bar, dict)]

    # --- teardown --------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._drop_connection()

    def __enter__(self) -> "CTraderJSONTransport":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
