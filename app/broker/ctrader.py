"""cTrader Open API integration surface (read-only).

Design constraints:

* The adapter is **read-only**.  It exposes market data and account health
  only; there are no order, position-modification or funding methods, and
  none may be added without a deliberate product decision and broker
  authorization.
* Spotware API approval and broker permission are separate requirements.
  Until both exist, :class:`CTraderMockProvider` supplies clearly labelled
  simulated candles so the rest of the platform can be developed and tested.
* Fetching real candles needs a third opt-in, ``CTRADER_TRANSPORT_ENABLED``,
  because it opens a network session.  It is not an execution switch: the
  transport can only send application/account auth and trendbar requests.
* Tokens are held as ``SecretStr`` and never returned by :meth:`health`.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

import pandas as pd

from app.broker.ctrader_protocol import (
    CTraderAPIError,
    CTraderError,
    CTraderNotAuthorised,
    CTraderProtocolError,
    CTraderTimeout,
    CTraderTransportUnavailable,
    build_trendbars_frame,
    drop_unclosed_bars,
)
from app.broker.ctrader_transport import CTraderJSONTransport
from app.broker.ctrader_ws_transport import CTraderWebSocketTransport
from app.config import Settings, looks_like_live_host, settings
from app.market_data.base import MarketDataProvider, ProviderHealth
from app.market_data.instruments import get_instrument, normalise_symbol, normalise_timeframe
from app.market_data.quality import normalise_candles
from app.market_data.synthetic import generate_synthetic_candles

__all__ = [
    "CTraderAPIError",
    "CTraderError",
    "CTraderFeedState",
    "CTraderJSONTransport",
    "CTraderMockProvider",
    "CTraderNotAuthorised",
    "CTraderProtocolError",
    "CTraderReadOnlyProvider",
    "CTraderTimeout",
    "CTraderTransportUnavailable",
    "CTraderWebSocketTransport",
    "FEED_STATE",
]

logger = logging.getLogger(__name__)


class CTraderFeedState:
    """The last real trendbar outcome, shared by every provider instance.

    ``health()`` must answer "has this deployment actually read cTrader data?"
    not "are credentials configured?".  Because the service builds a provider
    per request, the record is process-local and shared rather than held on an
    instance that is recreated every call.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.attempts = 0
            self.successes = 0
            self.last_attempt_at: str | None = None
            self.last_success_at: str | None = None
            self.last_bar_at: str | None = None
            self.last_error: str | None = None
            self.last_symbol: str | None = None
            self.last_timeframe: str | None = None
            self.rows: int | None = None

    def record_attempt(self, symbol: str, timeframe: str) -> None:
        with self._lock:
            self.attempts += 1
            self.last_attempt_at = datetime.now(timezone.utc).isoformat()
            self.last_symbol = symbol
            self.last_timeframe = timeframe

    def record_success(self, symbol: str, timeframe: str, frame: pd.DataFrame) -> None:
        with self._lock:
            self.successes += 1
            self.last_success_at = datetime.now(timezone.utc).isoformat()
            self.last_bar_at = pd.Timestamp(frame["timestamp"].max()).isoformat()
            self.last_symbol = symbol
            self.last_timeframe = timeframe
            self.rows = int(len(frame))
            self.last_error = None

    def record_failure(self, symbol: str, timeframe: str, exc: Exception) -> None:
        with self._lock:
            self.last_attempt_at = datetime.now(timezone.utc).isoformat()
            self.last_symbol = symbol
            self.last_timeframe = timeframe
            self.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "attempts": self.attempts,
                "successes": self.successes,
                "last_attempt_at": self.last_attempt_at,
                "last_success_at": self.last_success_at,
                "last_bar_at": self.last_bar_at,
                "last_error": self.last_error,
                "last_symbol": self.last_symbol,
                "last_timeframe": self.last_timeframe,
                "rows": self.rows,
            }


FEED_STATE = CTraderFeedState()


