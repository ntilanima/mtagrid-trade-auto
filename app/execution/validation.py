"""Compare paper fills with broker execution.

The panel uses this to validate a demo run against the paper simulation: the
same signal is filled twice, once by the paper engine and once by the broker,
and the two must agree on symbol, side, volume and entry price before the
demo path can be trusted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import PaperPosition, PaperTrade
from app.paper.service import PaperTradingService

VOLUME_TOLERANCE = 1e-9
ENTRY_TOLERANCE_PIPS = 2.0


def _start_of_day(now: datetime | None = None) -> datetime:
    moment = now or datetime.now(timezone.utc)
    return moment.replace(hour=0, minute=0, second=0, microsecond=0)


def _paper_today(session: Session, account_id: int, now: datetime | None = None) -> tuple[int, float]:
    start = _start_of_day(now)
    count = session.execute(
        select(func.count(PaperTrade.id)).where(
            PaperTrade.account_id == account_id,
            PaperTrade.closed_at >= start,
        )
    ).scalar_one()
    pnl = session.execute(
        select(func.coalesce(func.sum(PaperTrade.pnl), 0.0)).where(
            PaperTrade.account_id == account_id,
            PaperTrade.closed_at >= start,
        )
    ).scalar_one()
    return int(count or 0), round(float(pnl or 0.0), 2)


def _paper_open_positions(service: PaperTradingService) -> list[dict[str, Any]]:
    account = service.get_account()
    rows = service.open_positions(account)
    return [
        {
            "symbol": row.symbol,
            "side": str(row.direction).upper(),
            "volume": round(float(row.lots), 4),
            "entry_price": round(float(row.entry_price), 6),
        }
        for row in rows
    ]


def _broker_open_positions(broker_positions: Sequence[Any]) -> list[dict[str, Any]]:
    rows = []
    for position in broker_positions:
        side = getattr(position, "side", None)
        side_value = getattr(side, "value", side)
        rows.append(
            {
                "symbol": getattr(position, "symbol", None),
                "side": str(side_value).upper(),
                "volume": round(float(getattr(position, "volume", 0.0)), 4),
                "entry_price": round(float(getattr(position, "entry_price", 0.0)), 6),
            }
        )
    return rows


def compare_paper_and_broker(
    session: Session,
    *,
    broker_positions: Sequence[Any] = (),
    broker_daily: Mapping[str, Any] | None = None,
    broker_trades_today: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return a comparison payload, or ``available=False`` when paper data is absent."""

    try:
        from app.db.models import PaperAccount

        # A read-only GET must not bootstrap a paper account. If none exists
        # the comparison is simply unavailable.
        account_row = session.execute(
            select(PaperAccount).order_by(PaperAccount.id)
        ).scalars().first()
        if account_row is None:
            return {"available": False, "reason": "no paper account"}

        service = PaperTradingService(session)
        account = service.get_account()
        paper_positions = _paper_open_positions(service)
        paper_trades, paper_realised = _paper_today(session, account.id, now)
        paper_equity = round(float(service.equity(account)), 2)
        paper_balance = round(float(account.balance), 2)
    except Exception as exc:  # pragma: no cover - schema or data issue
        return {"available": False, "reason": type(exc).__name__}

    broker_positions_list = _broker_open_positions(broker_positions)
    broker_realised = None
    if isinstance(broker_daily, Mapping):
        broker_realised = broker_daily.get("realised_pnl")
        if broker_realised is None:
            broker_realised = broker_daily.get("realised")

    # Match open positions by symbol and side. A position is "matched" when the
    # volume and the entry price agree within tolerance; otherwise it is a
    # mismatch, not a match, so a discrepancy cannot be hidden.
    paper_keys = {(row["symbol"], row["side"]): row for row in paper_positions}
    broker_keys = {(row["symbol"], row["side"]): row for row in broker_positions_list}

    matched: list[dict[str, Any]] = []
    volume_mismatch: list[dict[str, Any]] = []
    entry_mismatch: list[dict[str, Any]] = []
    paper_only: list[dict[str, Any]] = []
    broker_only: list[dict[str, Any]] = []

    for key in sorted(set(paper_keys) | set(broker_keys)):
        paper_row = paper_keys.get(key)
        broker_row = broker_keys.get(key)
        if paper_row is None:
            broker_only.append(broker_row)
            continue
        if broker_row is None:
            paper_only.append(paper_row)
            continue
        volume_ok = abs(paper_row["volume"] - broker_row["volume"]) <= VOLUME_TOLERANCE
        entry_ok = abs(paper_row["entry_price"] - broker_row["entry_price"]) <= (
            ENTRY_TOLERANCE_PIPS * 0.0001
        )
        if volume_ok and entry_ok:
            matched.append(
                {
                    "symbol": key[0],
                    "side": key[1],
                    "volume": paper_row["volume"],
                    "entry_price": paper_row["entry_price"],
                }
            )
        else:
            if not volume_ok:
                volume_mismatch.append(
                    {
                        "symbol": key[0],
                        "side": key[1],
                        "paper_volume": paper_row["volume"],
                        "broker_volume": broker_row["volume"],
                    }
                )
            if not entry_ok:
                entry_mismatch.append(
                    {
                        "symbol": key[0],
                        "side": key[1],
                        "paper_entry": paper_row["entry_price"],
                        "broker_entry": broker_row["entry_price"],
                    }
                )

    realised_diff = None
    if broker_realised is not None:
        realised_diff = round(paper_realised - float(broker_realised), 2)

    broker_trades = (
        int(broker_trades_today)
        if broker_trades_today is not None
        else None
    )

    #: A sandbox paper ledger (``trading_account_id`` is NULL) is not a mirror of
    #: any broker account.  Comparing the two is still useful evidence, but a
    #: difference is expected rather than an inconsistency, and the console must
    #: be able to say so instead of showing a permanent REVIEW badge.
    independent = account.trading_account_id is None

    return {
        "available": True,
        "comparable": not independent,
        "basis": "independent_ledgers" if independent else "mirrored_books",
        "paper": {
            "open_positions": paper_positions,
            "trades_today": paper_trades,
            "realised_pnl_today": paper_realised,
            "balance": paper_balance,
            "equity": paper_equity,
        },
        "broker": {
            "open_positions": broker_positions_list,
            "trades_today": broker_trades,
            "realised_pnl_today": (
                None if broker_realised is None else round(float(broker_realised), 2)
            ),
        },
        "diff": {
            "matched_positions": len(matched),
            "matched": matched,
            "paper_only": paper_only,
            "broker_only": broker_only,
            "volume_mismatch": volume_mismatch,
            "entry_mismatch": entry_mismatch,
            "realised_pnl_diff": realised_diff,
            "trades_today_diff": (
                None
                if broker_trades is None
                else paper_trades - broker_trades
            ),
        },
        "consistent": (
            len(paper_only) == 0
            and len(broker_only) == 0
            and len(volume_mismatch) == 0
            and len(entry_mismatch) == 0
            and (realised_diff is None or abs(realised_diff) < 0.01)
        ),
    }
