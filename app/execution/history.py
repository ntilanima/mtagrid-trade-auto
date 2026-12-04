"""Durable order and event reads for the command centre.

Everything here is a **database** query. The command centre must never open a
broker session: a dashboard that polls every few seconds would otherwise turn one
browser tab into a load test on the broker's API. Broker truth is served by the
explicit per-account endpoints (`/api/accounts/{id}/snapshot|positions`), and this
module says so by only returning what the platform itself recorded.
"""

from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.db.models import ExecutionEvent, ExecutionRecord
from app.execution.state import CLOSED_STATUSES, OPEN_STATUSES

__all__ = [
    "events_for_order",
    "open_orders",
    "order_counts_today",
    "orders_for_account",
    "recent_events",
]


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _order(row: ExecutionRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "client_order_id": row.client_order_id,
        "broker": row.broker,
        "symbol": row.symbol,
        "side": row.side,
        "order_type": row.order_type,
        "volume": round(float(row.volume or 0.0), 4),
        "stop_price": row.stop_price,
        "target_price": row.target_price,
        "status": row.status,
        "broker_order_id": row.broker_order_id,
        "filled_volume": round(float(row.filled_volume or 0.0), 4),
        "average_price": row.average_price,
        "commission": row.commission,
        "swap": row.swap,
        "profit": row.profit,
        "code": row.code or "",
        "message": row.message or "",
        "mode": row.mode,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _event(row: ExecutionEvent) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "client_order_id": row.client_order_id,
        "broker": row.broker,
        "stage": row.stage,
        "outcome": row.outcome,
        "symbol": row.symbol,
        "side": row.side,
        "code": row.code or "",
        "message": row.message or "",
        "detail": dict(row.detail or {}),
        "created_at": _iso(row.created_at),
    }



def open_orders(
    *, limit: int = 200, session_factory: sessionmaker[Session] | None = None
) -> list[dict[str, Any]]:
    """Orders the platform still considers open (not closed or rejected)."""

    db = (session_factory or SessionLocal)()
    try:
        rows = db.execute(
            select(ExecutionRecord)
            .where(ExecutionRecord.status.in_(OPEN_STATUSES))
            .order_by(ExecutionRecord.updated_at.desc())
            .limit(max(1, limit))
        ).scalars().all()
        return [_order(row) for row in rows]
    finally:
        db.close()


def orders_for_account(
    account_id: str,
    *,
    limit: int = 100,
    session_factory: sessionmaker[Session] | None = None,
) -> list[dict[str, Any]]:
    db = (session_factory or SessionLocal)()
    try:
        rows = db.execute(
            select(ExecutionRecord)
            .where(ExecutionRecord.account_id == account_id)
            .order_by(ExecutionRecord.updated_at.desc())
            .limit(max(1, limit))
        ).scalars().all()
        return [_order(row) for row in rows]
    finally:
        db.close()


def order_counts_today(
    *, day: datetime | None = None, session_factory: sessionmaker[Session] | None = None
) -> dict[str, Any]:
    """Counts since 00:00 UTC, by status and by account.  No money is summed."""

    now = day or datetime.now(timezone.utc)
    start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
    db = (session_factory or SessionLocal)()
    try:
        status_rows = db.execute(
            select(ExecutionRecord.status, func.count())
            .where(ExecutionRecord.created_at >= start)
            .group_by(ExecutionRecord.status)
        ).all()
        account_rows = db.execute(
            select(ExecutionRecord.account_id, func.count())
            .where(ExecutionRecord.created_at >= start)
            .group_by(ExecutionRecord.account_id)
        ).all()
        by_status = {str(status): int(count) for status, count in status_rows}
        return {
            "since": start.isoformat(),
            "total": sum(by_status.values()),
            "submitted": sum(
                count
                for status, count in by_status.items()
                if status not in ("reserved", "duplicate")
            ),
            "open": sum(
                count for status, count in by_status.items() if status in OPEN_STATUSES
            ),
            "closed": sum(
                count for status, count in by_status.items() if status in CLOSED_STATUSES
            ),
            "rejected": by_status.get("rejected", 0),
            "duplicate": by_status.get("duplicate", 0),
            "by_status": by_status,
            "by_account": {
                (account or "unassigned"): int(count) for account, count in account_rows
            },
        }
    finally:
        db.close()



def recent_events(
    *,
    limit: int = 50,
    account_id: str | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> list[dict[str, Any]]:
    db = (session_factory or SessionLocal)()
    try:
        query = (
            select(ExecutionEvent).order_by(ExecutionEvent.id.desc()).limit(max(1, limit))
        )
        if account_id:
            query = query.where(ExecutionEvent.account_id == account_id)
        return [_event(row) for row in db.execute(query).scalars().all()]
    finally:
        db.close()


def events_for_order(
    broker: str,
    client_order_id: str,
    *,
    limit: int = 50,
    session_factory: sessionmaker[Session] | None = None,
) -> list[dict[str, Any]]:
    db = (session_factory or SessionLocal)()
    try:
        rows = db.execute(
            select(ExecutionEvent)
            .where(
                ExecutionEvent.broker == broker,
                ExecutionEvent.client_order_id == client_order_id,
            )
            .order_by(ExecutionEvent.id)
            .limit(max(1, limit))
        ).scalars().all()
        return [_event(row) for row in rows]
    finally:
        db.close()
