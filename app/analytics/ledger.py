"""Performance from the execution ledger, with the gaps stated.

Every figure here is derived from orders the platform actually recorded and the
broker actually settled (``profit`` reported). Three rules keep it honest:

* a row whose ``profit`` is ``None`` is **not** a zero and is never counted as a
  trade; it is reported separately as ``incomplete`` so the reader knows the sample
  is partial;
* the series is grouped by the UTC day the order was settled (``updated_at``), and
  days with no trades are simply absent — no interpolation;
* an account filter is a real filter (``account_id``), not a post-hoc guess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.db.models import ExecutionRecord

__all__ = ["Performance", "performance"]


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 2)


@dataclass
class Performance:
    account_id: str | None = None
    days: int = 30
    since: str | None = None
    trades: int = 0
    wins: int = 0
    losses: int = 0
    breakeven: int = 0
    incomplete: int = 0
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    net: float = 0.0
    largest_win: float | None = None
    largest_loss: float | None = None
    max_consecutive_losses: int = 0
    series: list[dict[str, Any]] = field(default_factory=list)

    @property
    def win_rate(self) -> float | None:
        decided = self.wins + self.losses
        return round(self.wins / decided * 100.0, 2) if decided else None

    @property
    def average_win(self) -> float | None:
        return round(self.gross_profit / self.wins, 2) if self.wins else None

    @property
    def average_loss(self) -> float | None:
        return round(self.gross_loss / self.losses, 2) if self.losses else None

    @property
    def profit_factor(self) -> float | None:
        if self.gross_loss <= 0:
            return None
        return round(self.gross_profit / self.gross_loss, 3)

    @property
    def expectancy(self) -> float | None:
        decided = self.wins + self.losses
        return round(self.net / decided, 2) if decided else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "days": self.days,
            "since": self.since,
            "trades": self.trades,
            "wins": self.wins,
            "losses": self.losses,
            "breakeven": self.breakeven,
            "incomplete": self.incomplete,
            "win_rate": self.win_rate,
            "gross_profit": _round(self.gross_profit),
            "gross_loss": _round(self.gross_loss),
            "net": _round(self.net),
            "average_win": self.average_win,
            "average_loss": self.average_loss,
            "profit_factor": self.profit_factor,
            "expectancy": self.expectancy,
            "largest_win": _round(self.largest_win),
            "largest_loss": _round(self.largest_loss),
            "max_consecutive_losses": self.max_consecutive_losses,
            "series": self.series,
            "note": (
                "Only orders with a broker-reported profit are counted. Rows without "
                "one are reported as 'incomplete' and excluded from every ratio."
            ),
        }


def performance(
    *,
    account_id: str | None = None,
    days: int = 30,
    session_factory: sessionmaker[Session] | None = None,
) -> dict[str, Any]:
    """Realised performance over the last ``days`` days (UTC)."""

    window = max(1, int(days))
    since = datetime.now(timezone.utc) - timedelta(days=window)
    db = (session_factory or SessionLocal)()
    try:
        query = select(ExecutionRecord).where(ExecutionRecord.updated_at >= since)
        if account_id:
            query = query.where(ExecutionRecord.account_id == account_id)
        rows = db.execute(query.order_by(ExecutionRecord.updated_at)).scalars().all()
    finally:
        db.close()

    report = Performance(account_id=account_id, days=window, since=since.isoformat())
    buckets: dict[str, dict[str, Any]] = {}
    streak = 0
    for row in rows:
        if row.profit is None:
            report.incomplete += 1
            continue
        profit = float(row.profit)
        report.trades += 1
        report.net += profit
        day = (row.updated_at or row.created_at)
        if day.tzinfo is None:
            day = day.replace(tzinfo=timezone.utc)
        bucket = buckets.setdefault(
            day.date().isoformat(), {"day": day.date().isoformat(), "net": 0.0, "trades": 0}
        )
        bucket["net"] += profit
        bucket["trades"] += 1
        if profit > 0:
            report.wins += 1
            report.gross_profit += profit
            report.largest_win = profit if report.largest_win is None else max(report.largest_win, profit)
            streak = 0
        elif profit < 0:
            report.losses += 1
            report.gross_loss += -profit
            report.largest_loss = (
                profit if report.largest_loss is None else min(report.largest_loss, profit)
            )
            streak += 1
            report.max_consecutive_losses = max(report.max_consecutive_losses, streak)
        else:
            report.breakeven += 1
            streak = 0

    report.series = [
        {"day": item["day"], "net": round(item["net"], 2), "trades": item["trades"]}
        for item in sorted(buckets.values(), key=lambda item: item["day"])
    ]
    return report.to_dict()
