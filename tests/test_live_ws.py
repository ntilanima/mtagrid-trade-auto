"""The Live Trading Room socket: auth, scope, persistence and recovery."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect

from app.accounts import AccountService
from app.config import settings
from app.db.database import SessionLocal
from app.db.models import BrokerConnection, TradingAccount
from app.live.events import publish_event

ROOT = Path(__file__).resolve().parent.parent


def _paper_account(name: str = "Socket paper") -> dict:
    return AccountService().create_account(
        {
            "name": name,
            "broker": "paper",
            "environment": "demo",
            "currency": "USD",
            "execution_mode": "paper",
            "strategy_key": "ema_trend_rsi_adx",
            "symbols": ["EURUSD"],
            "timeframes": ["H1"],
            "leverage": 100,
            "settings": {"paper_starting_balance": 5_000},
        }
    )


def _next(socket, wanted: str, limit: int = 30) -> dict:
    for _ in range(limit):
        message = socket.receive_json()
        if message.get("type") == wanted:
            return message
    raise AssertionError(f"no {wanted} message")


def _open(client, account_id: str | None = None, since_id: int | None = None):
    query = []
    if account_id:
        query.append(f"account_id={account_id}")
    if since_id is not None:
        query.append(f"since_id={since_id}")
    suffix = "&".join(query)
    url = "/ws/trading-room" + (f"?{suffix}" if suffix else "")
    return client.websocket_connect(url, subprotocols=["mtaagrid"])


def test_a_socket_authenticates_opens_a_snapshot_and_streams_an_event(client):
    account = _paper_account()

    with _open(client, account["id"]) as socket:
        ready = socket.receive_json()
        assert ready["type"] == "ready"
        assert ready["account_id"] == account["id"]
        assert ready["accounts"] == [account["id"]]
        snapshot = _next(socket, "snapshot")
        assert snapshot["data"]["account"]["id"] == account["id"]
        assert snapshot["data"]["account"]["account_type"] == "PAPER"

        cursor = publish_event(
            "ENGINE_STARTED",
            account_id=account["id"],
            engine_id="engine-live",
            source="ENGINE",
            message="engine started",
        )
        events = _next(socket, "events")
        assert events["cursor"] >= cursor
        assert any(
            event["id"] == cursor and event["event_type"] == "ENGINE_STARTED"
            for event in events["events"]
        )


def test_events_from_another_account_never_reach_the_socket(client):
    first = _paper_account("Isolated A")
    second = _paper_account("Isolated B")

    with _open(client, first["id"]) as socket:
        assert socket.receive_json()["type"] == "ready"
        _next(socket, "snapshot")
        publish_event(
            "SIGNAL_GENERATED", account_id=second["id"], symbol="EURUSD"
        )
        publish_event(
            "RISK_APPROVED", account_id=first["id"], symbol="EURUSD"
        )
        events = _next(socket, "events")
        assert all(event["account_id"] == first["id"] for event in events["events"])
        assert any(event["event_type"] == "RISK_APPROVED" for event in events["events"])


def test_two_browser_clients_both_receive_the_same_event(client):
    account = _paper_account("Two clients")
    with _open(client, account["id"]) as one, _open(client, account["id"]) as two:
        assert one.receive_json()["type"] == "ready"
        assert two.receive_json()["type"] == "ready"
        _next(one, "snapshot")
        _next(two, "snapshot")

        cursor = publish_event(
            "POSITION_OPENED",
            account_id=account["id"],
            symbol="EURUSD",
            position_id="p-1",
        )
        first_events = _next(one, "events")
        second_events = _next(two, "events")
        assert any(event["id"] == cursor for event in first_events["events"])
        assert any(event["id"] == cursor for event in second_events["events"])


def test_persisted_events_survive_a_fresh_connection(client):
    account = _paper_account("Persisted events")
    cursor = publish_event(
        "ORDER_FILLED",
        account_id=account["id"],
        order_id="persisted-order",
        detail={"filled_volume": 0.1},
    )

    with _open(client, account["id"]) as socket:
        assert socket.receive_json()["type"] == "ready"
        snapshot = _next(socket, "snapshot")
        assert any(event["id"] == cursor for event in snapshot["data"]["events"])
        assert snapshot["data"]["cursor"] >= cursor


def test_a_reconnect_receives_the_events_it_missed(client):
    account = _paper_account("Reconnect paper")
    first = publish_event(
        "SIGNAL_GENERATED", account_id=account["id"], symbol="EURUSD"
    )

    with _open(client, account["id"]) as socket:
        assert socket.receive_json()["type"] == "ready"
        snapshot = _next(socket, "snapshot")
        assert any(
            event["id"] == first for event in snapshot["data"]["events"]
        )
        second = publish_event(
            "RISK_APPROVED", account_id=account["id"], symbol="EURUSD"
        )
        received = _next(socket, "events")
        assert any(event["id"] == second for event in received["events"])

    # While the browser is disconnected another event happens.
    third = publish_event(
        "ORDER_SUBMITTED", account_id=account["id"], order_id="missed-order"
    )

    with _open(client, account["id"], since_id=second) as socket:
        assert socket.receive_json()["type"] == "ready"
        _next(socket, "snapshot")
        missed = _next(socket, "missed")
        ids = {event["id"] for event in missed["events"]}
        assert third in ids
        assert second not in ids  # the cursor is exclusive


def test_filters_and_ping_are_handled_without_changing_the_account_scope(client):
    account = _paper_account("Filtered paper")
    with _open(client, account["id"]) as socket:
        assert socket.receive_json()["type"] == "ready"
        _next(socket, "snapshot")
        socket.send_json({"type": "filter", "types": ["SIGNAL_GENERATED"]})
        filtered = _next(socket, "filtered")
        assert filtered["types"] == ["SIGNAL_GENERATED"]

        publish_event("RISK_APPROVED", account_id=account["id"], symbol="EURUSD")
        generated = publish_event(
            "SIGNAL_GENERATED", account_id=account["id"], symbol="EURUSD"
        )
        events = _next(socket, "events")
        assert {event["event_type"] for event in events["events"]} == {
            "SIGNAL_GENERATED"
        }
        assert events["events"][0]["id"] == generated

        socket.send_json({"type": "ping"})
        pong = _next(socket, "pong")
        assert pong["cursor"] >= generated



def test_a_missing_credential_is_refused(client, monkeypatch):
    account = _paper_account()
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr("w" * 40))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    with _open(client, account["id"]) as socket:
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4401


def test_an_invalid_token_is_refused(client, monkeypatch):
    account = _paper_account()
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr("w" * 40))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    with client.websocket_connect(
        f"/ws/trading-room?account_id={account['id']}",
        subprotocols=["mtaagrid", "bearer.not-a-real-token"],
    ) as socket:
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4401


def test_an_account_in_another_owner_scope_is_refused(client):
    connection_id = "conn-other"
    account_id = "account-other"
    with SessionLocal() as session:
        session.add(
            BrokerConnection(
                id=connection_id,
                name="other-scope-paper",
                broker="paper",
                environment="demo",
                status="configured",
            )
        )
        session.add(
            TradingAccount(
                id=account_id,
                broker_connection_id=connection_id,
                owner_scope="another-owner",
                name="Other owner paper",
                broker="paper",
                environment="demo",
                currency="USD",
                status="verified",
                execution_mode="paper",
                strategy_key="ema_trend_rsi_adx",
                symbols=["EURUSD"],
                timeframes=["H1"],
                settings={},
            )
        )
        session.commit()

    with _open(client, account_id) as socket:
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4404


def test_a_live_account_is_not_monitored(client):
    live = AccountService().create_account(
        {
            "name": "Live socket refused",
            "broker": "mt5",
            "environment": "live",
            "execution_mode": "disabled",
            "currency": "USD",
        }
    )
    with _open(client, live["id"]) as socket:
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4403


def test_a_cross_site_origin_is_refused(client):
    account = _paper_account()
    with client.websocket_connect(
        f"/ws/trading-room?account_id={account['id']}",
        subprotocols=["mtaagrid"],
        headers={"origin": "https://evil.example", "host": "testserver"},
    ) as socket:
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4403


def test_an_event_published_by_another_process_is_delivered(client):
    """Multi-process delivery: the cursor is the shared database, not memory."""

    account = _paper_account("Cross process")
    script = (
        "from app.live.events import publish_event;"
        f"print(publish_event('BROKER_RECONNECTED', account_id={account['id']!r},"
        " source='WORKER', message='from another process'))"
    )
    with _open(client, account["id"]) as socket:
        assert socket.receive_json()["type"] == "ready"
        _next(socket, "snapshot")
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env={**os.environ},
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        cursor = int(result.stdout.strip().splitlines()[-1])
        events = _next(socket, "events")
        assert any(
            event["id"] == cursor and event["event_type"] == "BROKER_RECONNECTED"
            for event in events["events"]
        )

