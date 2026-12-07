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
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.backtest.engine import _exit_for_bar
from app.broker.models import OrderRequest, OrderSide
from app.config import Settings, settings
from app.db.models import PaperAccount, PaperPosition, PaperTrade, TradingAccount
from app.market_data.instruments import (
    get_instrument,
    normalise_symbol,
    normalise_timeframe,
    timeframe_minutes,
)
from app.market_data.storage import load_candles
from app.risk.sizing import quote_to_account_rate

__all__ = ["LedgerError", "PaperLedger", "PAPER_LABEL", "SIMULATION_NOTE"]

logger = logging.getLogger(__name__)

PAPER_LABEL = "PAPER"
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
        the deployment's ``ACCOUNT_BALANCE`` is used. Never a literal.
        """

        blob = self._field("settings") or {}
        explicit = blob.get("paper_starting_balance") if isinstance(blob, Mapping) else None
        if explicit is not None:
            try:
                value = float(explicit)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                return value
        return float(self.config.paper_starting_balance)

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
            * float(self.config.contract_size)
            * float(conversion)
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
    ) -> PaperPosition:
        """Record an approved request as a simulated position."""

        row = self.row()
        position = PaperPosition(
            account_id=row.id,
            strategy=strategy or request.strategy or "",
            symbol=normalise_symbol(request.symbol),
            timeframe=normalise_timeframe(timeframe),
            direction="BUY" if request.side is OrderSide.BUY else "SELL",
            lots=float(request.volume),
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
        )
        self.session.add(position)
        self.session.commit()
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
    ) -> PaperTrade:
        """Close a position, move the balance, and return the recorded trade."""

        row = self.row()
        sign = 1.0 if str(position.direction).upper() == "BUY" else -1.0
        conversion = quote_to_account_rate(position.symbol, self.config)
        fees = float(self.config.backtest_commission_per_lot) * float(position.lots) * 2.0
        gross = (
            (float(exit_price) - float(position.entry_price))
            * sign
            * float(position.lots)
            * float(self.config.contract_size)
            * float(conversion)
        )
        pnl = gross - fees
        planned = float(position.risk_amount)
        trade = PaperTrade(
            account_id=row.id,
            position_id=position.id,
            symbol=position.symbol,
            timeframe=position.timeframe,
            direction=position.direction,
            lots=float(position.lots),
            entry_price=float(position.entry_price),
            exit_price=round(float(exit_price), 6),
            stop_price=float(position.stop_price),
            target_price=float(position.target_price),
            opened_at=_utc(position.opened_at),
            closed_at=_utc(closed_at) if closed_at else datetime.now(timezone.utc),
            pnl=round(float(pnl), 2),
            r_multiple=round(pnl / planned, 4) if planned > 0 else 0.0,
            exit_reason=reason,
            label=PAPER_LABEL,
            note=SIMULATION_NOTE,
        )
        position.status = "CLOSED"
        row.balance = round(float(row.balance) + pnl, 2)
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(trade)
        self.session.commit()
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

    def settle(self) -> list[PaperTrade]:
        """Close every position whose stored bars have hit its stop or target.

        This is what makes the paper account behave like a broker account: the
        stop is not a number on a row, it closes the trade. It runs before an
        engine reads the book (positions, equity, account snapshot), so a tick
        always sees what the bars that closed since the last one did.
        """

        closed: list[PaperTrade] = []
        for position in self.positions():
            frame = self._bars_since(position)
            if frame.empty:
                continue
            half = self.half_spread(position.symbol)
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
        """Close a position in full at the current quote.

        A partial close is refused rather than approximated: the ledger models
        one volume per position, and silently closing the whole thing because a
        caller asked for half would be a bigger lie than a refusal.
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
        if volume is not None and abs(float(volume) - lots) > 1e-9:
            raise LedgerError(
                f"this ledger closes a position in full ({lots} lots); a partial close "
                f"of {volume} is not modelled",
                code="PARTIAL_CLOSE_UNSUPPORTED",
            )
        mark = self.mark(position.symbol, position.timeframe)
        if mark is None:
            raise LedgerError(
                f"no stored candle for {position.symbol} {position.timeframe}: the "
                "position is not closed at a price the ledger cannot source",
                code="NO_MARKET_DATA",
            )
        half = self.half_spread(position.symbol)
        # A long is sold at the bid, a short bought at the ask.
        sign = -1.0 if str(position.direction).upper() == "BUY" else 1.0
        return self.record_close(position, mark + sign * half, reason)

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
        if stop_price is not None:
            position.stop_price = round(float(stop_price), 6)
        if target_price is not None:
            position.target_price = round(float(target_price), 6)
        self.session.commit()
        return position

    # --- reporting ---------------------------------------------------------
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
        account.last_margin_used = None
        account.last_snapshot_at = datetime.now(timezone.utc)
        account.last_snapshot_note = (
            f"{PAPER_LABEL} ledger: {len(self.positions())} open simulated "
            "position(s); no broker was contacted"
        )[:240]
        self.session.commit()

    def reset(self) -> dict[str, Any]:
        """Clear this ledger's history and restore its starting balance."""

        from sqlalchemy import delete

        row = self.row()
        self.session.execute(delete(PaperTrade).where(PaperTrade.account_id == row.id))
        self.session.execute(
            delete(PaperPosition).where(PaperPosition.account_id == row.id)
        )
        row.balance = float(row.starting_balance)
        row.updated_at = datetime.now(timezone.utc)
        self.session.commit()
        return {
            "account_id": self.trading_account_id,
            "balance": round(float(row.balance), 2),
            "currency": row.currency,
            "label": PAPER_LABEL,
        }
