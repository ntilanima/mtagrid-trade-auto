"""A broker adapter whose broker is this account's own paper ledger.

A ``paper`` account should behave like a demo account: an engine evaluates the
closed bar, the shared risk gate sizes the trade, the exposure cap applies, the
ledger reserves the intent — and then the order *fills*, because the adapter at
the end of the chain is this one instead of a socket.

What it does not do is pretend to be a broker:

* there is no session, no credential and no network call;
* every price comes from a stored candle plus the **configured** spread, and a
  symbol with no candle is refused rather than quoted at an invented price;
* the contract specification, lot grid and stop distance come from the
  instrument table and settings, never from a literal;
* the account id, currency, leverage and symbols come from the registry row, so
  two paper accounts can never spend each other's money;
* ``health()`` says ``simulated`` and names the ledger, so no console can read
  it as a broker connection.

It is the only class in the build that reports ``simulated: true`` while
accepting orders, and that is the point: it is a ledger. The alternative — a
paper engine that records a signal and stops — is what this replaces.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from sqlalchemy.orm import Session

from app.broker.base import BrokerAdapter
from app.broker.errors import BrokerRejected
from app.broker.models import (
    AccountInfo,
    Environment,
    InstrumentSpec,
    OrderRequest,
    OrderResult,
    OrderSide,
    OrderStatus,
    OrderType,
    PendingOrder,
    Position,
    Quote,
    TradeRecord,
)
from app.config import Settings, settings
from app.db.database import SessionLocal
from app.market_data.instruments import SUPPORTED_SYMBOLS, get_instrument, normalise_symbol
from app.paper.ledger import LedgerError, PaperLedger

__all__ = ["PaperExecutionAdapter"]

logger = logging.getLogger(__name__)


class PaperExecutionAdapter(BrokerAdapter):
    """BrokerAdapter over one account's simulated ledger."""

    name = "paper"
    SUPPORTS_ORDER_SUBMISSION = True

    def __init__(
        self,
        account: Mapping[str, Any],
        config: Settings | None = None,
        *,
        session_factory: Any | None = None,
    ) -> None:
        self.account = dict(account)
        self.config = config or settings
        self._session_factory = session_factory or SessionLocal
        self._connected = False
        self._info: AccountInfo | None = None
        #: The engine tells this adapter which timeframe/strategy/risk the next
        #: order belongs to; nothing is parsed out of an id string.
        self._context: dict[str, Any] = {}
        #: Quotes come from stored candles, so the adapter needs a timeframe even
        #: before an order exists: the account's own first timeframe, else the
        #: deployment's default.
        declared = list(self.account.get("timeframes") or [])
        self.timeframe = (
            str(declared[0]).upper()
            if declared
            else str(self.config.default_timeframe).upper()
        )

    # --- identity ------------------------------------------------------
    @property
    def trading_account_id(self) -> str:
        return str(self.account.get("id") or "")

    @property
    def symbols(self) -> list[str]:
        """The application symbols this account trades — from its own row."""

        declared = [
            normalise_symbol(symbol) for symbol in (self.account.get("symbols") or [])
        ]
        chosen = declared or [normalise_symbol(symbol) for symbol in SUPPORTED_SYMBOLS]
        seen: list[str] = []
        for symbol in chosen:
            if symbol not in seen:
                seen.append(symbol)
        return seen

    @property
    def leverage(self) -> float:
        try:
            return float(self.account.get("leverage") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @contextmanager
    def _ledger(self) -> Iterator[PaperLedger]:
        session: Session = self._session_factory()
        try:
            yield PaperLedger(session, self.account, self.config)
        finally:
            session.close()

    def _settled(self) -> None:
        """Settle and publish before anything reads the book."""

        with self._ledger() as ledger:
            ledger.settle()
            ledger.publish()

    # --- connection ----------------------------------------------------
    @property
    def environment(self) -> Environment:
        #: A ledger has no live mode. It is a simulated account in the same sense
        #: a demo terminal is, and every surface labels it PAPER.
        return Environment.DEMO

    @property
    def is_connected(self) -> bool:
        return self._connected

    def connect(self) -> AccountInfo:
        self._connected = True
        self._info = self.account_info()
        logger.info(
            "Paper ledger attached",
            extra={
                "event": "paper_adapter_connect",
                "account": self.trading_account_id,
                "symbols": len(self.symbols),
            },
        )

    # --- discovery -----------------------------------------------------
    def account_info(self) -> AccountInfo:
        self._settled()
        with self._ledger() as ledger:
            balance = ledger.balance()
            equity = ledger.equity()
            currency = ledger.currency
            margin_used = ledger.used_margin()
            free_margin = ledger.free_margin()
        info = AccountInfo(
            broker=self.name,
            account_id=self.trading_account_id,
            currency=currency,
            balance=balance,
            equity=equity,
            #: Simulated margin, calculated from this ledger's own positions and
            #: the account's declared leverage.  It is not a broker reading, but
            #: it is a real calculation rather than an unreported value.
            margin_available=free_margin,
            margin_used=margin_used,
            leverage=self.leverage,
            environment=Environment.DEMO,
            is_demo=True,
            server=f"{self.name} ledger",
            equity_source="balance+unrealised",
        )
        self._info = info
        return info

    def refresh_account(self) -> AccountInfo:
        return self.account_info()

    def instruments(self) -> dict[str, InstrumentSpec]:
        """Broker-shaped specs, built from the instrument table and settings."""

        specs: dict[str, InstrumentSpec] = {}
        for symbol in self.symbols:
            instrument = get_instrument(symbol)
            specs[symbol] = InstrumentSpec(
                broker=self.name,
                symbol=symbol,
                broker_symbol=symbol,
                digits=instrument.digits,
                pip_size=instrument.pip_size,
                contract_size=float(instrument.contract_size),
                volume_min=float(self.config.min_lot_size),
                volume_max=float(self.config.max_lot_size),
                volume_step=float(self.config.lot_step),
                min_stop_distance=0.0,
                stop_distance_step=0.0,
                trade_mode="full",
            )
        return specs

    def _timeframe(self) -> str:
        return str(self._context.get("timeframe") or self.timeframe).upper()

    def quote_for(self, symbol: str, timeframe: str) -> Quote:
        """A paper quote for one named timeframe.

        The adapter's default context is the account's first timeframe; a D1
        signal must not be priced from an M1 close. Callers that know the
        timeframe (position marks, order admission) use this method.
        """

        with self._ledger() as ledger:
            try:
                bid, ask = ledger.quote(symbol, timeframe)
            except LedgerError as exc:
                raise BrokerRejected(str(exc), code=exc.code) from exc
        return Quote(symbol=normalise_symbol(symbol), bid=bid, ask=ask)

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        """Bid/ask from the newest stored close for the active order context."""

        quotes: dict[str, Quote] = {}
        with self._ledger() as ledger:
            for raw in symbols:
                symbol = normalise_symbol(raw)
                try:
                    bid, ask = ledger.quote(symbol, self._timeframe())
                except LedgerError as exc:
                    # No candle is not a price: refuse rather than invent one.
                    logger.warning(
                        "Paper quote refused",
                        extra={
                            "event": "paper_quote_refused",
                            "account": self.trading_account_id,
                            "symbol": symbol,
                            "code": exc.code,
                        },
                    )
                    raise BrokerRejected(str(exc), code=exc.code) from exc
                quotes[symbol] = Quote(symbol=symbol, bid=bid, ask=ask)
        return quotes

    def positions(self) -> list[Position]:
        self._settled()
        positions: list[Position] = []
        with self._ledger() as ledger:
            for row in ledger.positions():
                mark = ledger.mark(row.symbol, row.timeframe)
                positions.append(
                    Position(
                        broker=self.name,
                        position_id=str(row.id),
                        symbol=row.symbol,
                        side=OrderSide.BUY
                        if str(row.direction).upper() == "BUY"
                        else OrderSide.SELL,
                        volume=float(row.lots),
                        entry_price=float(row.entry_price),
                        stop_price=float(row.stop_price) or None,
                        target_price=float(row.target_price) or None,
                        opened_at=row.opened_at,
                        unrealised_pnl=0.0
                        if mark is None
                        else ledger.unrealised(row, mark),
                        comment=f"{row.strategy} {row.timeframe}".strip(),
                        raw={"timeframe": row.timeframe, "strategy": row.strategy},
                    )
                )
        return positions

    def pending_orders(self) -> list[PendingOrder]:
        """This ledger's live limit/stop orders, in broker shape."""

        with self._ledger() as ledger:
            rows = ledger.pending_orders()
        return [
            PendingOrder(
                broker=self.name,
                order_id=str(row.id),
                symbol=row.symbol,
                side=OrderSide.BUY if row.direction == "BUY" else OrderSide.SELL,
                order_type=OrderType(str(row.order_type).lower()),
                volume=float(row.volume),
                price=float(row.requested_price),
                stop_price=float(row.stop_price) or None,
                target_price=float(row.target_price) or None,
                created_at=row.created_at,
                comment=f"{row.strategy} {row.timeframe} (simulated)".strip(),
            )
            for row in rows
        ]

    def disconnect(self) -> None:
        self._connected = False
        self._info = None
        logger.info(
            "Paper ledger detached",
            extra={"event": "paper_adapter_disconnect", "account": self.trading_account_id},
        )


    # --- order submission ---------------------------------------------
    def attach_order_context(self, **context: Any) -> None:
        """The seam :class:`AccountExecutionEngine` uses before an order.

        A broker adapter ignores it (the wire carries this in the payload); the
        ledger needs it because its rows store the timeframe, the strategy and
        the risk this fill belongs to, and none of that is derivable from the
        order id without parsing a string.
        """

        self._context = {**self._context, **context}

    def _submit(self, request: OrderRequest) -> OrderResult:
        symbol = normalise_symbol(request.symbol)
        timeframe = self._context.get("timeframe") or self.timeframe
        strategy = self._context.get("strategy") or request.strategy
        risk_amount = float(self._context.get("risk_amount") or 0.0)
        bar_time = self._context.get("bar_time")

        if request.order_type is not OrderType.MARKET:
            with self._ledger() as ledger:
                try:
                    order = ledger.place_pending(
                        request,
                        timeframe=timeframe,
                        strategy=strategy,
                        risk_amount=risk_amount,
                        bar_time=bar_time,
                    )
                except LedgerError as exc:
                    raise BrokerRejected(str(exc), code=exc.code) from exc
            return OrderResult(
                broker=self.name,
                client_order_id=request.client_order_id,
                status=OrderStatus.SUBMITTED,
                accepted=True,
                broker_order_id=str(order.id),
                filled_volume=0.0,
                average_price=None,
                code="PAPER_PENDING",
                message=("simulated pending order placed; the ledger sweeps it against "
                         "stored bars"),
                commission=None,
                swap=None,
                profit=None,
                raw={"order_id": order.id, "ledger": "paper", "pending": True},
            )

        with self._ledger() as ledger:
            try:
                bid, ask = ledger.quote(symbol, timeframe)
            except LedgerError as exc:
                raise BrokerRejected(str(exc), code=exc.code) from exc
            slip = ledger.slippage_price(symbol)
            #: Buy at the ask, sell at the bid, and apply configured slippage
            #: against the trader.  A simulated fill is never better than the
            #: quote it came from.
            entry = (ask + slip) if request.side is OrderSide.BUY else (bid - slip)
            allowed, why = ledger.can_open(symbol, float(request.volume), entry)
            if not allowed:
                raise BrokerRejected(why, code="INSUFFICIENT_MARGIN")
            position = ledger.open_from(
                request,
                timeframe=timeframe,
                strategy=strategy,
                risk_amount=risk_amount,
                bar_time=bar_time,
                entry_price=entry,
                slippage=slip,
            )
            ledger.publish()
        return OrderResult(
            broker=self.name,
            client_order_id=request.client_order_id,
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id=str(position.id),
            filled_volume=float(request.volume),
            average_price=float(position.entry_price),
            code="PAPER_FILL",
            message="simulated fill in this account's paper ledger",
            commission=float(position.commission or 0.0),
            swap=None,
            profit=None,
            raw={
                "position_id": position.id,
                "ledger": "paper",
                "slippage": round(slip, 8),
                "latency_ms": self.config.paper_execution_latency_ms,
            },
        )


    def modify_position(
        self,
        position_id: str,
        *,
        stop_price: float | None = None,
        target_price: float | None = None,
    ) -> OrderResult:
        with self._ledger() as ledger:
            try:
                record = ledger.modify_position(
                    position_id, stop_price=stop_price, target_price=target_price
                )
            except LedgerError as exc:
                raise BrokerRejected(str(exc), code=exc.code) from exc
            ledger.publish()
        return OrderResult(
            broker=self.name,
            client_order_id=f"modify:{position_id}",
            status=OrderStatus.SUBMITTED,
            accepted=True,
            broker_order_id=str(record.id),
            filled_volume=0.0,
            code="PAPER_AMENDED",
            message="bracket amended in the paper ledger",
        )

    def close_position(
        self, position_id: str, volume: float | None = None
    ) -> OrderResult:
        with self._ledger() as ledger:
            try:
                trade = ledger.close_position(
                    position_id, volume=volume, reason="MANUAL"
                )
            except LedgerError as exc:
                raise BrokerRejected(str(exc), code=exc.code) from exc
            remaining = [
                row for row in ledger.positions() if str(row.id) == str(position_id)
            ]
            ledger.publish()
        partial = bool(remaining)
        return OrderResult(
            broker=self.name,
            client_order_id=f"close:{position_id}",
            status=OrderStatus.PARTIAL if partial else OrderStatus.FILLED,
            accepted=True,
            broker_order_id=str(position_id),
            filled_volume=float(trade.lots),
            average_price=float(trade.exit_price),
            code="PAPER_PARTIAL_CLOSE" if partial else "PAPER_CLOSE",
            message=(
                f"partially closed in the paper ledger ({trade.exit_reason}); "
                f"{remaining[0].lots if remaining else 0} lots remain"
                if partial
                else f"closed in the paper ledger ({trade.exit_reason})"
            ),
            commission=float(trade.commission or 0.0),
            swap=float(trade.swap or 0.0),
            profit=float(trade.pnl),
            raw={"trade_id": trade.id, "ledger": "paper", "partial": partial},
        )

    def cancel_order(self, order_id: str) -> OrderResult:
        with self._ledger() as ledger:
            try:
                order = ledger.cancel_order(order_id)
            except LedgerError as exc:
                raise BrokerRejected(str(exc), code=exc.code) from exc
        return OrderResult(
            broker=self.name,
            client_order_id=f"cancel:{order.id}",
            status=OrderStatus.CANCELLED,
            accepted=True,
            broker_order_id=str(order.id),
            filled_volume=0.0,
            code="PAPER_CANCELLED",
            message="pending order cancelled in the paper ledger",
        )

    def order_result(self, client_order_id: str) -> OrderResult | None:
        """Look up a pending order by its client id, or ``None`` when unknown."""

        with self._ledger() as ledger:
            order = ledger.order_by_client_id(client_order_id)
            if order is None:
                return None
            status = {
                "PENDING": OrderStatus.SUBMITTED,
                "FILLED": OrderStatus.FILLED,
                "CANCELLED": OrderStatus.CANCELLED,
                "REJECTED": OrderStatus.REJECTED,
            }.get(str(order.status).upper(), OrderStatus.UNKNOWN)
            return OrderResult(
                broker=self.name,
                client_order_id=order.client_order_id,
                status=status,
                accepted=status is not OrderStatus.REJECTED,
                broker_order_id=str(order.id),
                filled_volume=float(order.volume)
                if status is OrderStatus.FILLED
                else 0.0,
                average_price=float(order.requested_price)
                if status is OrderStatus.FILLED
                else None,
                code=f"PAPER_{str(order.status).upper()}",
                message="simulated pending order",
                raw={"order_id": order.id, "ledger": "paper", "pending": True},
            )

    def trade_history(self, days: int = 7) -> list[TradeRecord]:
        """Closed paper trades, in the broker's deal shape.

        ``profit`` is the ledger's **net** figure and the cost components are
        ``None`` because the ledger does not store them separately: a total that
        invented its parts would be worse than one that says "unknown".
        """

        cutoff = datetime.now(timezone.utc).timestamp() - max(1, int(days)) * 86_400
        records: list[TradeRecord] = []
        with self._ledger() as ledger:
            for trade in ledger.trades(limit=1000):
                closed_at = trade.closed_at
                if closed_at is not None and closed_at.tzinfo is None:
                    closed_at = closed_at.replace(tzinfo=timezone.utc)
                if closed_at is not None and closed_at.timestamp() < cutoff:
                    continue
                records.append(
                    TradeRecord(
                        broker=self.name,
                        position_id=str(trade.position_id or trade.id),
                        symbol=trade.symbol,
                        side=OrderSide.BUY
                        if str(trade.direction).upper() == "BUY"
                        else OrderSide.SELL,
                        volume=float(trade.lots),
                        price=float(trade.exit_price),
                        profit=float(trade.pnl),
                        commission=None,
                        swap=None,
                        fee=None,
                        closed=True,
                        closed_at=closed_at,
                        comment=f"paper {trade.exit_reason}; net of simulated costs",
                    )
                )
        return records

    # --- diagnostics ----------------------------------------------------
    def health(self) -> dict[str, Any]:
        """Report a ledger, never a broker connection."""

        connected = bool(self.is_connected)
        detail = (
            "paper ledger attached: fills are simulated into this account's own ledger "
            "from stored candles and the configured spread; no broker is contacted and "
            "no real money moves"
            if connected
            else "the paper ledger is not attached yet: it fills nothing until an "
            "engine connects it"
        )
        return {
            "broker": self.name,
            "connected": connected,
            "healthy": connected,
            "simulated": True,
            "environment": self.environment.value,
            "state": "simulated" if connected else "disconnected",
            "detail": detail,
            #: A ledger does not verify a broker account; it *is* the account.
            "account_verified": connected,
            "bridge_configured": False,
        }
