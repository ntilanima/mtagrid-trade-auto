"""Durable monitoring-event history.

Two facts drove this module:

1. **An undelivered event is the interesting one.** The row is written before any
   channel is tried, so "Telegram was down at 03:14" is visible afterwards.
2. **Events grow without bound if nobody stops them.** ``prune()`` enforces a count
   and age ceiling and reports what it removed rather than quietly deleting
   history.

Everything here is best effort: a monitoring store that can raise would turn a
Telegram outage into a trading failure.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.db.models import NotificationEvent
from app.observability.logging import scrub_text

logger = logging.getLogger(__name__)

__all__ = [
    "CATEGORIES",
    "SEVERITIES",
    "classify",
    "count_by_severity",
    "latest",
    "prune",
    "record",
    "summarise",
    "update_delivery",
]

SEVERITIES = ("info", "warning", "error", "critical")
CATEGORIES = ("engine", "broker", "risk", "execution", "market_data", "auth", "system")

#: Event name -> (severity, category). An event that is not listed is recorded as
#: info/system rather than dropped: an unknown name is still a fact.
_CLASSIFICATION: dict[str, tuple[str, str]] = {
    "engine_started": ("info", "engine"),
    "engine_stopped": ("info", "engine"),
    "engine_paused": ("warning", "engine"),
    "engine_error": ("error", "engine"),
    "engine_policy_pause": ("warning", "engine"),
    "order_submitted": ("info", "execution"),
    "order_rejected": ("warning", "execution"),
    "exposure_blocked": ("warning", "risk"),
    "risk_rejected": ("warning", "risk"),
    "kill_switch": ("critical", "risk"),
    "drawdown_warning": ("warning", "risk"),
    "market_data_failure": ("warning", "market_data"),
    "broker_connection_failure": ("error", "broker"),
    "mt5_connected": ("info", "broker"),
    "mt5_disconnected": ("warning", "broker"),
    "mt5_demo_verified": ("info", "broker"),
    "mt5_account_refused": ("critical", "broker"),
    "mt5_sync_failure": ("warning", "broker"),
    "mt5_market_data_unavailable": ("warning", "market_data"),
    "bot_started": ("info", "system"),
    "bot_stopped": ("info", "system"),
    "system_exception": ("critical", "system"),
    "notification_test": ("info", "system"),
    "daily_summary": ("info", "system"),
    "paper_trade_opened": ("info", "execution"),
    "paper_trade_closed": ("info", "execution"),
    "signal_generated": ("info", "engine"),
}


def classify(event: str) -> tuple[str, str]:
    """``(severity, category)`` for an event name."""

    return _CLASSIFICATION.get((event or "").strip(), ("info", "system"))


def _utcnow() -> datetime:
    return datetime.now(UTC)


#: A field whose *name* says it holds a secret is never stored, whatever its
#: shape. Scrubbing the text alone is not enough: ``password="hunter2"`` carries no
#: ``key=value`` pattern by the time it is a bare value.
_SENSITIVE_KEYS = (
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


def _is_sensitive_name(key: str) -> bool:
    name = str(key).strip().lower()
    return any(marker in name for marker in _SENSITIVE_KEYS)


def _scrub_fields(fields: Mapping[str, Any] | None) -> dict[str, str]:
    """Store strings only, with credential-like fragments removed.

    A payload is scrubbed *before* it is written: redacting on read would mean the
    secret was already in the database.
    """

    cleaned: dict[str, str] = {}
    for key, value in (fields or {}).items():
        if value is None:
            continue
        name = str(key)[:40]
        if _is_sensitive_name(name):
            cleaned[name] = "***REDACTED***"
            continue
        cleaned[name] = scrub_text(str(value))[:480]
    return cleaned


def record(
    event: str,
    message: str = "",
    *,
    fields: Mapping[str, Any] | None = None,
    account_id: str | None = None,
    engine_id: str | None = None,
    environment: str = "",
    source: str = "server",
    session_factory: sessionmaker[Session] | None = None,
) -> int | None:
    """Write one event row. Returns its id, or ``None`` if it could not be stored."""

    severity, category = classify(event)
    cleaned = _scrub_fields(fields)
    factory = session_factory or SessionLocal
    try:
        with factory() as session:
            row = NotificationEvent(
                occurred_at=_utcnow(),
                event=(event or "unknown")[:48],
                severity=severity,
                category=category,
                message=scrub_text(str(message or ""))[:4000],
                fields=cleaned,
                account_id=account_id or cleaned.get("account") or None,
                engine_id=engine_id or cleaned.get("engine") or None,
                environment=(environment or "")[:8],
                delivery_status="pending",
                source=(source or "server")[:32],
            )
            session.add(row)
            session.commit()
            return int(row.id)
    except Exception:  # noqa: BLE001 - monitoring must never break trading
        logger.warning(
            "notification event could not be stored",
            extra={"event": "notification_store_failed", "reason": event},
        )
        return None


def update_delivery(
    event_id: int | None,
    status: str,
    *,
    channel: str = "",
    error: str = "",
    session_factory: sessionmaker[Session] | None = None,
) -> None:
    """Record the delivery outcome of an already-stored event."""

    if not event_id:
        return
    factory = session_factory or SessionLocal
    try:
        with factory() as session:
            row = session.get(NotificationEvent, int(event_id))
            if row is None:
                return
            row.delivery_status = status[:12]
            if channel:
                row.delivery_channel = channel[:16]
            row.delivery_attempts = int(row.delivery_attempts or 0) + 1
            if error:
                row.delivery_error = scrub_text(str(error))[:200]
            if status == "delivered":
                row.delivered_at = _utcnow()
            session.commit()
    except Exception:  # noqa: BLE001 - marking is best effort
        logger.debug(
            "notification delivery state could not be recorded",
            extra={"event": "notification_mark_failed", "id": event_id},
        )


def _query(
    *,
    event: str | None = None,
    severity: str | None = None,
    category: str | None = None,
    account_id: str | None = None,
    delivery_status: str | None = None,
    since: datetime | None = None,
):
    stmt = select(NotificationEvent)
    if event:
        stmt = stmt.where(NotificationEvent.event == event)
    if severity:
        stmt = stmt.where(NotificationEvent.severity == severity)
    if category:
        stmt = stmt.where(NotificationEvent.category == category)
    if account_id:
        stmt = stmt.where(NotificationEvent.account_id == account_id)
    if delivery_status:
        stmt = stmt.where(NotificationEvent.delivery_status == delivery_status)
    if since:
        stmt = stmt.where(NotificationEvent.occurred_at >= since)
    return stmt


def _as_dict(row: NotificationEvent) -> dict[str, Any]:
    return {
        "id": row.id,
        "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
        "event": row.event,
        "severity": row.severity,
        "category": row.category,
        "message": row.message,
        "fields": row.fields or {},
        "account_id": row.account_id,
        "engine_id": row.engine_id,
        "environment": row.environment,
        "delivery": {
            "status": row.delivery_status,
            "channel": row.delivery_channel,
            "attempts": row.delivery_attempts,
            "error": row.delivery_error,
            "delivered_at": row.delivered_at.isoformat() if row.delivered_at else None,
        },
        "source": row.source,
    }


def latest(
    limit: int = 50,
    *,
    event: str | None = None,
    severity: str | None = None,
    category: str | None = None,
    account_id: str | None = None,
    delivery_status: str | None = None,
    days: int | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> list[dict[str, Any]]:
    """Newest first. A read that fails returns ``[]`` rather than raising."""

    factory = session_factory or SessionLocal
    since = _utcnow() - timedelta(days=days) if days else None
    try:
        with factory() as session:
            stmt = (
                _query(
                    event=event,
                    severity=severity,
                    category=category,
                    account_id=account_id,
                    delivery_status=delivery_status,
                    since=since,
                )
                .order_by(
                    NotificationEvent.occurred_at.desc(), NotificationEvent.id.desc()
                )
                .limit(max(1, min(int(limit), 500)))
            )
            return [_as_dict(row) for row in session.execute(stmt).scalars()]
    except Exception:  # noqa: BLE001
        logger.debug("notification history unavailable")
        return []


def count_by_severity(
    *, days: int = 7, session_factory: sessionmaker[Session] | None = None
) -> dict[str, int]:
    """Counts for the last ``days``, always containing every severity key."""

    factory = session_factory or SessionLocal
    counts = {name: 0 for name in SEVERITIES}
    since = _utcnow() - timedelta(days=days)
    try:
        with factory() as session:
            rows = session.execute(
                select(NotificationEvent.severity, func.count())
                .where(NotificationEvent.occurred_at >= since)
                .group_by(NotificationEvent.severity)
            ).all()
            for severity, count in rows:
                if severity in counts:
                    counts[severity] = int(count)
    except Exception:  # noqa: BLE001
        pass
    return counts


def summarise(
    *, days: int = 7, session_factory: sessionmaker[Session] | None = None
) -> dict[str, Any]:
    """A small payload for the console: counts plus the newest few events."""

    factory = session_factory or SessionLocal
    total = 0
    undelivered = 0
    try:
        with factory() as session:
            since = _utcnow() - timedelta(days=days)
            total = int(
                session.execute(
                    select(func.count())
                    .select_from(NotificationEvent)
                    .where(NotificationEvent.occurred_at >= since)
                ).scalar()
                or 0
            )
            undelivered = int(
                session.execute(
                    select(func.count())
                    .select_from(NotificationEvent)
                    .where(
                        NotificationEvent.occurred_at >= since,
                        NotificationEvent.delivery_status.in_(("pending", "failed")),
                    )
                ).scalar()
                or 0
            )
    except Exception:  # noqa: BLE001
        pass
    return {
        "days": days,
        "total": total,
        "undelivered": undelivered,
        "by_severity": count_by_severity(days=days, session_factory=factory),
        "recent": latest(20, days=days, session_factory=factory),
    }


def prune(
    *,
    keep_days: int = 30,
    keep_max: int = 5000,
    session_factory: sessionmaker[Session] | None = None,
) -> dict[str, int]:
    """Enforce a retention ceiling. Returns how many rows were removed and why.

    Two limits, because either alone is wrong: a quiet month must not pin rows
    forever, and a noisy hour must not fill the disk before the day limit bites.
    """

    factory = session_factory or SessionLocal
    removed_expired = 0
    removed_overflow = 0
    try:
        with factory() as session:
            cutoff = _utcnow() - timedelta(days=max(1, int(keep_days)))
            removed_expired = int(
                session.execute(
                    delete(NotificationEvent).where(
                        NotificationEvent.occurred_at < cutoff
                    )
                ).rowcount
                or 0
            )
            total = int(
                session.execute(
                    select(func.count()).select_from(NotificationEvent)
                ).scalar()
                or 0
            )
            overflow = max(0, total - max(1, int(keep_max)))
            if overflow:
                doomed = (
                    session.execute(
                        select(NotificationEvent.id)
                        .order_by(
                            NotificationEvent.occurred_at.asc(),
                            NotificationEvent.id.asc(),
                        )
                        .limit(overflow)
                    )
                    .scalars()
                    .all()
                )
                if doomed:
                    removed_overflow = int(
                        session.execute(
                            delete(NotificationEvent).where(
                                NotificationEvent.id.in_(list(doomed))
                            )
                        ).rowcount
                        or 0
                    )
            session.commit()
    except Exception:  # noqa: BLE001
        logger.warning(
            "notification retention could not run",
            extra={"event": "notification_prune_failed"},
        )
    return {
        "removed_expired": removed_expired,
        "removed_overflow": removed_overflow,
        "keep_days": int(keep_days),
        "keep_max": int(keep_max),
    }