class CTraderMockProvider(MarketDataProvider):
    """Explicit **test double** for the cTrader feed.

    No production code path constructs this: :func:`app.market_data.factory.build_provider`
    returns the real :class:`CTraderReadOnlyProvider` for ``MARKET_DATA_PROVIDER=ctrader``
    (which is verified in ``tests/test_market_data_provider_factory.py``).  It is
    kept only so unit tests can exercise the rest of the platform without a socket.
    """

    name = "ctrader-mock"
    is_synthetic = True
    description = (
        "SIMULATED cTrader feed (test double). No broker connection is made and "
        "no account data is read."
    )

    def __init__(self, config: Settings | None = None) -> None:
        self.config = config or settings

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        end: datetime | None = None,
    ) -> pd.DataFrame:
        frame = generate_synthetic_candles(symbol, timeframe, limit, end=end, source=self.name)
        return normalise_candles(frame, symbol, timeframe, source=self.name)

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            name=self.name,
            healthy=True,
            simulated=True,
            verified=False,
            detail=self.description,
        )


class CTraderReadOnlyProvider(MarketDataProvider):
    """Read-only adapter for an approved cTrader Open API application.

    Real candles are only fetched when all of the following hold: Spotware
    approval is recorded, credentials are present, the transport is explicitly
    enabled and a symbol id is configured.  Otherwise the provider fails with a
    clear error rather than pretending to be connected or generating candles of
    its own.

    AM-2: the declaration may be ``demo`` **or** ``live``.  A read places no
    order, so it does not need the money conjunction (Article 1.11) — but it is
    still environment-honest: a live declaration must use a live host, and a
    demo declaration must not, in both directions.
    """

    name = "ctrader"
    is_synthetic = False
    description = "cTrader Open API, read-only trendbars (no order capability)"
    SUPPORTS_ORDER_PLACEMENT = False
    REQUIRED_SCOPES = ("trendbars",)

    def __init__(
        self,
        config: Settings | None = None,
        transport: CTraderJSONTransport | None = None,
    ) -> None:
        self.config = config or settings
        if not self.config.ctrader_api_approved:
            raise CTraderNotAuthorised(
                "cTrader API approval is required before connecting. "
                "Keep CTRADER_API_APPROVED=false to use the mock feed."
            )
        if not self.config.ctrader_credentials_present:
            raise CTraderNotAuthorised(
                "cTrader credentials are incomplete. Set client id, client secret and access token "
                "in the environment, never in source code."
            )
        if looks_like_live_host(self.config.ctrader_host) == self.config.ctrader_is_demo:
            # AM-2 replaced the blanket demo-only refusal with the symmetric
            # rule the rest of the broker layer already applies: the host and
            # the declaration must agree.  A demo host behind a live
            # declaration is as wrong as a live host behind a demo one.
            raise CTraderNotAuthorised(
                "CTRADER_HOST and CTRADER_IS_DEMO disagree: "
                f"host={self.config.ctrader_host!r} "
                f"is_demo={self.config.ctrader_is_demo}. A live declaration needs "
                "a live proxy and a demo declaration needs a demo proxy."
            )
        self._transport = transport
        self._transport_lock = threading.Lock()

    @property
    def transport(self) -> CTraderJSONTransport | CTraderWebSocketTransport:
        """The lazily created transport, gated by an explicit network opt-in."""

        if not self.config.ctrader_transport_enabled:
            raise CTraderTransportUnavailable(
                "The cTrader read-only transport is disabled. Set "
                "CTRADER_TRANSPORT_ENABLED=true only after Spotware approval and broker "
                "permission; it can request trendbars and nothing else."
            )
        with self._transport_lock:
            if self._transport is None:
                self._transport = self._build_transport()
        return self._transport

    def _build_transport(self) -> CTraderJSONTransport | CTraderWebSocketTransport:
        """Pick the wire format.

        Spotware serves JSON only over the WebSocket endpoint (5036); JSON on
        the protobuf port (5035) is dropped by the proxy.  ``socket`` is kept
        for the protobuf-framed path and for injected test transports.
        """

        if self.config.ctrader_transport_kind == "websocket":
            return CTraderWebSocketTransport(self.config)
        return CTraderJSONTransport(self.config)

    def _symbol_id(self, symbol: str) -> int:
        try:
            mapping = self.config.ctrader_symbol_map
        except ValueError as exc:
            raise CTraderError(f"Invalid CTRADER_SYMBOL_IDS: {exc}") from exc
        symbol_id = mapping.get(symbol)
        if symbol_id is None:
            raise CTraderError(
                f"No cTrader symbol id configured for {symbol}. Set CTRADER_SYMBOL_IDS "
                'using ids from your broker symbol list, e.g. "EURUSD=1,GBPUSD=2".'
            )
        return symbol_id

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        end: datetime | None = None,
    ) -> pd.DataFrame:
        symbol = normalise_symbol(symbol)
        timeframe = normalise_timeframe(timeframe)
        if limit < 1:
            raise ValueError("limit must be at least 1")

        symbol_id = self._symbol_id(symbol)
        FEED_STATE.record_attempt(symbol, timeframe)
        try:
            transport = self.transport
            bars = transport.get_trendbars(symbol_id, timeframe, limit=limit, end=end)

            digits = get_instrument(symbol).digits
            frame = build_trendbars_frame(bars, symbol, timeframe, self.name, digits)
            frame = drop_unclosed_bars(frame, timeframe, datetime.now(timezone.utc))
            if frame.empty:
                raise CTraderError(
                    f"cTrader returned no closed {symbol} {timeframe} candles. "
                    "Check the symbol id and period; no candles are fabricated."
                )
        except Exception as exc:
            FEED_STATE.record_failure(symbol, timeframe, exc)
            raise

        normalised = normalise_candles(frame, symbol, timeframe, source=self.name)
        FEED_STATE.record_success(symbol, timeframe, normalised)

        logger.info(
            "Fetched cTrader trendbars",
            extra={
                "symbol": symbol,
                "timeframe": timeframe,
                "event": "ctrader_trendbars",
            },
        )
        return normalised

    def token_status(self) -> dict:
        expires_at = self.config.ctrader_token_expires_at
        if expires_at is None:
            return {"token_valid": None, "token_expires_in_seconds": None}
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        remaining = int((expires_at - datetime.now(timezone.utc)).total_seconds())
        return {"token_valid": remaining > 0, "token_expires_in_seconds": remaining}

    def close(self) -> None:
        """Close the lazily created transport, if one was opened."""

        with self._transport_lock:
            transport, self._transport = self._transport, None
        if transport is not None:
            transport.close()

    def health(self) -> ProviderHealth:
        """Report genuine feed state, never configuration-based optimism."""

        token = self.token_status()
        state = FEED_STATE.snapshot()
        timeframe = state["last_timeframe"] or self.config.default_timeframe
        limit = self.config.max_bar_age_minutes(timeframe)
        age_minutes: float | None = None
        if state["last_bar_at"]:
            try:
                last = datetime.fromisoformat(state["last_bar_at"])
                if last.tzinfo is None:
                    last = last.replace(tzinfo=timezone.utc)
                age_minutes = round(
                    (datetime.now(timezone.utc) - last).total_seconds() / 60.0, 1
                )
            except ValueError:  # pragma: no cover - defensive
                age_minutes = None
        verified = state["successes"] > 0
        fresh = bool(verified and age_minutes is not None and age_minutes <= limit)

        if not self.config.ctrader_transport_enabled:
            healthy = False
            detail = (
                "cTrader is configured but NOT verified: the read-only transport is "
                "disabled (CTRADER_TRANSPORT_ENABLED=false)."
            )
        elif not verified:
            healthy = False
            detail = (
                "cTrader is configured but NOT verified: no genuine trendbars have "
                "been fetched yet."
            )
            if state["last_error"]:
                detail += f" Last attempt failed: {state['last_error']}"
        else:
            healthy = fresh
            detail = (
                f"Genuine cTrader trendbars: last {state['last_symbol']} "
                f"{state['last_timeframe']} bar {state['last_bar_at']} "
                f"({age_minutes}m old, limit {limit:.0f}m)."
            )
            if not fresh:
                detail += " The feed is stale; trading must not rely on it."

        return ProviderHealth(
            name=self.name,
            healthy=healthy,
            simulated=False,
            detail=detail,
            token_valid=token["token_valid"],
            token_expires_in_seconds=token["token_expires_in_seconds"],
            verified=verified,
            last_bar_at=state["last_bar_at"],
            last_success_at=state["last_success_at"],
            last_attempt_at=state["last_attempt_at"],
            last_error=state["last_error"],
            transport=self.config.ctrader_transport_kind,
            last_symbol=state["last_symbol"],
            last_timeframe=state["last_timeframe"],
            rows=state["rows"],
            fresh=fresh,
            age_minutes=age_minutes,
        )
