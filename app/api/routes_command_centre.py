"""Command centre API: one durable snapshot, activity, performance, notifications.

Every read here is answered from the platform's own records. The snapshot says so
in its payload (``source.broker_io: false``) and points at the endpoints that do
open a broker session, so the console never implies a live broker figure it did not
read.

The notification preview renders exactly what would be sent, and never sends it:
checking the wiring must not be able to message a real chat.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.analytics.ledger import performance
from app.command_centre.service import snapshot
from app.execution.history import recent_events
from app.observability.notifications import EVENTS, get_notifier

logger = logging.getLogger(__name__)

router = APIRouter(tags=["command-centre"])


@router.get("/api/command-centre")
def command_centre(activity_limit: int = Query(default=25, ge=1, le=200)) -> dict[str, Any]:
    """Engines, accounts, orders, risk, performance and notifications in one read."""

    return snapshot(activity_limit=activity_limit)


@router.get("/api/command-centre/activity")
def command_centre_activity(
    limit: int = Query(default=50, ge=1, le=500),
    account_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """The append-only execution event stream, newest first."""

    events = recent_events(limit=limit, account_id=account_id)
    return {
        "account_id": account_id,
        "count": len(events),
        "events": events,
        "note": (
            "Execution events are written by the platform as it acts. An account "
            "filter is exact: rows written before accounts existed have no account id."
        ),
    }


@router.get("/api/analytics/performance")
def analytics_performance(
    account_id: str | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
) -> dict[str, Any]:
    """Realised performance from settled orders, with the sample stated."""

    return performance(account_id=account_id, days=days)


@router.get("/api/notifications/status")
def notification_status() -> dict[str, Any]:
    status = get_notifier().status()
    status["event_catalogue"] = list(EVENTS)
    status["note"] = (
        "Notifications are monitoring only. They cannot open, close or resize a "
        "position, and trading never depends on delivery."
    )
    return status


class PreviewRequest(BaseModel):
    event: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=500)
    fields: dict[str, str] | None = None


@router.post("/api/notifications/preview")
def notification_preview(payload: PreviewRequest) -> dict[str, Any]:
    """Render a message exactly as it would be sent, without sending it."""

    if payload.event not in EVENTS:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "UNKNOWN_NOTIFICATION_EVENT",
                "message": f"event must be one of: {', '.join(EVENTS)}",
            },
        )
    notifier = get_notifier()
    text = notifier.render(payload.event, payload.message, **(payload.fields or {}))
    return {
        "event": payload.event,
        "text": text,
        "delivered": False,
        "enabled": notifier.enabled,
        "note": "Preview only: nothing was sent and no chat was contacted.",
    }
