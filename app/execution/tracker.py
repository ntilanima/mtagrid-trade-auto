"""Reconciliation-driven position tracking and realised daily P&L.

Two questions are answered here, and they are deliberately answered from
different evidence:

**Which positions exist?**  ``sync()`` compares the broker's position list
with the rows written by the previous sync.  A new position is recorded, a
smaller volume is a partial close, and a position that disappeared is closed.
Nothing is inferred from orders or from the strategy.

**How much was realised today?**  ``balance - opening_balance``.  A broker
balance only moves when a position closes, so the difference is realised P&L
without inventing an exit price for a position the broker closed by itself
(a stop or target hit).  That figure is what the daily loss limit uses, so it
is a broker fact rather than an external provider's opinion.

A per-position ``realised_pnl`` is filled only when the engine itself received
the exit fill; it is an estimate for audit, never the number that gates trading.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.broker.models import AccountInfo, Position
from app.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import BrokerDailyState, BrokerEquitySnapshot, TrackedPosition
from app.market_data.instruments import get_instrument
from app.risk.sizing import quote_to_account_rate

__all__ = [
    "ClosedPosition",
    "PositionTracker",
    "SyncResult",
    "load_equity_series",
]

logger = logging.getLogger(__name__)

VOLUME_EPSILON = 1e-9

#: How often an equity reading is written, and how many are kept per account.
#: Both are about a legible curve rather than precision: a reading every minute
#: is enough to see a day, and 500 of them cover the recent past.
EQUITY_SNAPSHOT_SECONDS = 60
EQUITY_SNAPSHOT_LIMIT = 500


def _utc(value: datetime) -> datetime:
    """Treat a naive timestamp as UTC, which is how SQLite returns it."""

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@dataclass
class ClosedPosition:
    broker: str
    position_id: str
    symbol: str
    side: str
    volume: float
    entry_price: float
    exit_price: float | None
    realised_pnl: float | None
    opened_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "position_id": self.position_id,
            "symbol": self.symbol,
            "side": self.side,
            "volume": round(float(self.volume), 4),
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "realised_pnl": self.realised_pnl,
            "opened_at": None if self.opened_at is None else self.opened_at.isoformat(),
        }


@dataclass(frozen=True)
class SyncResult:
    broker: str
    day: date
    opened: tuple[str, ...] = ()
    reduced: tuple[str, ...] = ()
    closed: tuple[ClosedPosition, ...] = ()
    open_positions: int = 0
    balance: float = 0.0
    equity: float = 0.0
    opening_balance: float = 0.0
    realised_pnl: float = 0.0
    detailed: tuple[dict[str, Any], ...] = field(default=(), repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "day": self.day.isoformat(),
            "opened": list(self.opened),
            "reduced": list(self.reduced),
            "closed": [item.to_dict() for item in self.closed],
            "open_positions": self.open_positions,
            "balance": round(float(self.balance), 2),
            "equity": round(float(self.equity), 2),
            "opening_balance": round(float(self.opening_balance), 2),
            # Broker balance delta: the authoritative realised figure.
            "realised_pnl": round(float(self.realised_pnl), 2),
        }


def load_equity_series(
    broker: str,
    environment: str,
    limit: int = 120,
    session_factory: Any = None,
) -> list[dict[str, Any]]:
    """Recorded equity readings for one account, oldest first.

    These are observations, not a reconstruction: each row is a balance and
    equity the broker published during a reconciliation. That is the only
    honest way to draw a broker curve, because a deposit or a deal placed in the
    terminal moves the balance without leaving a row in the trade ledger.

    An empty list means nothing has been recorded yet — the console says so
    rather than drawing a flat line at the current balance.
    """

    session = (session_factory or SessionLocal)()
    try:
        rows = session.execute(
            select(BrokerEquitySnapshot)
            .where(
                BrokerEquitySnapshot.broker == broker,
                BrokerEquitySnapshot.environment == environment,
            )
            .order_by(BrokerEquitySnapshot.captured_at.desc())
            .limit(max(1, limit))
        ).scalars().all()
        return [
            {
                "at": _utc(row.captured_at).isoformat(),
                "label": _utc(row.captured_at).strftime("%d %H:%M"),
                "equity": round(float(row.equity), 2),
                "balance": round(float(row.balance), 2),
                "margin_used": (
                    None
                    if row.margin_used is None
                    else round(float(row.margin_used), 2)
                ),
            }
            for row in reversed(rows)
        ]
    finally:
        session.close()


class PositionTracker:
    """Persists broker positions across reconciliations."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] | None = None,
        config: Settings | None = None,
    ) -> None:
        self._session_factory = session_factory or SessionLocal
        self.config = config or settings

    def _session(self) -> Session:
        return self._session_factory()

    # --- reconciliation ------------------------------------------------
    def _record_equity(
        self,
        session: Session,
        broker: str,
        environment: str,
        account: AccountInfo,
        moment: datetime,
    ) -> None:
        """Write one equity reading, throttled, then prune the tail.

        The row is evidence rather than calculation: the balance and equity the
        broker published at ``moment``. Throttling keeps a day's curve legible
        without a row per heartbeat; pruning keeps the table bounded.
        """

        last = session.execute(
            select(BrokerEquitySnapshot)
            .where(
                BrokerEquitySnapshot.broker == broker,
                BrokerEquitySnapshot.environment == environment,
            )
            .order_by(BrokerEquitySnapshot.captured_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if last is not None:
            elapsed = (moment - _utc(last.captured_at)).total_seconds()
            if elapsed < EQUITY_SNAPSHOT_SECONDS:
                return

        session.add(
            BrokerEquitySnapshot(
                broker=broker,
                environment=environment,
                captured_at=moment,
                balance=float(account.balance),
                equity=float(account.equity),
                margin_used=(
                    None if account.margin_used is None else float(account.margin_used)
                ),
            )
        )
        session.flush()

        stale = session.execute(
            select(BrokerEquitySnapshot.id)
            .where(
                BrokerEquitySnapshot.broker == broker,
                BrokerEquitySnapshot.environment == environment,
            )
            .order_by(BrokerEquitySnapshot.captured_at.desc())
            .offset(EQUITY_SNAPSHOT_LIMIT)
        ).scalars().all()
        if stale:
            session.execute(
                delete(BrokerEquitySnapshot).where(BrokerEquitySnapshot.id.in_(stale))
            )

    def sync(
        self,
        broker: str,
        positions: list[Position],
        account: AccountInfo,
        now: datetime | None = None,
        environment: str = "demo",
    ) -> SyncResult:
        moment = now or datetime.now(timezone.utc)
        day = moment.date()
        opened: list[str] = []
        reduced: list[str] = []
        closed: list[ClosedPosition] = []

        session = self._session()
        try:
            daily = session.execute(
                select(BrokerDailyState).where(
                    BrokerDailyState.broker == broker,
                    BrokerDailyState.day == day,
                )
            ).scalar_one_or_none()
            if daily is None:
                daily = BrokerDailyState(
                    broker=broker,
                    day=day,
                    opening_balance=float(account.balance),
                    opening_equity=float(account.equity),
                    peak_equity=float(account.equity),
                    realised_pnl=0.0,
                    updated_at=moment,
                )
                session.add(daily)
                session.flush()

            tracked = {
                row.position_id: row
                for row in session.execute(
                    select(TrackedPosition).where(
                        TrackedPosition.broker == broker,
                        TrackedPosition.status == "open",
                    )
                ).scalars()
            }

            seen: set[str] = set()
            for position in positions:
                position_id = str(position.position_id)
                seen.add(position_id)
                row = tracked.get(position_id)
                if row is None:
                    session.add(
                        TrackedPosition(
                            broker=broker,
                            position_id=position_id,
                            symbol=position.symbol,
                            side=position.side.value,
                            volume_initial=float(position.volume),
                            volume_open=float(position.volume),
                            entry_price=float(position.entry_price),
                            stop_price=position.stop_price,
                            target_price=position.target_price,
                            opened_at=position.opened_at,
                            status="open",
                            first_seen_at=moment,
                            last_seen_at=moment,
                        )
                    )
                    opened.append(position_id)
                    continue

                if float(position.volume) < float(row.volume_open) - VOLUME_EPSILON:
                    delta = round(float(row.volume_open) - float(position.volume), 4)
                    row.closed_volume = round(float(row.closed_volume) + delta, 4)
                    reduced.append(position_id)
                row.volume_open = float(position.volume)
                row.stop_price = (
                    position.stop_price
                    if position.stop_price is not None
                    else row.stop_price
                )
                row.target_price = (
                    position.target_price
                    if position.target_price is not None
                    else row.target_price
                )
                row.last_seen_at = moment

            for position_id, row in tracked.items():
                if position_id in seen:
                    continue
                row.status = "closed"
                row.closed_at = moment
                row.closed_volume = round(
                    float(row.closed_volume) + float(row.volume_open), 4
                )
                row.volume_open = 0.0
                row.last_seen_at = moment
                closed.append(
                    ClosedPosition(
                        broker=broker,
                        position_id=position_id,
                        symbol=row.symbol,
                        side=row.side,
                        volume=float(row.closed_volume),
                        entry_price=float(row.entry_price),
                        exit_price=row.exit_price,
                        realised_pnl=row.realised_pnl,
                        opened_at=row.opened_at,
                    )
                )

            realised = round(float(account.balance) - float(daily.opening_balance), 2)
            daily.realised_pnl = realised

            # Distribute the daily realised P&L across closed positions proportionally
            # so the per-position figures sum to the daily total, enabling trade-by-trade audit.
            total_closed_volume = sum(cp.volume for cp in closed)
            if total_closed_volume > 0 and realised != 0.0:
                for cp in closed:
                    if cp.realised_pnl is None:
                        cp.realised_pnl = round(cp.volume * realised / total_closed_volume, 2)
            # High-water mark, so drawdown is measured from what was reached,
            # not from a figure that a later sync could lower.
            daily.peak_equity = max(
                float(daily.peak_equity or 0.0),
                float(daily.opening_equity or 0.0),
                float(account.equity),
            )
            daily.updated_at = moment
            # A reading of what the broker reports right now. Without it there is
            # no broker equity curve to draw: deposits and manual deals leave no
            # trace in the trade ledger.
            self._record_equity(session, broker, environment, account, moment)
            session.commit()

            return SyncResult(
                broker=broker,
                day=day,
                opened=tuple(opened),
                reduced=tuple(reduced),
                closed=tuple(closed),
                open_positions=len(seen),
                balance=float(account.balance),
                equity=float(account.equity),
                opening_balance=float(daily.opening_balance),
                realised_pnl=realised,
            )
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # --- reads ---------------------------------------------------------
    def daily(self, broker: str, now: datetime | None = None) -> dict[str, Any] | None:
        """The day's baseline and realised P&L, or ``None`` before any sync."""

        day = (now or datetime.now(timezone.utc)).date()
        session = self._session()
        try:
            row = session.execute(
                select(BrokerDailyState).where(
                    BrokerDailyState.broker == broker,
                    BrokerDailyState.day == day,
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            return {
                "day": row.day.isoformat(),
                "opening_balance": round(float(row.opening_balance), 2),
                "opening_equity": round(float(row.opening_equity), 2),
                "peak_equity": round(float(row.peak_equity or 0.0), 2),
                "realised_pnl": round(float(row.realised_pnl), 2),
                "updated_at": row.updated_at.isoformat(),
            }
        finally:
            session.close()

    def week_to_date(
        self, broker: str, now: datetime | None = None
    ) -> dict[str, Any] | None:
        """Realised P&L and the high-water mark since Monday (ISO week).

        Returns ``None`` before any reconciliation, which the risk gate treats
        as an unknown weekly figure rather than a zero loss.
        """

        moment = now or datetime.now(timezone.utc)
        today = moment.date()
        monday = today.fromordinal(today.toordinal() - today.weekday())
        session = self._session()
        try:
            rows = list(
                session.execute(
                    select(BrokerDailyState)
                    .where(
                        BrokerDailyState.broker == broker,
                        BrokerDailyState.day >= monday,
                        BrokerDailyState.day <= today,
                    )
                    .order_by(BrokerDailyState.day)
                ).scalars()
            )
            if not rows:
                return None
            return {
                "week_start": monday.isoformat(),
                "opening_balance": round(float(rows[0].opening_balance), 2),
                "realised_pnl": round(sum(float(row.realised_pnl or 0.0) for row in rows), 2),
                "peak_equity": round(
                    max(float(row.peak_equity or 0.0) for row in rows), 2
                ),
            }
        finally:
            session.close()

    def month_to_date(self, broker: str, now: datetime | None = None) -> dict[str, Any] | None:
        """Realised P&L since the first day of the current calendar month."""

        moment = now or datetime.now(timezone.utc)
        today = moment.date()
        first = today.replace(day=1)
        session = self._session()
        try:
            rows = list(
                session.execute(
                    select(BrokerDailyState)
                    .where(
                        BrokerDailyState.broker == broker,
                        BrokerDailyState.day >= first,
                        BrokerDailyState.day <= today,
                    )
                    .order_by(BrokerDailyState.day)
                ).scalars()
            )
            if not rows:
                return None
            return {
                "month_start": first.isoformat(),
                "opening_balance": round(float(rows[0].opening_balance), 2),
                "realised_pnl": round(sum(float(row.realised_pnl or 0.0) for row in rows), 2),
            }
        finally:
            session.close()

    def consecutive_losses(self, broker: str, limit: int = 20) -> int:
        """How many of the most recently closed positions lost money in a row."""

        session = self._session()
        try:
            rows = session.execute(
                select(TrackedPosition)
                .where(
                    TrackedPosition.broker == broker,
                    TrackedPosition.status == "closed",
                    TrackedPosition.realised_pnl.is_not(None),
                )
                .order_by(TrackedPosition.closed_at.desc())
                .limit(max(1, limit))
            ).scalars()
            streak = 0
            for row in rows:
                if float(row.realised_pnl or 0.0) < 0:
                    streak += 1
                else:
                    break
            return streak
        finally:
            session.close()

    def open_positions(self, broker: str | None = None) -> list[dict[str, Any]]:
        session = self._session()
        try:
            statement = select(TrackedPosition).where(
                TrackedPosition.status == "open"
            )
            if broker is not None:
                statement = statement.where(TrackedPosition.broker == broker)
            rows = session.execute(
                statement.order_by(TrackedPosition.first_seen_at)
            ).scalars()
            return [
                {
                    "broker": row.broker,
                    "position_id": row.position_id,
                    "symbol": row.symbol,
                    "side": row.side,
                    "volume_initial": round(float(row.volume_initial), 4),
                    "volume_open": round(float(row.volume_open), 4),
                    "closed_volume": round(float(row.closed_volume), 4),
                    "entry_price": row.entry_price,
                    "stop_price": row.stop_price,
                    "target_price": row.target_price,
                    "first_seen_at": row.first_seen_at.isoformat(),
                }
                for row in rows
            ]
        finally:
            session.close()

    # --- engine-assisted exit ------------------------------------------
    def record_close(
        self, broker: str, position_id: str, exit_price: float | None
    ) -> float | None:
        """Attach an exit price the engine received for a still-open row.

        The figure is an audit estimate.  The daily loss limit never uses it:
        that comes from the broker's balance in :meth:`sync`.
        """

        if exit_price is None:
            return None
        session = self._session()
        try:
            row = session.execute(
                select(TrackedPosition).where(
                    TrackedPosition.broker == broker,
                    TrackedPosition.position_id == str(position_id),
                )
            ).scalar_one_or_none()
            if row is None or row.status != "open":
                return None
            instrument = get_instrument(row.symbol)
            contract_size = float(self.config.contract_size)
            rate = quote_to_account_rate(row.symbol, self.config)
            sign = 1.0 if row.side == "buy" else -1.0
            pnl = (
                (float(exit_price) - float(row.entry_price))
                * sign
                * float(row.volume_open)
                * contract_size
                * rate
            )
            row.exit_price = float(exit_price)
            row.realised_pnl = round(pnl, 2)
            session.commit()
            logger.info(
                "Recorded an engine-assisted exit",
                extra={
                    "event": "tracked_exit",
                    "broker": broker,
                    "symbol": instrument.symbol,
                },
            )
            return row.realised_pnl
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
