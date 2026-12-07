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
from app.broker.errors import BrokerConnectionError, BrokerRejected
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
        info = AccountInfo(
            broker=self.name,
            account_id=self.trading_account_id,
            currency=currency,
            balance=balance,
            equity=equity,
            #: A ledger has no margin model; "not reported" is the honest answer,
            #: not 0.0 (Article 4.2).
            margin_available=None,
            margin_used=None,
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
                contract_size=float(self.config.contract_size),
                volume_min=float(self.config.min_lot_size),
                volume_max=float(self.config.max_lot_size),
                volume_step=float(self.config.lot_step),
                min_stop_distance=0.0,
                stop_distance_step=0.0,
                trade_mode="full",
            )
        return specs

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        """Bid/ask from the newest stored close and the configured spread."""

        quotes: dict[str, Quote] = {}
        with self._ledger() as ledger:
            for raw in symbols:
                symbol = normalise_symbol(raw)
                try:
                    bid, ask = ledger.quote(symbol, self.timeframe)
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
                    )
                )
        return positions

    def pending_orders(self) -> list[PendingOrder]:
        """The ledger models market fills only, and says so by returning none."""

        return []

        return self._info

    def disconnect(self) -> None:
        self._connected = False
        self._info = None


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
        if request.order_type is not OrderType.MARKET:
            raise BrokerRejected(
                "the paper ledger fills market orders only; a pending order would sit "
                "on a book nothing sweeps",
                code="PENDING_ORDER_UNSUPPORTED",
            )
        symbol = normalise_symbol(request.symbol)
        with self._ledger() as ledger:
            try:
                bid, ask = ledger.quote(symbol, self.timeframe)
            except LedgerError as exc:
                raise BrokerRejected(str(exc), code=exc.code) from exc
            #: Buy at the ask, sell at the bid — the rule a broker fills by.
            entry = ask if request.side is OrderSide.BUY else bid
            position = ledger.open_from(
                request,
                timeframe=self._context.get("timeframe") or self.timeframe,
                strategy=self._context.get("strategy") or request.strategy,
                risk_amount=float(self._context.get("risk_amount") or 0.0),
                bar_time=self._context.get("bar_time"),
                entry_price=entry,
            )
            ledger.publish()
        return OrderResult(
            broker=self.name,
            client_order_id=request.client_order_id,
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id=str(position.id),
            filled_volume=float(position.lots),
            average_price=float(position.entry_price),
            code="PAPER_FILL",
            message="simulated fill in this account's paper ledger",
            commission=None,
            swap=None,
            profit=None,
            raw={"position_id": position.id, "ledger": "paper"},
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
            ledger.publish()
        return OrderResult(
            broker=self.name,
            client_order_id=f"close:{position_id}",
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id=str(position_id),
            filled_volume=float(trade.lots),
            average_price=float(trade.exit_price),
            code="PAPER_CLOSE",
            message=f"closed in the paper ledger ({trade.exit_reason})",
            profit=float(trade.pnl),
            raw={"trade_id": trade.id, "ledger": "paper"},
        )

    def cancel_order(self, order_id: str) -> OrderResult:
        raise BrokerRejected(
            f"the paper ledger holds no pending order {order_id}; nothing to cancel",
            code="NO_ORDER",
        )

    def order_result(self, client_order_id: str) -> OrderResult | None:
        """Unknown, honestly.

        Idempotency is the execution ledger's reservation of the deterministic
        client id, not a lookup in the paper book, so this returns ``None``
        rather than guessing which position an id belonged to.
        """

        return None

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
