"""Live operations channel: agent, pipeline, health and incident updates.

One read-only socket serves the four operations read models. It cannot write,
acknowledge an incident, request a resume or change trading state; the only
mutating operations remain the HTTP endpoints.

Authentication
--------------
The browser cannot set an ``Authorization`` header on a WebSocket handshake, and
putting an API key in the query string would write it into access logs. The
credential is therefore offered as a WebSocket subprotocol alongside
``mtaagrid``::

    new WebSocket(url, ["mtaagrid", "bearer.<api-key-or-access-token>"])

The server accepts the ``mtaagrid`` subprotocol and reads the second value from
the handshake headers. A refused handshake is accepted and then closed with
``4401`` so the client can distinguish "sign in" from a transient outage. When
authentication is not configured (local development), the socket is open, just
like the HTTP API.

Updates carry a per-socket, monotonically increasing ``seq`` and the whole
snapshot for a topic. The client drops any update whose sequence is older than
the last one it applied, so a reconnect cannot roll the UI back.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.auth.service import AuthService
from app.config import settings
from app.db.database import SessionLocal
from app.operations import service
from app.security import constant_time_match

logger = logging.getLogger(__name__)

router = APIRouter(tags=["operations"])

PROTOCOL = "mtaagrid"
TOPICS = ("agents", "pipeline", "health", "incidents")

#: How often each read model is recomputed. Health probes infrastructure, so it is
#: deliberately slower than the in-memory agent view.
TOPIC_INTERVALS: dict[str, float] = {
    "agents": 3.0,
    "pipeline": 4.0,
    "health": 15.0,
    "incidents": 8.0,
}

HEARTBEAT_SECONDS = 20.0
MAX_FILTER_LENGTH = 64

#: Counted for the health page; the GIL makes this increment sufficient, and a
#: per-worker count is the honest number (the load balancer is not a broker).
_ACTIVE_CONNECTIONS = 0


def active_connections() -> int:
    return _ACTIVE_CONNECTIONS


class SocketIdentity(dict):
    """Small dict subclass so a resolved identity is easy to log."""


def _offered_protocols(websocket: WebSocket) -> list[str]:
    header = websocket.headers.get("sec-websocket-protocol", "")
    return [item.strip() for item in header.split(",") if item.strip()]


def _credential(websocket: WebSocket) -> str:
    for protocol in _offered_protocols(websocket):
        if protocol == PROTOCOL:
            continue
        if protocol.startswith("bearer."):
            return protocol[len("bearer.") :]
        # Tolerate a bare token as the second protocol for non-browser clients.
        return protocol
    return ""


def authenticate(websocket: WebSocket) -> SocketIdentity | None:
    """Resolve the handshake to an identity, or ``None`` for a refusal."""

    if not settings.auth_required:
        return SocketIdentity(id="local", role="viewer", kind="local")

    credential = _credential(websocket)
    if not credential:
        return None
    if constant_time_match(credential, settings.api_keys):
        return SocketIdentity(id="api-key", role="admin", kind="api-key")
    if settings.user_login_available:
        try:
            resolved = AuthService(settings).verify_access_token(credential)
        except Exception as exc:  # noqa: BLE001 - any failure is a refusal
            logger.warning(
                "WebSocket token refused",
                extra={
                    "event": "ws_auth_refused",
                    "code": str(getattr(exc, "code", "AUTH_INVALID")),
                },
            )
            return None
        return SocketIdentity(
            id=str(resolved.get("id") or "user"),
            role=str(resolved.get("role") or "viewer"),
            kind="user",
        )
    return None


def origin_allowed(websocket: WebSocket) -> bool:
    """Refuse a cross-site browser handshake.

    A non-browser client sends no ``Origin`` and authenticates with its own
    credential; a browser sends one, and it must be the console's own origin (or an
    explicitly configured CORS origin).
    """

    origin = websocket.headers.get("origin", "")
    if not origin:
        return True
    if origin in settings.cors_origins:
        return True
    return urlparse(origin).netloc == websocket.headers.get("host", "")


def _pipeline_filters(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    allowed = {"symbol", "status", "account_id", "broker", "environment", "cycle"}
    filters: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in allowed or value in (None, ""):
            continue
        text = str(value).strip()
        if text:
            filters[key] = text[:MAX_FILTER_LENGTH]
    limit = raw.get("limit")
    if isinstance(limit, int) and 1 <= limit <= 200:
        filters["limit"] = limit
    return filters


def collect(topic: str, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute one read model. Called off the event loop."""

    with SessionLocal() as db:
        if topic == "agents":
            return service.intelligence_snapshot(db, limit=100)
        if topic == "pipeline":
            options = dict(filters or {})
            limit = int(options.pop("limit", 50))
            return service.pipeline_snapshot(db, limit=limit, **options)
        if topic == "health":
            return service.health_snapshot(db)
        if topic == "incidents":
            return service.incidents_snapshot(db, limit=100)
    raise KeyError(topic)


