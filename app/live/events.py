"""The durable event stream behind the Live Trading Room.

Every row here was written by the component that performed the transition: the
engine that scanned, the risk gate that approved or refused, the executor that
submitted, the adapter that confirmed a fill, the ledger that opened or closed a
position. The browser never creates an event by asking for an update.

``id`` is the cursor. It is a database sequence, so it is shared by every process
and survives a restart; a reconnecting socket asks for ``id > cursor`` and gets
exactly the events it missed. There is no process-local history that a production
recovery would lose.
"""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.db.models import LiveEventRecord
from app.observability.logging import scrub_text

__all__ = [
    "EVENT_TYPES",
    "SEVERITY",
    "event_payload",
    "latest_event_at",
    "latest_events",
    "prune_events",
    "publish_event",
    "query_events",
]

logger = logging.getLogger(__name__)

#: Every lifecycle event the room renders. The required set plus the two
#: non-veto agent outcomes, so the agent panel can show an approval as well as a
#: veto without inventing a category at the UI.
EVENT_TYPES: tuple[str, ...] = (
    "MARKET_SCAN_STARTED",
    "MARKET_SCAN_COMPLETED",
    "MARKET_CONDITION_DETECTED",
    "STRATEGY_SELECTED",
    "SIGNAL_GENERATED",
    "SIGNAL_REJECTED",
    "ANALYST_APPROVED",
    "SKEPTIC_VETOED",
    "SKEPTIC_APPROVED",
    "RISK_APPROVED",
    "RISK_REJECTED",
    "ORDER_PREPARED",
    "ORDER_SUBMITTED",
    "ORDER_ACCEPTED",
    "ORDER_FILLED",
    "ORDER_REJECTED",
    "POSITION_OPENED",
    "POSITION_UPDATED",
    "STOP_LOSS_UPDATED",
    "TAKE_PROFIT_UPDATED",
    "POSITION_PARTIALLY_CLOSED",
    "POSITION_CLOSED",
    "ENGINE_STARTED",
    "ENGINE_STOPPED",
    "ENGINE_RECOVERED",
    "BROKER_DISCONNECTED",
    "BROKER_RECONNECTED",
    "MARKET_DATA_STALE",
)

_WARNING = {
    "SIGNAL_REJECTED",
    "SKEPTIC_VETOED",
    "RISK_REJECTED",
    "ORDER_REJECTED",
    "MARKET_DATA_STALE",
    "ENGINE_RECOVERED",
}
_ERROR = {"BROKER_DISCONNECTED"}

SEVERITY: dict[str, str] = {
    event: (
        "error"
        if event in _ERROR
        else "warning"
        if event in _WARNING
        else "info"
    )
    for event in EVENT_TYPES
}

_SENSITIVE_MARKERS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "private_key",
    "refresh_token",
    "access_token",
)


def _is_sensitive(key: str) -> bool:
    name = str(key).strip().lower()
    return any(marker in name for marker in _SENSITIVE_MARKERS)


def _clean(value: Any, depth: int = 0) -> Any:
    """Scrub a detail value before it is stored or sent."""

    if depth > 5:
        return scrub_text(str(value))[:240]
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in list(value.items())[:60]:
            name = str(key)[:64]
            cleaned[name] = (
                "***REDACTED***" if _is_sensitive(name) else _clean(item, depth + 1)
            )
        return cleaned
    if isinstance(value, (list, tuple, set)):
        return [_clean(item, depth + 1) for item in list(value)[:60]]
    if isinstance(value, str):
        return scrub_text(value)[:2000]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return scrub_text(str(value))[:400]

