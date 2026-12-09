"""The live operations socket is authenticated, read-only and sequence ordered."""

from __future__ import annotations

import pytest
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect

from app.api import routes_operations_ws
from app.config import settings


def _next_type(socket, wanted: str, limit: int = 12) -> dict:
    for _ in range(limit):
        message = socket.receive_json()
        if message.get("type") == wanted:
            return message
    raise AssertionError(f"no {wanted} message")


def test_socket_is_open_without_auth_and_streams_all_topics(client):
    with client.websocket_connect("/ws/operations", subprotocols=["mtaagrid"]) as socket:
        ready = socket.receive_json()
        assert ready["type"] == "ready"
        assert set(ready["topics"]) == set(routes_operations_ws.TOPICS)
        assert ready["user"]["id"] == "local"

        seen: set[str] = set()
        for _ in range(10):
            message = socket.receive_json()
            if message.get("type") != "update":
                continue
            assert message["seq"] > 0
            seen.add(message["topic"])
            if seen == set(routes_operations_ws.TOPICS):
                break
        assert seen == set(routes_operations_ws.TOPICS)


def test_socket_refuses_a_missing_credential_when_auth_is_required(client, monkeypatch):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr("w" * 40))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    with client.websocket_connect("/ws/operations", subprotocols=["mtaagrid"]) as socket:
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4401


def test_socket_refuses_an_invalid_token(client, monkeypatch):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr("w" * 40))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    with client.websocket_connect(
        "/ws/operations", subprotocols=["mtaagrid", "bearer.not-a-real-token"]
    ) as socket:
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4401


def test_socket_accepts_the_api_key_in_the_subprotocol(client, monkeypatch):
    key = "w" * 40
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr(key))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    with client.websocket_connect(
        "/ws/operations", subprotocols=["mtaagrid", f"bearer.{key}"]
    ) as socket:
        ready = socket.receive_json()
        assert ready["type"] == "ready"
        assert ready["user"]["kind"] == "api-key"
        assert ready["user"]["role"] == "admin"


def test_socket_refuses_a_cross_site_origin(client):
    with client.websocket_connect(
        "/ws/operations",
        subprotocols=["mtaagrid"],
        headers={"origin": "https://evil.example", "host": "testserver"},
    ) as socket:
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4403


def test_subscription_accepts_pipeline_filters_and_answers_ping(client):
    with client.websocket_connect("/ws/operations", subprotocols=["mtaagrid"]) as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json(
            {
                "type": "subscribe",
                "topics": ["pipeline"],
                "filters": {"pipeline": {"symbol": "eurusd", "limit": 10}},
            }
        )
        subscribed = _next_type(socket, "subscribed")
        assert subscribed["topics"] == ["pipeline"]
        assert subscribed["filters"]["pipeline"]["symbol"] == "eurusd"

        update = _next_type(socket, "update")
        assert update["topic"] == "pipeline"
        assert isinstance(update["data"]["trades"], list)

        socket.send_json({"type": "ping"})
        pong = _next_type(socket, "pong")
        assert pong["server_time"]


def test_unknown_subscription_is_reported_not_fatal(client):
    with client.websocket_connect("/ws/operations", subprotocols=["mtaagrid"]) as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json({"type": "subscribe", "topics": ["not-a-topic"]})
        message = socket.receive_json()
        while message.get("type") == "update":
            message = socket.receive_json()
        assert message["type"] == "error"
        assert message["code"] == "NO_KNOWN_TOPICS"


def test_socket_has_no_write_route():
    """There is no HTTP method on the live channel; writes stay on the audited API."""

    from app.main import app

    assert "/ws/operations" not in app.openapi()["paths"]
