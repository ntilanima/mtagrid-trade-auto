"""Account-scoped WebSocket for the Live Trading Room.

Authentication is the same documented subprotocol as ``/ws/operations``::

    new WebSocket(url, ["mtaagrid", "bearer.<api-key-or-access-token>"])

The credential never goes in the query string. A refused handshake is accepted
and closed with 4401/4403/4404 so the client can tell "sign in" from "this account
is not yours" from a transient outage.

Delivery is a **database tail**, not a process-local broadcast. Every event row has
a monotonic ``id``; each socket keeps a cursor and asks for ``id > cursor``. That
works across multiple worker processes, survives a restart, and gives a
reconnecting browser exactly the events it missed. The client also receives the
``event_id`` so it can de-duplicate a batch it has already applied.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.routes_operations_ws import PROTOCOL, authenticate, origin_allowed
from app.live import service as live_service
from app.live.events import EVENT_TYPES, event_payload, latest_event_at, query_events

logger = logging.getLogger(__name__)

router = APIRouter(tags=["live-trading-room"])

POLL_SECONDS = 0.75
HEARTBEAT_SECONDS = 15.0
BATCH_LIMIT = 200
MAX_FILTER_LENGTH = 64

_ACTIVE_CONNECTIONS = 0


def active_connections() -> int:
    return _ACTIVE_CONNECTIONS


def _types(raw: str) -> list[str]:
    wanted = [
        item.strip().upper() for item in str(raw or "").split(",") if item.strip()
    ]
    return [item for item in wanted if item in EVENT_TYPES]


def _symbol(raw: str) -> str | None:
    text = str(raw or "").strip().upper()
    return text[:MAX_FILTER_LENGTH] or None


async def _all_accounts_snapshot(account_ids: list[str]) -> dict[str, Any]:
    """Stream-first overview for "All accounts"; no broker session per account."""

    from app.live.events import latest_events

    accounts = await asyncio.to_thread(live_service.monitored_accounts)
    events = await asyncio.to_thread(
        latest_events, account_ids=account_ids, limit=100
    )
    by_currency: dict[str, dict[str, float]] = {}
    for account in accounts:
        currency = str(account.get("currency") or "USD")
        bucket = by_currency.setdefault(
            currency,
            {"balance": 0.0, "equity": 0.0, "open_positions": 0, "accounts": 0},
        )
        bucket["accounts"] += 1
        for field in ("balance", "equity"):
            value = account.get(field)
            if isinstance(value, (int, float)):
                bucket[field] += float(value)
        bucket["open_positions"] += int(account.get("open_positions") or 0)
    return {
        "schema": 1,
        "mode": "all",
        "accounts": accounts,
        "money_by_currency": {
            currency: {
                key: round(value, 2) if isinstance(value, float) else value
                for key, value in totals.items()
            }
            for currency, totals in by_currency.items()
        },
        "counts": {
            "accounts": len(accounts),
            "open_positions": sum(
                int(a.get("open_positions") or 0) for a in accounts
            ),
        },
        "events": events,
        "cursor": int(events[0]["id"]) if events else 0,
        "warnings": [
            "All-accounts view is the stream and per-account overview. Select one "
            "account for its live positions, execution tape, market monitor and "
            "agent activity."
        ],
    }


async def _reader(websocket: WebSocket, messages: asyncio.Queue) -> None:
    while True:
        try:
            message = await websocket.receive_json()
        except WebSocketDisconnect:
            await messages.put(None)
            return
        except Exception:  # noqa: BLE001 - malformed frame ends the stream
            await messages.put(None)
            return
        await messages.put(message)


def _now() -> str:
    from datetime import datetime

    return datetime.now(UTC).isoformat()


async def _stream(
    websocket: WebSocket,
    *,
    account_ids: list[str],
    cursor: int,
    event_types: list[str],
    symbol: str | None,
) -> None:
    messages: asyncio.Queue = asyncio.Queue()
    reader = asyncio.create_task(_reader(websocket, messages))
    last_heartbeat = 0.0
    loop = asyncio.get_running_loop()
    try:
        while True:
            try:
                message = await asyncio.wait_for(messages.get(), timeout=POLL_SECONDS)
            except TimeoutError:
                message = "__poll__"
            if message is None:
                return
            if isinstance(message, dict):
                kind = message.get("type")
                if kind == "ping":
                    await websocket.send_json(
                        {"type": "pong", "cursor": cursor, "server_time": _now()}
                    )
                    continue
                if kind == "filter":
                    raw_types = message.get("types")
                    event_types = _types(
                        ",".join(raw_types) if isinstance(raw_types, list) else raw_types
                    )
                    symbol = _symbol(message.get("symbol", ""))
                    await websocket.send_json(
                        {
                            "type": "filtered",
                            "types": event_types,
                            "symbol": symbol,
                            "cursor": cursor,
                        }
                    )
                    continue
                if kind == "resume":
                    requested = message.get("since_id")
                    if isinstance(requested, int) and requested >= 0:
                        cursor = requested
                        await websocket.send_json(
                            {"type": "resumed", "cursor": cursor}
                        )
                    continue

            rows = await asyncio.to_thread(
                query_events,
                account_ids=account_ids,
                since_id=cursor,
                event_types=event_types or None,
                symbol=symbol,
                limit=BATCH_LIMIT,
                ascending=True,
            )
            if rows:
                payloads = [event_payload(row) for row in rows]
                cursor = int(rows[-1].id)
                await websocket.send_json(
                    {
                        "type": "events",
                        "events": payloads,
                        "cursor": cursor,
                        "count": len(payloads),
                        "server_time": _now(),
                    }
                )
                if len(rows) >= BATCH_LIMIT:
                    continue

            now = loop.time()
            if now - last_heartbeat >= HEARTBEAT_SECONDS:
                last_heartbeat = now
                latest = await asyncio.to_thread(
                    latest_event_at, account_ids=account_ids
                )
                await websocket.send_json(
                    {
                        "type": "heartbeat",
                        "cursor": cursor,
                        "last_event_at": latest,
                        "server_time": _now(),
                    }
                )
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)



@router.websocket("/ws/trading-room")
async def live_socket(websocket: WebSocket) -> None:
    if not origin_allowed(websocket):
        await websocket.accept(subprotocol=PROTOCOL)
        await websocket.close(code=4403, reason="ORIGIN_REFUSED")
        return
    identity = authenticate(websocket)
    if identity is None:
        await websocket.accept(subprotocol=PROTOCOL)
        await websocket.close(code=4401, reason="AUTH_REQUIRED")
        return

    query = websocket.query_params
    account_id = str(query.get("account_id") or "").strip()
    try:
        since_id = max(0, int(query.get("since_id") or 0))
    except ValueError:
        since_id = 0
    event_types = _types(query.get("types") or "")
    symbol = _symbol(query.get("symbol") or "")

    try:
        if account_id:
            await asyncio.to_thread(live_service.resolve_account, account_id)
            account_ids = [account_id]
            snapshot = await asyncio.to_thread(
                live_service.account_snapshot, account_id
            )
        else:
            accounts = await asyncio.to_thread(live_service.monitored_accounts)
            account_ids = [row["id"] for row in accounts]
            if not account_ids:
                raise live_service.LiveRoomError(
                    "no paper or broker demo account is registered",
                    code="NO_MONITORED_ACCOUNTS",
                    status_code=404,
                )
            snapshot = await _all_accounts_snapshot(account_ids)
    except live_service.LiveRoomError as exc:
        await websocket.accept(subprotocol=PROTOCOL)
        code = 4404 if exc.status_code == 404 else 4403
        await websocket.close(code=code, reason=exc.code)
        return

    global _ACTIVE_CONNECTIONS

    await websocket.accept(subprotocol=PROTOCOL)
    _ACTIVE_CONNECTIONS += 1
    cursor = max(since_id, int(snapshot.get("cursor") or 0))
    await websocket.send_json(
        {
            "type": "ready",
            "schema": 1,
            "account_id": account_id or None,
            "accounts": account_ids,
            "event_types": list(EVENT_TYPES),
            "heartbeat_seconds": HEARTBEAT_SECONDS,
            "cursor": cursor,
            "server_time": _now(),
            "user": {
                "id": identity.get("id"),
                "role": identity.get("role"),
                "kind": identity.get("kind"),
            },
        }
    )
    await websocket.send_json({"type": "snapshot", "data": snapshot})
    if since_id and since_id < cursor:
        missed_cursor = since_id
        while missed_cursor < cursor:
            missed = await asyncio.to_thread(
                query_events,
                account_ids=account_ids,
                since_id=missed_cursor,
                event_types=event_types or None,
                symbol=symbol,
                limit=500,
                ascending=True,
            )
            if not missed:
                break
            await websocket.send_json(
                {
                    "type": "missed",
                    "events": [event_payload(row) for row in missed],
                    "cursor": int(missed[-1].id),
                    "server_time": _now(),
                }
            )
            missed_cursor = int(missed[-1].id)
            cursor = max(cursor, missed_cursor)
            if len(missed) < 500:
                break
    try:
        await _stream(
            websocket,
            account_ids=account_ids,
            cursor=cursor,
            event_types=event_types,
            symbol=symbol,
        )
    except WebSocketDisconnect:
        return
    except Exception:  # noqa: BLE001 - one socket must not take the worker down
        logger.exception("Live socket failed", extra={"event": "live_ws_failed"})
        try:
            await websocket.close(code=1011)
        except Exception:  # noqa: BLE001 - the peer may be gone
            pass
    finally:
        _ACTIVE_CONNECTIONS = max(0, _ACTIVE_CONNECTIONS - 1)