async def _reader(websocket: WebSocket, messages: asyncio.Queue) -> None:
    """Own the receive side; the send side must never read concurrently."""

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


async def _stream(websocket: WebSocket) -> None:
    subscriptions: set[str] = set(TOPICS)
    filters: dict[str, Any] = {}
    last_payload: dict[str, dict[str, Any]] = {}
    next_due = {topic: 0.0 for topic in TOPICS}
    messages: asyncio.Queue = asyncio.Queue()
    reader = asyncio.create_task(_reader(websocket, messages))
    seq = 0
    last_heartbeat = time.monotonic()

    try:
        while True:
            try:
                message = await asyncio.wait_for(messages.get(), timeout=0.5)
            except asyncio.TimeoutError:
                message = "__timeout__"
            if message is None:
                return
            if message != "__timeout__":
                if not isinstance(message, dict):
                    continue
                kind = message.get("type")
                if kind == "subscribe":
                    requested = message.get("topics")
                    if isinstance(requested, list):
                        chosen = {item for item in requested if item in TOPICS}
                        #: An empty list is a valid "pause"; an unknown-only list is
                        #: reported rather than silently treated as everything.
                        subscriptions = chosen
                        if not chosen:
                            await websocket.send_json(
                                {
                                    "type": "error",
                                    "code": "NO_KNOWN_TOPICS",
                                    "message": "no known topic in the subscription",
                                }
                            )
                    filters = _pipeline_filters(
                        (message.get("filters") or {}).get("pipeline")
                        if isinstance(message.get("filters"), dict)
                        else None
                    )
                    next_due = {topic: 0.0 for topic in subscriptions}
                    await websocket.send_json(
                        {
                            "type": "subscribed",
                            "topics": sorted(subscriptions),
                            "filters": {"pipeline": filters},
                        }
                    )
                elif kind == "ping":
                    await websocket.send_json({"type": "pong", "server_time": _now()})

            now = time.monotonic()
            for topic in list(subscriptions):
                if now < next_due.get(topic, 0.0):
                    continue
                next_due[topic] = now + TOPIC_INTERVALS[topic]
                try:
                    payload = await asyncio.to_thread(collect, topic, filters)
                except Exception as exc:  # noqa: BLE001 - a failed read is a state
                    logger.warning(
                        "Operations socket read failed",
                        extra={"event": "ws_read_failed", "topic": topic},
                        exc_info=True,
                    )
                    seq += 1
                    #: Never send a synthetic snapshot in place of a real one: a page
                    #: must keep its last good data and show polling's error, not
                    #: render an invented health shape.
                    await websocket.send_json(
                        {
                            "type": "error",
                            "topic": topic,
                            "code": "TOPIC_READ_FAILED",
                            "message": type(exc).__name__,
                            "seq": seq,
                        }
                    )
                    continue
                if payload == last_payload.get(topic):
                    continue
                last_payload[topic] = payload
                seq += 1
                await websocket.send_json(
                    {
                        "type": "update",
                        "topic": topic,
                        "seq": seq,
                        "data": payload,
                    }
                )

            if now - last_heartbeat >= HEARTBEAT_SECONDS:
                last_heartbeat = now
                seq += 1
                await websocket.send_json(
                    {"type": "heartbeat", "seq": seq, "server_time": _now()}
                )
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


@router.websocket("/ws/operations")
async def operations_socket(websocket: WebSocket) -> None:
    if not origin_allowed(websocket):
        await websocket.accept(subprotocol=PROTOCOL)
        await websocket.close(code=4403, reason="ORIGIN_REFUSED")
        return
    identity = authenticate(websocket)
    if identity is None:
        await websocket.accept(subprotocol=PROTOCOL)
        await websocket.close(code=4401, reason="AUTH_REQUIRED")
        return

    global _ACTIVE_CONNECTIONS

    await websocket.accept(subprotocol=PROTOCOL)
    _ACTIVE_CONNECTIONS += 1
    await websocket.send_json(
        {
            "type": "ready",
            "schema": 1,
            "topics": list(TOPICS),
            "intervals": TOPIC_INTERVALS,
            "heartbeat_seconds": HEARTBEAT_SECONDS,
            "user": {
                "id": identity.get("id"),
                "role": identity.get("role"),
                "kind": identity.get("kind"),
            },
        }
    )
    try:
        await _stream(websocket)
    except WebSocketDisconnect:
        return
    except Exception:  # noqa: BLE001 - never let one socket take the worker down
        logger.exception("Operations socket failed", extra={"event": "ws_failed"})
        try:
            await websocket.close(code=1011)
        except Exception:  # noqa: BLE001 - the peer may already be gone
            pass
    finally:
        _ACTIVE_CONNECTIONS = max(0, _ACTIVE_CONNECTIONS - 1)
