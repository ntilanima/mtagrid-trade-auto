"""A quote feed that is read-only by construction.

The console had no way to read a live bid/ask: the only spot subscription in the codebase
lived inside the cTrader *execution* transport, cached in memory, and reachable by no
endpoint. The Live Market page therefore showed stored bar closes and called itself live.

This service opens a **read-only** cTrader session (same protocol, ``read_only=True``), asks
the broker for spots, and keeps the newest bid/ask per symbol in memory. Three rules:

* it never places, amends, closes or cancels anything — the transport refuses those calls
  in read-only mode, so the guarantee does not depend on this module's discipline;
* it starts and stops when the operator says so, because opening a broker session is an
  action, not a side effect of visiting a page;
* every answer states whether a quote is live, how old it is, and why there is none — a
  closed market, a missing session, or a broker that has not ticked yet. It never
  interpolates, and never reuses a bar close as a bid.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.config import Settings, settings

logger = logging.getLogger(__name__)

#: A quote older than this is reported as stale rather than shown as current. The
#: transport's own cache TTL is 5 s; this is the "would I act on it" threshold.
QUOTE_STALE_AFTER_SECONDS = 15.0


def _announce(event: str, message: str, **fields: Any) -> None:
    """Announce a feed lifecycle change. Never fails the start or the stop."""

    try:
        from app.observability.notifications import notify_async

        notify_async(event, message, **fields)
    except Exception:  # pragma: no cover - observability is optional
        logger.debug("quote feed change could not be announced", exc_info=False)


@dataclass
class QuoteState:
    """Everything the API may report. Nothing here is inferred."""

    running: bool = False
    connected: bool = False
    symbols: list[str] = field(default_factory=list)
    quotes: dict[str, dict[str, Any]] = field(default_factory=dict)
    error: str | None = None
    error_code: str | None = None
    started_at: float | None = None
    last_tick_at: float | None = None
    broker: str = "ctrader"

    def snapshot(self) -> dict[str, Any]:
        now = time.time()

        def describe(quote: dict[str, Any]) -> dict[str, Any]:
            age = max(0.0, now - float(quote["at"]))
            return {
                "bid": quote["bid"],
                "ask": quote["ask"],
                "spread": round(float(quote["ask"]) - float(quote["bid"]), 8),
                "at": quote["at"],
                "age_seconds": round(age, 1),
                "stale": age > QUOTE_STALE_AFTER_SECONDS,
            }

        quotes = {symbol: describe(quote) for symbol, quote in self.quotes.items()}
        return {
            "broker": self.broker,
            "running": self.running,
            "connected": self.connected,
            "symbols": list(self.symbols),
            "quotes": quotes,
            "count": len(quotes),
            "stale": sum(1 for item in quotes.values() if item["stale"]),
            "error": self.error,
            "error_code": self.error_code,
            "started_at": self.started_at,
            "last_tick_at": self.last_tick_at,
            "quote_stale_after_seconds": QUOTE_STALE_AFTER_SECONDS,
            #: Said on every response so a consumer cannot present a bid as an account
            #: balance or a bar close as a quote.
            "read_only": True,
            "note": (
                "Live bid/ask from the cTrader demo session, held in memory. Read-only: this "
                "session cannot place, amend, close or cancel an order."
            ),
        }

class QuoteService:
    """Owns one read-only session and one thread; start and stop are explicit."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        transport_factory: Callable[[], Any] | None = None,
        interval_seconds: float = 1.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config or settings
        self._transport_factory = transport_factory
        self.interval_seconds = max(0.25, float(interval_seconds))
        self.clock = clock
        self.state = QuoteState()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._transport: Any = None

    # --- lifecycle ----------------------------------------------------
    def start(self, symbols: list[str] | None = None) -> dict[str, Any]:
        """Open the session and begin subscribing. Idempotent while running."""

        with self._lock:
            if self.state.running:
                return self.state.snapshot()
            wanted = [str(symbol).upper() for symbol in (symbols or self.config.symbol_list)]
            self.state = QuoteState(
                running=True,
                symbols=wanted,
                started_at=self.clock(),
                broker="ctrader",
            )
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, args=(wanted,), name="quote-feed", daemon=True
            )
            self._thread.start()
            _announce(
                "quote_feed_started",
                f"read-only quote feed started for {', '.join(wanted)}",
                symbols=",".join(wanted)[:200],
                read_only=True,
            )
            return self.state.snapshot()

    def stop(self) -> dict[str, Any]:
        """Close the session. Safe to call when nothing is running."""

        with self._lock:
            was_running = self.state.running
            self._stop.set()
            thread = self._thread
            transport = self._transport
            self._thread = None
            self._transport = None

        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        if transport is not None:
            try:
                transport.shutdown()
            except Exception:  # noqa: BLE001 - a closing failure is not a trade
                logger.warning("Quote feed: shutdown failed", exc_info=True)

        with self._lock:
            self.state.running = False
            self.state.connected = False
            if was_running:
                logger.info("Quote feed stopped", extra={"symbols": self.state.symbols})
            snapshot = self.state.snapshot()
        if was_running:
            _announce(
                "quote_feed_stopped",
                "read-only quote feed stopped; no bid or ask is available until it is started again",
                read_only=True,
            )
        return snapshot

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.state.snapshot()

    # --- the loop -----------------------------------------------------
    def _make_transport(self) -> Any:
        if self._transport_factory is not None:
            return self._transport_factory()
        from app.broker.ctrader_execution_transport import CTraderWebSocketExecutionBackend

        #: ``read_only=True`` is the point: the session can read spots and cannot trade,
        #: whatever this module asks it to do later.
        return CTraderWebSocketExecutionBackend(self.config, read_only=True)

    def _resolve(self, transport: Any, symbols: list[str]) -> dict[str, int]:
        """Symbol name to broker id, from the session's own symbol list.

        The transport reports the broker's own spelling (``symbolName``), which is also
        what ``CTRADER_SYMBOL_IDS`` is keyed by — so a requested ``EURUSD`` matches only
        if the session was configured for it. A missing symbol is a stated reason, not an
        empty feed.
        """

        records = transport.symbol_records()
        by_name: dict[str, int] = {}
        for symbol_id, record in records.items():
            name = str(record.get("symbolName") or record.get("name") or "").upper()
            if name:
                by_name[name] = int(symbol_id)
        missing = [symbol for symbol in symbols if symbol not in by_name]
        if missing:
            available = ", ".join(sorted(by_name)) or "none"
            raise LookupError(
                f"the broker session has no symbol id for {', '.join(missing)} "
                f"(configured: {available}); set CTRADER_SYMBOL_IDS to include it"
            )
        return {symbol: by_name[symbol] for symbol in symbols}

    def _record(self, symbol: str, bid: float, ask: float) -> None:
        with self._lock:
            now = self.clock()
            self.state.quotes[symbol] = {"bid": float(bid), "ask": float(ask), "at": now}
            self.state.last_tick_at = now

    def _fail(self, exc: Exception) -> None:
        with self._lock:
            self.state.connected = False
            self.state.error = str(exc)
            self.state.error_code = str(getattr(exc, "code", "QUOTE_FEED_ERROR"))

    def _run(self, symbols: list[str]) -> None:
        transport = None
        try:
            transport = self._make_transport()
            with self._lock:
                self._transport = transport
            transport.connect()
            ids = self._resolve(transport, symbols)
            with self._lock:
                self.state.connected = True
                self.state.error = None
                self.state.error_code = None

            while not self._stop.is_set():
                for symbol in symbols:
                    if self._stop.is_set():
                        break
                    try:
                        quote = transport.quote(ids[symbol])
                    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
                        #: One symbol failing (no tick yet, or a rejection) must not kill
                        #: the feed for the others.
                        logger.warning(
                            "Quote feed: %s failed",
                            symbol,
                            extra={"code": getattr(exc, "code", None)},
                        )
                        self._fail(exc)
                        continue
                    self._record(symbol, quote["bid"], quote["ask"])
                self._stop.wait(self.interval_seconds)
        except Exception as exc:  # noqa: BLE001 - the caller reads this from state
            logger.warning("Quote feed stopped: %s", exc)
            self._fail(exc)
        finally:
            if transport is not None:
                try:
                    transport.shutdown()
                except Exception:  # noqa: BLE001
                    logger.warning("Quote feed: shutdown failed", exc_info=True)
            with self._lock:
                self.state.connected = False
                self.state.running = False

#: One process-wide feed: the console polls it, and only an operator start opens a session.
quotes = QuoteService()
