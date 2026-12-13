"""One trading account's paper ledger.

The sandbox in :mod:`app.paper.service` is a single row driven by
``POST /api/paper/tick``. This module is the **per-account** ledger: an account
whose ``execution_mode`` is ``paper`` trades into its own ledger through
:class:`app.paper.adapter.PaperExecutionAdapter`, so its engine fills, manages and
reports exactly as a demo engine does — with a simulated fill where the broker
call would be.

Nothing here is literal. The account id, currency, leverage and symbols come from
the registry row; the starting balance, spread, commission and contract size come
from settings (a per-account ``settings.paper_starting_balance`` wins when the row
carries one); the volume grid comes from the instrument table. Two accounts never
share a row, so one engine cannot spend another's money.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import pandas as pd
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.backtest.engine import _exit_for_bar
from app.broker.models import OrderRequest, OrderSide, OrderType
from app.config import Settings, settings
from app.db.models import (
    PaperAccount,
    PaperOrder,
    PaperPosition,
    PaperTrade,
    TradingAccount,
)
from app.market_data.instruments import (
    get_instrument,
    normalise_symbol,
    normalise_timeframe,
    timeframe_minutes,
)
from app.market_data.storage import load_candles
from app.paper.transactions import (
    PAPER_LABEL,
    accounting_totals,
    money,
    new_transaction,
)
from app.risk.sizing import quote_to_account_rate

__all__ = [
    "LedgerError",
    "PaperLedger",
    "PAPER_LABEL",
    "SIMULATION_NOTE",
]

logger = logging.getLogger(__name__)

SIMULATION_NOTE = "Simulated fill. No broker order was created and no real money moved."


class LedgerError(RuntimeError):
    """The ledger cannot do what was asked, with a stable code."""

    def __init__(self, message: str, code: str = "LEDGER_REFUSED") -> None:
        super().__init__(message)
        self.code = code


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class PaperLedger:
    """The ledger of exactly one account — or of the deployment sandbox.

    ``account`` is the public registry row (a mapping, or the ORM row). ``None``
    means the sandbox, which is what a bare ``/api/paper/*`` call uses; the two
    never resolve to the same database row.
    """

    def __init__(
        self,
        session: Session,
        account: Mapping[str, Any] | TradingAccount | None = None,
        config: Settings | None = None,
    ) -> None:
        self.session = session
        self.config = config or settings
        self._account = account

    # --- identity -----------------------------------------------------
    def _field(self, name: str, default: Any = None) -> Any:
        account = self._account
        if account is None:
            return default
        if isinstance(account, Mapping):
            return account.get(name, default)
        return getattr(account, name, default)

    @property
    def trading_account_id(self) -> str | None:
        if self._account is None:
            return None
        if isinstance(self._account, Mapping):
            return str(self._account.get("id") or "") or None
        return getattr(self._account, "id", None) or None

    @property
    def currency(self) -> str:
        return str(self._field("currency") or self.config.account_currency or "USD").upper()

    @property
    def starting_balance(self) -> float:
        """What this ledger starts with.

        A per-account ``settings.paper_starting_balance`` wins so an operator can
        give one paper account a different size without a code change; otherwise
        the deployment's explicitly configured simulated capital is used. Never
        a literal and never a broker balance.
        """

        blob = self._field("settings") or {}
        explicit = (
            blob.get("paper_starting_balance") or blob.get("simulated_starting_capital")
            if isinstance(blob, Mapping)
            else None
        )
        if explicit is not None:
            try:
                value = float(explicit)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                return value
        return float(self.config.paper_starting_balance)

    @property
    def leverage(self) -> float:
        """This ledger's margin leverage, from the account row or config."""

        try:
            value = float(self._field("leverage") or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        return value if value > 0 else float(self.config.paper_default_leverage)

    def pip_size(self, symbol: str) -> float:
        return float(get_instrument(normalise_symbol(symbol)).pip_size)

    def contract_size(self, symbol: str) -> float:
        """The instrument's own contract size (gold is 100 oz, not 100,000)."""

        return float(get_instrument(normalise_symbol(symbol)).contract_size)

    def slippage_price(self, symbol: str) -> float:
        return max(0.0, float(self.config.paper_slippage_pips)) * self.pip_size(symbol)

    def execution_latency_ms(self) -> int:
        return max(0, int(self.config.paper_execution_latency_ms))

    def row(self) -> PaperAccount:
        """This account's ledger row, created on first use."""

        account_id = self.trading_account_id
        if account_id is None:
            stmt = select(PaperAccount).where(PaperAccount.trading_account_id.is_(None))
        else:
            stmt = select(PaperAccount).where(
                PaperAccount.trading_account_id == account_id
            )
        existing = self.session.execute(stmt.order_by(PaperAccount.id)).scalars().first()
        if existing is not None:
            return existing
        starting = self.starting_balance
        created = PaperAccount(
            trading_account_id=account_id,
            currency=self.currency,
            starting_balance=starting,
            balance=starting,
            label=PAPER_LABEL,
        )
        self.session.add(created)
        self.session.flush()
        #: The opening capital is a ledger entry, not an implicit starting number.
        #: From here on the balance is reproducible from the entries alone.
        if money(starting) > 0:
            self.session.add(
                new_transaction(
                    account_id=created.id,
                    transaction_type="INITIAL_CAPITAL",
                    amount=money(starting),
                    currency=created.currency,
                    previous_balance=0.0,
                    resulting_balance=money(starting),
                    initiated_by="ledger",
                    description=(
                        "initial virtual capital for this paper account; recorded "
                        "once when the ledger was created"
                    ),
                )
            )
        self.session.commit()
        logger.info(
            "Created a paper ledger",
            extra={
                "event": "paper_ledger_created",
                "account": account_id,
                "currency": created.currency,
            },
        )
        return created


    def _publish_live(self, event_type: str, **fields: Any) -> None:
        """Publish a lifecycle event for this registered account, best effort."""

        account_id = self.trading_account_id
        if not account_id:
            return
        try:
            from app.live.events import publish_event

            publish_event(
                event_type,
                account_id=account_id,
                source="PAPER_LEDGER",
                **fields,
            )
        except Exception:  # noqa: BLE001 - the ledger already committed
            logger.warning(
                "Paper ledger live event failed",
                extra={
                    "event": "paper_live_event_failed",
                    "type": event_type,
                    "account": account_id,
                },
            )


    # --- prices and money ---------------------------------------------
    def half_spread(self, symbol: str) -> float:
        """Half the configured spread, in price terms, for this instrument.

        The same model the sandbox and the backtester use: a fill is the close
        plus half the spread, so the recorded entry is worse than the mid by a
        known, configured amount rather than an invented one.
        """

        instrument = get_instrument(symbol)
        return float(self.config.backtest_spread_pips) * instrument.pip_size / 2.0

    def mark(self, symbol: str, timeframe: str) -> float | None:
        """The newest stored close, or ``None`` when no candle exists."""

        frame = load_candles(
            self.session, normalise_symbol(symbol), normalise_timeframe(timeframe), limit=1
        )
        if frame.empty:
            return None
        return float(frame["close"].iloc[-1])

    def quote(self, symbol: str, timeframe: str) -> tuple[float, float]:
        """``(bid, ask)`` from the newest close and the configured spread."""

        close = self.mark(symbol, timeframe)
        if close is None:
            raise LedgerError(
                f"no stored candle for {normalise_symbol(symbol)} {timeframe}: the paper "
                "ledger will not quote a price it cannot source",
                code="NO_MARKET_DATA",
            )
        half = self.half_spread(symbol)
        return round(close - half, 6), round(close + half, 6)

    def unrealised(self, position: PaperPosition, mark: float) -> float:
        sign = 1.0 if str(position.direction).upper() == "BUY" else -1.0
        conversion = quote_to_account_rate(position.symbol, self.config)
        return (
            (float(mark) - float(position.entry_price))
            * sign
            * float(position.lots)
            * self.contract_size(position.symbol)
            * float(conversion)
        )

    def position_margin(self, position: PaperPosition) -> float:
        """Margin held for one open position at its entry price."""

        conversion = quote_to_account_rate(position.symbol, self.config)
        notional = (
            float(position.lots)
            * self.contract_size(position.symbol)
            * float(position.entry_price)
            * float(conversion)
        )
        return round(notional / max(self.leverage, 1e-9), 2)

    def used_margin(self) -> float:
        return round(sum(self.position_margin(row) for row in self.positions()), 2)

    def floating_pnl(self) -> float:
        total = 0.0
        for position in self.positions():
            mark = self.mark(position.symbol, position.timeframe)
            if mark is None:
                continue
            total += self.unrealised(position, mark)
        return round(total, 2)

    def free_margin(self) -> float:
        return round(self.equity() - self.used_margin(), 2)

    def margin_level(self) -> float | None:
        used = self.used_margin()
        if used <= 0:
            return None
        return round(self.equity() / used * 100.0, 2)

    def margin_available_for(self, symbol: str, volume: float, price: float) -> float:
        """Free margin left after a proposed entry, in account currency."""

        conversion = quote_to_account_rate(symbol, self.config)
        required = (
            float(volume)
            * self.contract_size(symbol)
            * float(price)
            * float(conversion)
            / max(self.leverage, 1e-9)
        )
        return round(self.free_margin() - required, 2)

    def can_open(self, symbol: str, volume: float, price: float) -> tuple[bool, str]:
        """Whether free margin covers a new simulated position."""

        if self.margin_available_for(symbol, volume, price) >= 0:
            return True, ""
        return (
            False,
            (
                "INSUFFICIENT_MARGIN: the position needs more free margin than this "
                f"ledger holds ({self.free_margin():.2f} free)"
            ),
        )

    def positions(self, *, open_only: bool = True) -> list[PaperPosition]:
        query = select(PaperPosition).where(PaperPosition.account_id == self.row().id)
        if open_only:
            query = query.where(PaperPosition.status == "OPEN")
        return list(self.session.execute(query.order_by(PaperPosition.id)).scalars().all())

    def trades(self, limit: int = 100) -> list[PaperTrade]:
        return list(
            self.session.execute(
                select(PaperTrade)
                .where(PaperTrade.account_id == self.row().id)
                .order_by(PaperTrade.closed_at.desc())
                .limit(int(limit))
            ).scalars().all()
        )

    def balance(self) -> float:
        return round(float(self.row().balance), 2)

    def equity(self) -> float:
        """Balance plus the open positions marked to the newest stored close.

        A position with no candle is left out rather than marked at its entry:
        "unpriced" is not "flat".
        """

        equity = float(self.row().balance)
        for position in self.positions():
            mark = self.mark(position.symbol, position.timeframe)
            if mark is None:
                continue
            equity += self.unrealised(position, mark)
        return round(equity, 2)


    # --- fills and settlement ----------------------------------------------
    def open_from(
        self,
        request: OrderRequest,
        *,
        timeframe: str,
        strategy: str,
        risk_amount: float,
        bar_time: datetime | None,
        entry_price: float,
        slippage: float = 0.0,
    ) -> PaperPosition:
        """Record an approved request as a simulated position.

        ``entry_price`` is the price the simulated book filled at, including
        spread and any adverse slippage the caller measured.  The ledger stores
        that cost separately for audit rather than pretending the fill was at
        the mid.
        """

        row = self.row()
        lots = float(request.volume)
        commission = round(
            float(self.config.backtest_commission_per_lot) * lots * 2.0, 4
        )
        position = PaperPosition(
            account_id=row.id,
            strategy=strategy or request.strategy or "",
            symbol=normalise_symbol(request.symbol),
            timeframe=normalise_timeframe(timeframe),
            direction="BUY" if request.side is OrderSide.BUY else "SELL",
            lots=lots,
            initial_lots=lots,
            entry_price=round(float(entry_price), 6),
            stop_price=round(float(request.stop_price), 6),
            #: The column is non-nullable; ``0.0`` means "no target", which the
            #: settler reads as absent rather than as a price to hit.
            target_price=round(float(request.target_price or 0.0), 6),
            risk_amount=float(risk_amount or 0.0),
            bar_time=_utc(bar_time) if bar_time else datetime.now(timezone.utc),
            opened_at=datetime.now(timezone.utc),
            status="OPEN",
            label=PAPER_LABEL,
            commission=commission,
            slippage=round(float(slippage), 8),
            margin_used=0.0,
        )
        position.margin_used = self.position_margin(position)
        self.session.add(position)
        now = datetime.now(timezone.utc)
        row.last_activity_at = now
        row.updated_at = now
        self.session.commit()
        self._publish_live(
            "POSITION_OPENED",
            symbol=position.symbol,
            timeframe=position.timeframe,
            position_id=str(position.id),
            order_id=request.client_order_id,
            message=(
                f"{position.direction} {position.lots} {position.symbol} opened at "
                f"{position.entry_price}"
            ),
            detail={
                "side": position.direction,
                "lots": position.lots,
                "entry_price": position.entry_price,
                "stop_price": position.stop_price,
                "target_price": position.target_price,
                "risk_amount": position.risk_amount,
                "margin_used": position.margin_used,
                "strategy": position.strategy,
                "label": "PAPER",
            },
        )
        logger.info(
            "Paper position opened",
            extra={
                "event": "paper_position_opened",
                "account": self.trading_account_id,
                "symbol": position.symbol,
                "side": position.direction,
                "lots": position.lots,
            },
        )
        return position

    def record_close(
        self,
        position: PaperPosition,
        exit_price: float,
        reason: str,
        closed_at: datetime | None = None,
        *,
        volume: float | None = None,
        initiated_by: str = "paper-engine",
    ) -> PaperTrade:
        """Close all or part of a position and move the balance.

        A partial close creates a separate trade row for the closed volume and
        leaves the remainder open with its own reduced margin.  Costs are
        allocated pro rata to the original position, so closing half twice
        costs exactly what closing once costs.
        """

        row = self.row()
        original_lots = float(position.lots)
        close_lots = original_lots if volume is None else min(float(volume), original_lots)
        if close_lots <= 1e-9:
            raise LedgerError("close volume must be positive", code="INVALID_VOLUME")
        initial = float(position.initial_lots or original_lots or close_lots)
        sign = 1.0 if str(position.direction).upper() == "BUY" else -1.0
        conversion = quote_to_account_rate(position.symbol, self.config)
        gross = (
            (float(exit_price) - float(position.entry_price))
            * sign
            * close_lots
            * self.contract_size(position.symbol)
            * float(conversion)
        )
        #: The position's stored commission is for its initial volume.  A piece
        #: pays its share; the remainder keeps the rest.
        total_commission = float(position.commission or 0.0)
        if total_commission <= 0:
            total_commission = (
                float(self.config.backtest_commission_per_lot) * initial * 2.0
            )
        commission = total_commission * (close_lots / initial)
        closed_at_value = _utc(closed_at) if closed_at else datetime.now(timezone.utc)
        held_days = max(
            0.0,
            (closed_at_value - _utc(position.opened_at)).total_seconds() / 86_400.0,
        )
        swap = -(
            max(0.0, float(self.config.paper_swap_per_lot_per_day))
            * close_lots
            * held_days
        )
        pnl = round(float(gross - commission - swap), 2)
        planned = float(position.risk_amount) * (close_lots / initial)
        trade = PaperTrade(
            account_id=row.id,
            position_id=position.id,
            symbol=position.symbol,
            timeframe=position.timeframe,
            direction=position.direction,
            lots=round(close_lots, 8),
            entry_price=float(position.entry_price),
            exit_price=round(float(exit_price), 6),
            stop_price=float(position.stop_price),
            target_price=float(position.target_price),
            opened_at=_utc(position.opened_at),
            closed_at=closed_at_value,
            pnl=pnl,
            r_multiple=round(pnl / planned, 4) if planned > 0 else 0.0,
            exit_reason=reason,
            label=PAPER_LABEL,
            note=SIMULATION_NOTE,
            commission=round(commission, 4),
            swap=round(swap, 4),
            slippage=round(float(position.slippage or 0.0), 8),
        )
        remaining = original_lots - close_lots
        if remaining > 1e-9:
            position.lots = round(remaining, 8)
            position.commission = round(total_commission - commission, 4)
            position.margin_used = self.position_margin(position)
        else:
            #: A full close claims the row with a compare-and-set so two workers
            #: (an engine settle racing a manual close) cannot both book the same
            #: exit. The loser rolls back and reports POSITION_CLOSED.
            claim = self.session.execute(
                update(PaperPosition)
                .where(
                    PaperPosition.id == position.id,
                    PaperPosition.status == "OPEN",
                )
                .values(status="CLOSED", margin_used=0.0)
            )
            if claim.rowcount != 1:
                self.session.rollback()
                raise LedgerError(
                    f"paper position {position.id} is already closed or being closed",
                    code="POSITION_CLOSED",
                )
            position.status = "CLOSED"
            position.margin_used = 0.0
        try:
            self.session.add(trade)
            self.session.flush()
            self._record_close_ledger(
                row,
                trade,
                pnl=pnl,
                gross=gross,
                commission=commission,
                swap=swap,
                initiated_by=initiated_by,
            )
            row.updated_at = datetime.now(timezone.utc)
            row.last_activity_at = datetime.now(timezone.utc)
            self.session.commit()
        except Exception:
            #: The claim and the ledger entry are one transaction: a failure must
            #: not leave a position marked closed without its realised history.
            self.session.rollback()
            raise
        partial = remaining > 1e-9
        self._publish_live(
            "POSITION_PARTIALLY_CLOSED" if partial else "POSITION_CLOSED",
            symbol=trade.symbol,
            timeframe=trade.timeframe,
            position_id=str(position.id),
            message=(
                f"{trade.direction} {trade.symbol} "
                + ("partially closed" if partial else "closed")
                + f" by {reason} at {trade.exit_price} ({trade.pnl:+.2f})"
            ),
            detail={
                "exit_reason": reason,
                "exit_price": trade.exit_price,
                "lots": trade.lots,
                "remaining_lots": round(remaining, 8),
                "pnl": trade.pnl,
                "r_multiple": trade.r_multiple,
                "commission": trade.commission,
                "swap": trade.swap,
                "balance": round(float(row.balance), 2),
                "initiated_by": initiated_by,
                "label": "PAPER",
            },
        )
        logger.info(
            "Paper position closed",
            extra={
                "event": "paper_position_closed",
                "account": self.trading_account_id,
                "symbol": trade.symbol,
                "reason": reason,
                "pnl": trade.pnl,
            },
        )
        return trade

    def _record_close_ledger(
        self,
        row: PaperAccount,
        trade: PaperTrade,
        *,
        pnl: float,
        gross: float,
        commission: float,
        swap: float,
        initiated_by: str,
    ) -> None:
        """Write the realised result as separate, immutable accounting entries.

        Trading P&L, commission and swap are different categories even though
        they move one balance.  Their sum is exactly the ``papers_trades.pnl``
        that moved it, so the ledger reconciles to the penny; a sub-cent
        rounding difference is recorded as its own ``ADJUSTMENT`` rather than
        hidden inside the trade result.
        """

        previous = money(row.balance)
        resulting = money(previous + pnl)
        group = f"TRD-{trade.id}-{uuid.uuid4().hex[:8].upper()}"
        running = previous
        components = (
            (
                "TRADE_PNL",
                money(pnl + commission + swap),
                f"realised trading P&L on {trade.symbol} {trade.direction} "
                f"({trade.exit_reason})",
            ),
            (
                "COMMISSION",
                money(-commission),
                f"simulated commission on {trade.symbol} {trade.direction}",
            ),
            (
                "SWAP",
                money(-swap),
                f"simulated swap/financing on {trade.symbol} {trade.direction}",
            ),
        )
        for transaction_type, amount, description in components:
            if abs(amount) < 0.005:
                continue
            before = running
            running = money(running + amount)
            self.session.add(
                new_transaction(
                    account_id=row.id,
                    transaction_type=transaction_type,
                    amount=amount,
                    currency=row.currency,
                    previous_balance=before,
                    resulting_balance=running,
                    initiated_by=initiated_by,
                    description=description,
                    group_id=group,
                    related_position_id=trade.position_id,
                    related_trade_id=trade.id,
                    detail={
                        "virtual": True,
                        "symbol": trade.symbol,
                        "direction": trade.direction,
                        "exit_reason": trade.exit_reason,
                        "gross": money(gross),
                    },
                    reference_prefix="PTR",
                )
            )
        residual = money(resulting - running)
        if abs(residual) >= 0.005:
            before = running
            running = money(running + residual)
            self.session.add(
                new_transaction(
                    account_id=row.id,
                    transaction_type="ADJUSTMENT",
                    amount=residual,
                    currency=row.currency,
                    previous_balance=before,
                    resulting_balance=running,
                    initiated_by=initiated_by,
                    description=(
                        f"rounding reconciliation for trade {trade.id}: the entry "
                        "total must equal the realised P&L that moved the balance"
                    ),
                    group_id=group,
                    related_position_id=trade.position_id,
                    related_trade_id=trade.id,
                    detail={"virtual": True, "rounding": True},
                    reference_prefix="PTR",
                )
            )
        row.balance = resulting


    # --- management ---------------------------------------------------------
    def _bars_since(self, position: PaperPosition) -> pd.DataFrame:
        """Stored bars strictly after the signal bar, up to now.

        The count is derived from the elapsed time and the timeframe, so no bar
        budget is hardcoded: an H1 position two days old loads two days of H1
        bars, and an M15 one loads four times as many.
        """

        minutes = max(1, timeframe_minutes(position.timeframe))
        elapsed = (
            datetime.now(timezone.utc) - _utc(position.bar_time)
        ).total_seconds() / 60.0
        count = max(2, int(elapsed // minutes) + 2)
        frame = load_candles(
            self.session, position.symbol, position.timeframe, limit=count
        )
        if frame.empty:
            return frame
        return frame[frame["timestamp"] > pd.Timestamp(_utc(position.bar_time))]

    # --- pending orders -------------------------------------------------
    def pending_orders(self, *, open_only: bool = True) -> list[PaperOrder]:
        query = select(PaperOrder).where(PaperOrder.account_id == self.row().id)
        if open_only:
            query = query.where(PaperOrder.status == "PENDING")
        return list(self.session.execute(query.order_by(PaperOrder.id)).scalars().all())

    def place_pending(
        self,
        request: OrderRequest,
        *,
        timeframe: str,
        strategy: str,
        risk_amount: float,
        bar_time: datetime | None = None,
    ) -> PaperOrder:
        """Put a limit or stop order on this account's simulated book."""

        if request.order_type not in (OrderType.LIMIT, OrderType.STOP):
            raise LedgerError(
                "only LIMIT and STOP orders can be pending", code="INVALID_ORDER_TYPE"
            )
        price = float(request.price or 0.0)
        if price <= 0:
            raise LedgerError(
                "a pending order needs a positive trigger price", code="INVALID_PRICE"
            )
        row = self.row()
        existing = self.session.execute(
            select(PaperOrder).where(
                PaperOrder.account_id == row.id,
                PaperOrder.client_order_id == request.client_order_id,
            )
        ).scalars().first()
        if existing is not None:
            raise LedgerError(
                f"paper order {request.client_order_id} already exists",
                code="DUPLICATE_ORDER",
            )
        order = PaperOrder(
            account_id=row.id,
            client_order_id=request.client_order_id,
            signal_id=request.signal_id,
            strategy=strategy or request.strategy or "",
            symbol=normalise_symbol(request.symbol),
            timeframe=normalise_timeframe(timeframe),
            direction="BUY" if request.side is OrderSide.BUY else "SELL",
            order_type=request.order_type.value,
            volume=float(request.volume),
            requested_price=round(price, 6),
            stop_price=round(float(request.stop_price or 0.0), 6),
            target_price=round(float(request.target_price or 0.0), 6),
            risk_amount=float(risk_amount or 0.0),
            status="PENDING",
            created_at=_utc(bar_time) if bar_time else datetime.now(timezone.utc),
            label=PAPER_LABEL,
        )
        self.session.add(order)
        self.session.commit()
        return order

    def order_by_client_id(self, client_order_id: str) -> PaperOrder | None:
        return self.session.execute(
            select(PaperOrder).where(
                PaperOrder.account_id == self.row().id,
                PaperOrder.client_order_id == str(client_order_id),
            )
        ).scalars().first()

    def cancel_order(self, order_id: int | str) -> PaperOrder:
        row = self.row()
        order = self.session.execute(
            select(PaperOrder).where(
                PaperOrder.id == int(order_id),
                PaperOrder.account_id == row.id,
                PaperOrder.status == "PENDING",
            )
        ).scalars().first()
        if order is None:
            raise LedgerError(f"no pending paper order {order_id}", code="NO_ORDER")
        order.status = "CANCELLED"
        self.session.commit()
        return order

    @staticmethod
    def _pending_trigger(order: PaperOrder, bar: Any) -> tuple[float, str] | None:
        """The fill price for a pending order on this bar, or ``None``."""

        open_price = float(bar.open)
        high = float(bar.high)
        low = float(bar.low)
        price = float(order.requested_price)
        buy = order.direction == "BUY"
        limit = order.order_type.upper() == "LIMIT"
        if buy and limit:
            if low <= price:
                return min(price, open_price), "LIMIT_FILLED"
        elif buy and not limit:
            if high >= price:
                return max(price, open_price), "STOP_FILLED"
        elif not buy and limit:
            if high >= price:
                return max(price, open_price), "LIMIT_FILLED"
        elif not buy and not limit:
            if low <= price:
                return min(price, open_price), "STOP_FILLED"
        return None

    def sweep_pending_orders(self) -> list[PaperPosition]:
        """Trigger pending orders against stored bars, oldest first."""

        filled: list[PaperPosition] = []
        for order in self.pending_orders():
            start = _utc(order.created_at)
            minutes = max(1, timeframe_minutes(order.timeframe))
            elapsed = (datetime.now(timezone.utc) - start).total_seconds() / 60.0
            count = max(2, int(elapsed // minutes) + 2)
            frame = load_candles(
                self.session, order.symbol, order.timeframe, limit=count
            )
            if frame.empty:
                continue
            frame = frame[frame["timestamp"] > pd.Timestamp(start)]
            for bar in frame.itertuples(index=False):
                trigger = self._pending_trigger(order, bar)
                if trigger is None:
                    continue
                price, _reason = trigger
                slip = self.slippage_price(order.symbol)
                price += slip if order.direction == "BUY" else -slip
                if order.direction == "BUY":
                    allowed, why = self.can_open(order.symbol, order.volume, price)
                    if not allowed:
                        order.status = "REJECTED"
                        order.triggered_at = _utc(bar.timestamp)
                        self.session.commit()
                        logger.warning(
                            "Paper pending order rejected for margin",
                            extra={
                                "event": "paper_pending_rejected",
                                "account": self.trading_account_id,
                                "order": order.id,
                                "reason": why,
                            },
                        )
                        break
                #: A gap can fill beyond the requested price.  Keep the bracket's
                #: original distance from the trigger, shifted to the actual fill,
                #: so a gap cannot turn a stop into an invalid price.
                buy = order.direction == "BUY"
                stop_distance = abs(
                    float(order.requested_price) - float(order.stop_price)
                )
                target_distance = abs(
                    float(order.target_price) - float(order.requested_price)
                ) if float(order.target_price or 0.0) else 0.0
                stop_price = price - stop_distance if buy else price + stop_distance
                target_price = (
                    (price + target_distance if buy else price - target_distance)
                    if target_distance
                    else None
                )
                request = OrderRequest(
                    client_order_id=order.client_order_id,
                    signal_id=order.signal_id,
                    symbol=order.symbol,
                    side=OrderSide.BUY if buy else OrderSide.SELL,
                    volume=float(order.volume),
                    stop_price=stop_price,
                    target_price=target_price,
                    reference_price=price,
                    order_type=OrderType.MARKET,
                    strategy=order.strategy,
                )
                position = self.open_from(
                    request,
                    timeframe=order.timeframe,
                    strategy=order.strategy,
                    risk_amount=float(order.risk_amount),
                    bar_time=_utc(bar.timestamp),
                    entry_price=price,
                    slippage=slip,
                )
                order.status = "FILLED"
                order.triggered_at = _utc(bar.timestamp)
                order.position_id = position.id
                self.session.commit()
                filled.append(position)
                break
        return filled

    def settle(self) -> list[PaperTrade]:
        """Sweep pending orders, then close positions hit by stops/targets.

        This is what makes the paper account behave like a broker account: the
        stop is not a number on a row, it closes the trade. It runs before an
        engine reads the book (positions, equity, account snapshot), so a tick
        always sees what the bars that closed since the last one did.
        """

        self.sweep_pending_orders()
        closed: list[PaperTrade] = []
        for position in self.positions():
            frame = self._bars_since(position)
            if frame.empty:
                continue
            half = self.half_spread(position.symbol) + self.slippage_price(
                position.symbol
            )
            # ``0.0`` in the column means "no target": read it as absent.
            target = float(position.target_price) or None
            for bar in frame.itertuples(index=False):
                exit_price, reason = _exit_for_bar(
                    position.direction,
                    float(position.stop_price),
                    target,
                    pd.Series(
                        {
                            "open": bar.open,
                            "high": bar.high,
                            "low": bar.low,
                            "close": bar.close,
                        }
                    ),
                    half,
                )
                if exit_price is not None and reason is not None:
                    closed.append(
                        self.record_close(
                            position, exit_price, reason, _utc(bar.timestamp)
                        )
                    )
                    break
        return closed


    def close_position(
        self,
        position_id: int | str,
        *,
        volume: float | None = None,
        reason: str = "MANUAL",
    ) -> PaperTrade:
        """Close all or part of a position at the current adverse quote.

        A long is sold at the bid and a short bought at the ask; configured
        slippage is applied against the trader, never in their favour.
        """

        row = self.row()
        position = self.session.execute(
            select(PaperPosition).where(
                PaperPosition.id == int(position_id),
                PaperPosition.account_id == row.id,
                PaperPosition.status == "OPEN",
            )
        ).scalars().first()
        if position is None:
            raise LedgerError(
                f"no open paper position {position_id}", code="NO_POSITION"
            )
        lots = float(position.lots)
        if volume is not None and (float(volume) <= 1e-9 or float(volume) > lots + 1e-9):
            raise LedgerError(
                f"cannot close {volume} lots of a {lots}-lot position",
                code="INVALID_VOLUME",
            )
        mark = self.mark(position.symbol, position.timeframe)
        if mark is None:
            raise LedgerError(
                f"no stored candle for {position.symbol} {position.timeframe}: the "
                "position is not closed at a price the ledger cannot source",
                code="NO_MARKET_DATA",
            )
        half = self.half_spread(position.symbol)
        slip = self.slippage_price(position.symbol)
        # A long is sold at the bid, a short bought at the ask; slippage is adverse.
        sign = -1.0 if str(position.direction).upper() == "BUY" else 1.0
        return self.record_close(
            position, mark + sign * (half + slip), reason, volume=volume,
            initiated_by="operator",
        )

    def modify_position(
        self,
        position_id: int | str,
        *,
        stop_price: float | None = None,
        target_price: float | None = None,
    ) -> PaperPosition:
        row = self.row()
        position = self.session.execute(
            select(PaperPosition).where(
                PaperPosition.id == int(position_id),
                PaperPosition.account_id == row.id,
                PaperPosition.status == "OPEN",
            )
        ).scalars().first()
        if position is None:
            raise LedgerError(
                f"no open paper position {position_id}", code="NO_POSITION"
            )
        previous_stop = float(position.stop_price or 0.0)
        previous_target = float(position.target_price or 0.0)
        if stop_price is not None:
            position.stop_price = round(float(stop_price), 6)
        if target_price is not None:
            position.target_price = round(float(target_price), 6)
        self.session.commit()
        if stop_price is not None:
            self._publish_live(
                "STOP_LOSS_UPDATED",
                symbol=position.symbol,
                timeframe=position.timeframe,
                position_id=str(position.id),
                message=(
                    f"{position.symbol} stop moved {previous_stop} -> "
                    f"{position.stop_price}"
                ),
                detail={
                    "previous_stop": previous_stop,
                    "stop_price": position.stop_price,
                    "label": "PAPER",
                },
            )
        if target_price is not None:
            self._publish_live(
                "TAKE_PROFIT_UPDATED",
                symbol=position.symbol,
                timeframe=position.timeframe,
                position_id=str(position.id),
                message=(
                    f"{position.symbol} target moved {previous_target} -> "
                    f"{position.target_price}"
                ),
                detail={
                    "previous_target": previous_target,
                    "target_price": position.target_price,
                    "label": "PAPER",
                },
            )
        return position

    # --- reporting ---------------------------------------------------------
    def account_summary(self) -> dict[str, Any]:
        """A dashboard-safe snapshot of this simulated account.

        ``balance`` and ``equity`` are different numbers on purpose: equity is
        the mark-to-market value including floating P&L.  Free margin is what is
        left after the positions' required margin, never a copy of balance.
        """

        row = self.row()
        positions = self.positions()
        floating = self.floating_pnl()
        used = self.used_margin()
        today = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        trades = self.trades(limit=10_000)
        daily = sum(
            float(trade.pnl)
            for trade in trades
            if trade.closed_at is not None and _utc(trade.closed_at) >= today
        )
        realised = round(sum(float(trade.pnl) for trade in trades), 2)
        totals = accounting_totals(self.session, row.id)
        running = float(row.starting_balance)
        peak = running
        for trade in reversed(trades):
            running += float(trade.pnl)
            peak = max(peak, running)
        peak = max(peak, self.equity())
        drawdown = 0.0 if peak <= 0 else max(0.0, (peak - self.equity()) / peak * 100.0)
        ledger_total = totals["ledger_total"]
        return {
            "balance": self.balance(),
            "equity": self.equity(),
            "floating_pnl": floating,
            #: Trading P&L only.  A deposit is capital, not profit, so it is
            #: never allowed to flatter this number.
            "realised_pnl": realised,
            "daily_realised_pnl": round(daily, 2),
            "used_margin": used,
            "free_margin": round(self.equity() - used, 2),
            "margin_level": self.margin_level(),
            "currency": self.currency,
            "leverage": self.leverage,
            "starting_balance": float(row.starting_balance),
            "open_positions": len(positions),
            "pending_orders": len(self.pending_orders()),
            "open_risk": round(
                sum(float(position.risk_amount) for position in positions), 2
            ),
            "drawdown_pct": round(drawdown, 2),
            "deposits_total": totals["deposits_total"],
            "withdrawals_total": totals["withdrawals_total"],
            "adjustments_total": totals["adjustments_total"],
            "trading_pnl": totals["trading_pnl"],
            "commissions_total": totals["commissions_total"],
            "swaps_total": totals["swaps_total"],
            "ledger_total": ledger_total,
            "ledger_reconciled": abs(ledger_total - self.balance()) < 0.01,
            "last_activity_at": _utc(row.last_activity_at).isoformat()
            if row.last_activity_at
            else None,
            "simulated": True,
            "is_broker_balance": False,
            "label": PAPER_LABEL,
            "note": SIMULATION_NOTE,
        }

    def publish(self) -> None:
        """Write the ledger's money onto the registry row the console reads.

        The account row is what every page shows for an account's balance; for a
        paper account that number is this ledger's, written after the book
        settles so the console and the engine never disagree.
        """

        account_id = self.trading_account_id
        if account_id is None:
            return
        account = self.session.get(TradingAccount, account_id)
        if account is None:  # pragma: no cover - guarded by the caller
            return
        row = self.row()
        account.last_balance = round(float(row.balance), 2)
        account.last_equity = self.equity()
        account.last_margin_used = self.used_margin()
        account.last_snapshot_at = datetime.now(timezone.utc)
        account.last_snapshot_note = (
            f"{PAPER_LABEL} ledger: {len(self.positions())} open simulated "
            "position(s); no broker was contacted; equity includes floating P&L"
        )[:240]
        self.session.commit()

    def liquidate_margin_call(self) -> list[PaperTrade]:
        """Force-close the book when margin falls below the configured stop-out.

        This is a simulated broker protection, not a strategy exit.  It is
        skipped when no margin is held or the level is unknown.
        """

        level = self.margin_level()
        if level is None or level >= float(self.config.paper_stop_out_level_pct):
            return []
        closed: list[PaperTrade] = []
        for position in self.positions():
            mark = self.mark(position.symbol, position.timeframe)
            if mark is None:
                continue
            half = self.half_spread(position.symbol) + self.slippage_price(
                position.symbol
            )
            sign = -1.0 if str(position.direction).upper() == "BUY" else 1.0
            closed.append(
                self.record_close(
                    position,
                    mark + sign * half,
                    "MARGIN_CALL",
                    initiated_by="margin-call",
                )
            )
        return closed

    def reset(self) -> dict[str, Any]:
        """Clear simulated trading history and restore the starting balance.

        The financial ledger is **not** cleared: an ``ADJUSTMENT`` records why
        the balance moved back, so the completed entries stay auditable and the
        balance still reconciles to them.
        """

        from sqlalchemy import delete

        row = self.row()
        previous = money(row.balance)
        target = money(row.starting_balance)
        difference = money(target - previous)
        if abs(difference) >= 0.005:
            self.session.add(
                new_transaction(
                    account_id=row.id,
                    transaction_type="ADJUSTMENT",
                    amount=difference,
                    currency=row.currency,
                    previous_balance=previous,
                    resulting_balance=target,
                    initiated_by="operator",
                    description=(
                        "operator reset: simulated positions and trade history were "
                        "cleared; completed financial ledger entries are retained"
                    ),
                    detail={"virtual": True, "reset": True},
                )
            )
        self.session.execute(delete(PaperTrade).where(PaperTrade.account_id == row.id))
        self.session.execute(
            delete(PaperPosition).where(PaperPosition.account_id == row.id)
        )
        row.balance = target
        row.updated_at = datetime.now(timezone.utc)
        row.last_activity_at = datetime.now(timezone.utc)
        self.session.commit()
        return {
            "account_id": self.trading_account_id,
            "balance": round(float(row.balance), 2),
            "currency": row.currency,
            "label": PAPER_LABEL,
            "adjustment": difference,
            "ledger_retained": True,
        }
