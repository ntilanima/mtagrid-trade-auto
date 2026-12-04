"""The account's trading day, from the account's own broker facts.

`broker_daily_state` (M3) records one row per broker, which is correct for a
single-account deployment and wrong here: two cTrader accounts share a broker name
but not a balance.  This service keeps the same facts per **account**:

* ``opening_balance`` / ``opening_equity`` — captured once, on the first
  observation of the day, and never rewritten;
* ``high_water_equity`` — the drawdown reference the broker does not publish;
* ``policy_state`` — which protective policies fired today, with the message that
  explains each one.

The broker remains the authority for realised P&L (its deals); this table supplies
the two things the broker does not publish, so the daily/weekly/monthly and
drawdown limits are exact across a day boundary.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.db.models import AccountDailyState

__all__ = ["AccountDailyStateService", "account_daily_state"]

#: Policy codes are stable: the console, the API and the tests all read them.
POLICY_DAILY_LOSS = "DAILY_LOSS_LIMIT"
POLICY_WEEKLY_LOSS = "WEEKLY_LOSS_LIMIT"
POLICY_MONTHLY_LOSS = "MONTHLY_LOSS_LIMIT"
POLICY_DRAWDOWN = "MAX_DRAWDOWN"
POLICY_CONSECUTIVE_LOSSES = "CONSECUTIVE_LOSSES"
POLICY_DATA_STALE = "MARKET_DATA_STALE"
POLICY_SESSION_LOST = "BROKER_SESSION_LOST"


def _utc_day(day: date | None = None) -> date:
    if day is not None:
        return day
    return datetime.now(timezone.utc).date()


class AccountDailyStateService:
    """Read and write one account's trading-day baseline."""

    def __init__(self, session_factory: sessionmaker[Session] | None = None) -> None:
        self._db = session_factory or SessionLocal

    def _row(self, session: Session, account_id: str, day: date) -> AccountDailyState | None:
        return session.execute(
            select(AccountDailyState).where(
                AccountDailyState.account_id == account_id,
                AccountDailyState.trading_day == day,
            )
        ).scalars().first()

    @staticmethod
    def _public(row: AccountDailyState) -> dict[str, Any]:
        return {
            "account_id": row.account_id,
            "trading_day": row.trading_day.isoformat(),
            "opening_balance": round(float(row.opening_balance or 0.0), 2),
            "opening_equity": round(float(row.opening_equity or 0.0), 2),
            "high_water_equity": round(float(row.high_water_equity or 0.0), 2),
            "realised_pnl": round(float(row.realised_pnl or 0.0), 2),
            "trades_closed": int(row.trades_closed or 0),
            "consecutive_losses": int(row.consecutive_losses or 0),
            "policy_state": dict(row.policy_state or {}),
            "updated_at": None if row.updated_at is None else row.updated_at.isoformat(),
        }


    def observe(
        self,
        account_id: str,
        *,
        balance: float | None,
        equity: float | None,
        day: date | None = None,
    ) -> dict[str, Any]:
        """Record one look at the account and return today's baseline.

        The first call of the day fixes the opening values; later calls only raise
        the high-water mark.  Rewriting the opening balance would make the daily
        loss limit follow the losses it is supposed to stop.
        """

        trading_day = _utc_day(day)
        session = self._db()
        try:
            row = self._row(session, account_id, trading_day)
            if row is None:
                row = AccountDailyState(
                    account_id=account_id,
                    trading_day=trading_day,
                    opening_balance=float(balance or 0.0),
                    opening_equity=float(equity if equity is not None else balance or 0.0),
                    high_water_equity=float(equity if equity is not None else balance or 0.0),
                    policy_state={},
                )
                session.add(row)
            else:
                current = equity if equity is not None else balance
                if current is not None and float(current) > float(row.high_water_equity or 0.0):
                    row.high_water_equity = float(current)
            session.commit()
            return self._public(row)
        finally:
            session.close()

    def read(self, account_id: str, *, day: date | None = None) -> dict[str, Any] | None:
        session = self._db()
        try:
            row = self._row(session, account_id, _utc_day(day))
            return None if row is None else self._public(row)
        finally:
            session.close()

    def record_pnl(
        self,
        account_id: str,
        *,
        realised_pnl: float | None,
        trades_closed: int | None,
        consecutive_losses: int | None,
        day: date | None = None,
    ) -> dict[str, Any] | None:
        """Mirror the broker's realised facts for the day (display and policies)."""

        session = self._db()
        try:
            row = self._row(session, account_id, _utc_day(day))
            if row is None:
                return None
            if realised_pnl is not None:
                row.realised_pnl = float(realised_pnl)
            if trades_closed is not None:
                row.trades_closed = int(trades_closed)
            if consecutive_losses is not None:
                row.consecutive_losses = int(consecutive_losses)
            session.commit()
            return self._public(row)
        finally:
            session.close()

    # --- protective policies -------------------------------------------
    def set_policy(
        self,
        account_id: str,
        code: str,
        message: str,
        *,
        day: date | None = None,
    ) -> dict[str, Any] | None:
        session = self._db()
        try:
            row = self._row(session, account_id, _utc_day(day))
            if row is None:
                return None
            state = dict(row.policy_state or {})
            state[code] = message[:240]
            row.policy_state = state
            session.commit()
            return self._public(row)
        finally:
            session.close()

    def clear_policy(
        self, account_id: str, code: str | None = None, *, day: date | None = None
    ) -> dict[str, Any] | None:
        """Clear one policy, or every policy when ``code`` is ``None``."""

        session = self._db()
        try:
            row = self._row(session, account_id, _utc_day(day))
            if row is None:
                return None
            if code is None:
                row.policy_state = {}
            else:
                state = dict(row.policy_state or {})
                state.pop(code, None)
                row.policy_state = state
            session.commit()
            return self._public(row)
        finally:
            session.close()

    def policies(self, account_id: str, *, day: date | None = None) -> dict[str, str]:
        record = self.read(account_id, day=day)
        return {} if record is None else dict(record.get("policy_state") or {})

    def history(self, account_id: str, *, days: int = 30) -> list[dict[str, Any]]:
        session = self._db()
        try:
            since = _utc_day() - timedelta(days=max(1, days) - 1)
            rows = session.execute(
                select(AccountDailyState)
                .where(
                    AccountDailyState.account_id == account_id,
                    AccountDailyState.trading_day >= since,
                )
                .order_by(AccountDailyState.trading_day.desc())
            ).scalars().all()
            return [self._public(row) for row in rows]
        finally:
            session.close()


#: Process-wide default, like the other services.
account_daily_state = AccountDailyStateService()