def publish_event(
    event_type: str,
    *,
    account_id: str | None = None,
    engine_id: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
    severity: str | None = None,
    source: str = "engine",
    message: str = "",
    detail: Mapping[str, Any] | None = None,
    signal_id: str | None = None,
    plan_id: str | None = None,
    order_id: str | None = None,
    position_id: str | None = None,
    occurred_at: datetime | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> int | None:
    """Persist one event. Returns its stream cursor, or ``None`` on a store failure.

    Monitoring must never break trading, so this function logs and returns rather
    than raising. A missing event is visible in the log; a failed order is not
    acceptable collateral for a full event table.
    """

    name = str(event_type or "").strip().upper()
    if name not in SEVERITY:
        # An unknown name is still a fact, but it must not sit in a filter the UI
        # cannot render. Record it with the generic severity and keep the name.
        name = name[:40] or "UNKNOWN"
    factory = session_factory or SessionLocal
    try:
        with factory() as session:
            row = LiveEventRecord(
                event_id=str(uuid.uuid4()),
                occurred_at=occurred_at or datetime.now(UTC),
                account_id=(str(account_id)[:36] if account_id else None),
                engine_id=(str(engine_id)[:36] if engine_id else None),
                symbol=(str(symbol).upper()[:16] if symbol else None),
                timeframe=(str(timeframe).upper()[:8] if timeframe else None),
                event_type=name,
                severity=(severity or SEVERITY.get(name, "info"))[:12],
                source=(source or "engine")[:32],
                message=scrub_text(str(message or ""))[:2000],
                detail=_clean(dict(detail or {})),
                signal_id=(str(signal_id)[:64] if signal_id else None),
                plan_id=(str(plan_id)[:64] if plan_id else None),
                order_id=(str(order_id)[:64] if order_id else None),
                position_id=(str(position_id)[:64] if position_id else None),
            )
            session.add(row)
            session.commit()
            return int(row.id)
    except Exception as exc:  # noqa: BLE001 - monitoring is not on the trading path
        logger.warning(
            "Live event could not be stored",
            extra={
                "event": "live_event_store_failed",
                "type": name,
                "account": account_id,
                "reason": type(exc).__name__,
            },
        )
        return None


def event_payload(row: LiveEventRecord) -> dict[str, Any]:
    """The wire shape. Exactly the fields the room is allowed to see."""

    return {
        "id": row.id,
        "event_id": row.event_id,
        "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
        "account_id": row.account_id,
        "engine_id": row.engine_id,
        "symbol": row.symbol,
        "timeframe": row.timeframe,
        "event_type": row.event_type,
        "severity": row.severity,
        "source": row.source,
        "message": row.message,
        "detail": dict(row.detail or {}),
        "signal_id": row.signal_id,
        "plan_id": row.plan_id,
        "order_id": row.order_id,
        "position_id": row.position_id,
    }


def query_events(
    *,
    account_ids: Iterable[str] | None,
    since_id: int = 0,
    event_types: Iterable[str] | None = None,
    symbol: str | None = None,
    limit: int = 200,
    ascending: bool = True,
    session: Session | None = None,
) -> list[LiveEventRecord]:
    """Read the stream for a set of accounts, from ``since_id`` (exclusive).

    ``account_ids`` is the authorization scope, not a convenience filter: an
    empty iterable returns nothing, so a caller that failed to resolve an account
    cannot accidentally read every account's events.
    """

    allowed = [str(item) for item in (account_ids or []) if item]
    if not allowed:
        return []
    owns_session = session is None
    db = session or SessionLocal()
    try:
        stmt = select(LiveEventRecord).where(
            LiveEventRecord.account_id.in_(allowed),
            LiveEventRecord.id > max(0, int(since_id)),
        )
        if event_types:
            wanted = [str(item).upper() for item in event_types if item]
            if wanted:
                stmt = stmt.where(LiveEventRecord.event_type.in_(wanted))
        if symbol:
            stmt = stmt.where(LiveEventRecord.symbol == str(symbol).upper())
        order = LiveEventRecord.id.asc() if ascending else LiveEventRecord.id.desc()
        stmt = stmt.order_by(order).limit(max(1, min(int(limit), 1000)))
        return list(db.execute(stmt).scalars().all())
    finally:
        if owns_session:
            db.close()


def latest_events(
    *,
    account_ids: Iterable[str] | None,
    limit: int = 100,
    event_types: Iterable[str] | None = None,
    session: Session | None = None,
) -> list[dict[str, Any]]:
    rows = query_events(
        account_ids=account_ids,
        since_id=0,
        event_types=event_types,
        limit=limit,
        ascending=False,
        session=session,
    )
    return [event_payload(row) for row in rows]


def latest_event_at(
    *, account_ids: Iterable[str] | None, session: Session | None = None
) -> str | None:
    allowed = [str(item) for item in (account_ids or []) if item]
    if not allowed:
        return None
    owns_session = session is None
    db = session or SessionLocal()
    try:
        value = db.execute(
            select(func.max(LiveEventRecord.occurred_at)).where(
                LiveEventRecord.account_id.in_(allowed)
            )
        ).scalar_one_or_none()
        return value.isoformat() if value else None
    finally:
        if owns_session:
            db.close()


def prune_events(
    *, keep_days: int = 30, keep_max: int = 50_000, session: Session | None = None
) -> dict[str, int]:
    """Enforce a retention ceiling without deleting the recent stream."""

    owns_session = session is None
    db = session or SessionLocal()
    removed_expired = removed_overflow = 0
    try:
        cutoff = datetime.now(UTC) - timedelta(days=max(1, int(keep_days)))
        removed_expired = int(
            db.execute(
                delete(LiveEventRecord).where(LiveEventRecord.occurred_at < cutoff)
            ).rowcount
            or 0
        )
        total = int(
            db.execute(select(func.count()).select_from(LiveEventRecord)).scalar() or 0
        )
        overflow = max(0, total - max(1, int(keep_max)))
        if overflow:
            doomed = (
                db.execute(
                    select(LiveEventRecord.id)
                    .order_by(LiveEventRecord.id.asc())
                    .limit(overflow)
                )
                .scalars()
                .all()
            )
            if doomed:
                removed_overflow = int(
                    db.execute(
                        delete(LiveEventRecord).where(
                            LiveEventRecord.id.in_(list(doomed))
                        )
                    ).rowcount
                    or 0
                )
        db.commit()
    except Exception:  # noqa: BLE001 - retention is best effort
        db.rollback()
    finally:
        if owns_session:
            db.close()
    return {
        "removed_expired": removed_expired,
        "removed_overflow": removed_overflow,
        "keep_days": int(keep_days),
        "keep_max": int(keep_max),
    }

