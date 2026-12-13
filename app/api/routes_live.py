"""Live Trading Room reads: account list, snapshot, event types and a polling
fallback for the stream.

The WebSocket is the primary transport. These HTTP routes exist so a page can
render before the socket opens, and so an operator can read the same data with
``curl`` when diagnosing a connection.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.live import service as live_service
from app.live.events import EVENT_TYPES, SEVERITY, event_payload, query_events

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/trading-room", tags=["live-trading-room"])


def _http(exc: live_service.LiveRoomError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": str(exc)},
    )


@router.get("/accounts")
def live_accounts() -> dict[str, Any]:
    """Paper, MT5 demo and cTrader demo accounts only."""

    accounts = live_service.monitored_accounts()
    return {
        "count": len(accounts),
        "accounts": accounts,
        "filters": [
            {"id": "all", "label": "All accounts"},
            {"id": "paper", "label": "Paper Account", "match": "PAPER"},
            {"id": "mt5", "label": "MT5 Demo", "match": "MT5 DEMO"},
            {"id": "ctrader", "label": "cTrader Demo", "match": "cTRADER DEMO"},
        ],
        "note": (
            "Only paper and broker demo accounts appear here. A live account is "
            "outside this build's monitoring scope."
        ),
    }


@router.get("/event-types")
def live_event_types() -> dict[str, Any]:
    return {
        "count": len(EVENT_TYPES),
        "event_types": list(EVENT_TYPES),
        "severity": dict(SEVERITY),
    }


@router.get("/accounts/{account_id}/snapshot")
def live_snapshot(account_id: str) -> dict[str, Any]:
    try:
        return live_service.account_snapshot(account_id)
    except live_service.LiveRoomError as exc:
        raise _http(exc) from exc


@router.get("/accounts/{account_id}/events")
def live_events(
    account_id: str,
    since_id: int = Query(default=0, ge=0),
    types: str = "",
    symbol: str = "",
    limit: int = Query(default=200, ge=1, le=1000),
    ascending: bool = True,
) -> dict[str, Any]:
    try:
        live_service.resolve_account(account_id)
    except live_service.LiveRoomError as exc:
        raise _http(exc) from exc
    wanted = [item.strip().upper() for item in types.split(",") if item.strip()]
    rows = query_events(
        account_ids=[account_id],
        since_id=since_id,
        event_types=wanted or None,
        symbol=symbol or None,
        limit=limit,
        ascending=ascending,
    )
    payloads = [event_payload(row) for row in rows]
    cursor = max((row.id for row in rows), default=max(0, since_id))
    return {
        "account_id": account_id,
        "events": payloads,
        "cursor": int(cursor),
        "count": len(payloads),
        "note": (
            "Persisted lifecycle events. The id is the reconnect cursor: request "
            "id > cursor to receive only what this client missed."
        ),
    }
