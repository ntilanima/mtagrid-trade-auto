"""The one broker interface every adapter implements.

MT5 and cTrader are wire-completely different, but the strategy, risk and
execution layers only ever see this interface.  Broker-specific rules are
enforced in :meth:`BrokerAdapter.submit_order` *before* an adapter is called,
so an order can never reach a broker with a volume the broker rejects or with
a stop inside its minimum distance.

Adding an adapter means implementing the abstract methods below.  Adding an
order *method* to a read-only adapter is not the extension point and is not
done: execution adapters live beside the read-only market-data providers.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

from app.broker.errors import (
    BrokerConnectionError,
    BrokerRejected,
    ExecutionDisabled,
)
from app.broker.models import (
    AccountInfo,
    Environment,
    InstrumentSpec,
    OrderRequest,
    OrderResult,
    OrderType,
    PendingOrder,
    Position,
    Quote,
    TradeRecord,
)

__all__ = ["BrokerAdapter"]


class BrokerAdapter(ABC):
    """Common execution surface for MT5 and cTrader."""

    #: Stable adapter name used in logs, ledgers and routing.
    name: str = "broker"
    #: An adapter that may never place an order declares it here instead of
    #: silently accepting one.
    SUPPORTS_ORDER_SUBMISSION: bool = True

    # --- connection ---------------------------------------------------
    @property
    @abstractmethod
    def environment(self) -> Environment:
        """The broker-side account type this adapter is connected to."""

    @property
    @abstractmethod
    def is_connected(self) -> bool: ...

    @abstractmethod
    def connect(self) -> AccountInfo:
        """Authenticate and return the account snapshot."""

    @abstractmethod
    def disconnect(self) -> None: ...

    # --- discovery ----------------------------------------------------
    @abstractmethod
    def account_info(self) -> AccountInfo: ...

    def refresh_account(self) -> AccountInfo:
        """Re-read the account snapshot.

        ``account_info`` may be cached from connect time; adapters whose
        balance moves when a position closes override this so realised P&L is
        measured against the broker's current balance.
        """

        return self.account_info()

    @abstractmethod
    def instruments(self) -> dict[str, InstrumentSpec]:
        """Every application symbol this adapter can trade, keyed by symbol."""

    @abstractmethod
    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]: ...

    @abstractmethod
    def positions(self) -> list[Position]: ...

    @abstractmethod
    def pending_orders(self) -> list[PendingOrder]: ...

    # --- order submission --------------------------------------------
    @abstractmethod
    def _submit(self, request: OrderRequest) -> OrderResult:
        """Send a pre-validated request.  Only :meth:`submit_order` calls this."""

    @abstractmethod
    def modify_position(
        self,
        position_id: str,
        *,
        stop_price: float | None = None,
        target_price: float | None = None,
    ) -> OrderResult: ...

    @abstractmethod
    def close_position(
        self, position_id: str, volume: float | None = None
    ) -> OrderResult: ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> OrderResult: ...

    @abstractmethod
    def order_result(self, client_order_id: str) -> OrderResult | None:
        """The broker's view of an order, or ``None`` when it is unknown."""

    # --- shared helpers ----------------------------------------------
    def instrument(self, symbol: str) -> InstrumentSpec:
        key = (symbol or "").strip().upper()
        spec = self.instruments().get(key)
        if spec is None:
            raise BrokerRejected(
                f"{key or symbol!r} is not tradeable on {self.name}; the adapter "
                "does not guess a contract specification",
                code="UNKNOWN_INSTRUMENT",
            )
        return spec

    def quote(self, symbol: str) -> Quote:
        quotes = self.quotes([symbol])
        quote = quotes.get(symbol.strip().upper())
        if quote is None:
            raise BrokerConnectionError(
                f"{self.name} returned no quote for {symbol}"
            )
        return quote

    def submit_order(self, request: OrderRequest) -> OrderResult:
        """Validate ``request`` against the broker and submit it.

        The checks run here, not in each adapter, so both brokers enforce the
        same preconditions even if a bracket is built by a different caller.
        """

        if not self.SUPPORTS_ORDER_SUBMISSION:
            raise ExecutionDisabled(
                f"{self.name} cannot submit orders; it is a read-only adapter."
            )
        if not self.is_connected:
            raise BrokerConnectionError(
                f"{self.name} is not connected; no order was submitted."
            )

        spec = self.instrument(request.symbol)
        if spec.trade_mode != "full":
            raise BrokerRejected(
                f"{request.symbol} is not tradeable on {self.name} "
                f"(trade mode {spec.trade_mode})",
                code="SYMBOL_NOT_TRADEABLE",
            )

        volume = spec.normalise_volume(request.volume)
        if volume <= 0:
            raise BrokerRejected(
                f"volume {request.volume:.4f} is below the {spec.volume_min} "
                f"minimum on {self.name}",
                code="VOLUME_TOO_SMALL",
            )
        if abs(volume - float(request.volume)) > 1e-9:
            raise BrokerRejected(
                f"volume {request.volume:.4f} is not a multiple of the "
                f"{spec.volume_step} step on {self.name}",
                code="VOLUME_STEP",
            )

        reference = request.entry_reference
        if reference is None:  # pragma: no cover - OrderRequest forbids it
            raise BrokerRejected(
                "a reference price is required before submission",
                code="NO_REFERENCE_PRICE",
            )
        violation = spec.stop_distance_violation(reference, request.stop_price)
        if violation is not None:
            raise BrokerRejected(violation, code="STOP_TOO_CLOSE")

        return self._submit(request)

    def submit_market_order(self, request: OrderRequest) -> OrderResult:
        if request.order_type is not OrderType.MARKET:
            raise ValueError("submit_market_order requires a market order request")
        return self.submit_order(request)

    def submit_pending_order(self, request: OrderRequest) -> OrderResult:
        if request.order_type is OrderType.MARKET:
            raise ValueError("submit_pending_order requires a limit or stop request")
        return self.submit_order(request)

    def set_stop_loss(self, position_id: str, price: float) -> OrderResult:
        return self.modify_position(position_id, stop_price=price)

    def set_take_profit(self, position_id: str, price: float) -> OrderResult:
        return self.modify_position(position_id, target_price=price)

    def positions_for(self, symbol: str) -> list[Position]:
        key = symbol.strip().upper()
        return [position for position in self.positions() if position.symbol == key]

    def open_exposure(self) -> float:
        """Total open volume per symbol, used for exposure limits."""

        return float(sum(position.volume for position in self.positions()))

    def unprotected_positions(self) -> list[Position]:
        return [position for position in self.positions() if not position.protected]

    def trade_history(self, days: int = 7) -> list[TradeRecord]:
        """Closed deals with the realised money the broker reported.

        Optional: an adapter that cannot answer returns nothing rather than
        guessing, and the caller keeps ``None`` for each unknown amount.
        """

        return []

    def health(self) -> dict[str, Any]:
        """A best-effort diagnostic snapshot.

        Never raises and never invents a healthy state: an adapter that cannot
        answer is reported unhealthy rather than assumed to be fine. Adapters
        that can reach further (a bridge, a read-only feed) override this and
        add their own ``state`` value.
        """

        try:
            connected = bool(self.is_connected)
            environment = self.environment.value
        except Exception:  # pragma: no cover - defensive
            connected = False
            environment = "unknown"
        return {
            "broker": self.name,
            "connected": connected,
            "healthy": connected,
            "simulated": False,
            "environment": environment,
            "state": "connected" if connected else "disconnected",
            #: The console renders ``detail`` when an adapter reports one. MT5 overrides
            #: this method and always had one; cTrader inherited this version and reported
            #: a bare state. The wording says **execution** on purpose: a deployment can
            #: hold an open read-only account session while this adapter has none, and the
            #: page shows both — "no broker session is open" contradicted itself there.
            "detail": (
                "this adapter holds an execution session"
                if connected
                else (
                    "no execution session is open: this adapter sends nothing until one is "
                    "opened (a read-only account session is a separate transport)"
                )
            ),
        }

