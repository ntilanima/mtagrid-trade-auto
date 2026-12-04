"""Command centre: one durable snapshot, activity, performance, notifications."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.accounts import AccountService
from app.command_centre.service import snapshot
from app.db.models import ExecutionEvent, ExecutionRecord
from app.execution.control import DatabaseExecutionControl
from app.risk.account_state import AccountDailyStateService


def _account(name="Centre account", mode="paper") -> dict:
    return AccountService().create_account(
        {
            "name": name,
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": mode,
            "currency": "USD",
        }
    )


def _order(
    session,
    *,
    account_id: str | None = None,
    status: str = "submitted",
    profit: float | None = None,
    symbol: str = "EURUSD",
    client_order_id: str | None = None,
) -> ExecutionRecord:
    row = ExecutionRecord(
        account_id=account_id,
        client_order_id=client_order_id or f"ord-{datetime.now(timezone.utc).timestamp()}",
        broker="ctrader",
        symbol=symbol,
        side="buy",
        order_type="market",
        volume=0.1,
        stop_price=1.095,
        status=status,
        profit=profit,
        mode="demo",
    )
    session.add(row)
    session.commit()
    return row


def _event(session, *, account_id: str | None = None, stage="submit") -> ExecutionEvent:
    row = ExecutionEvent(
        account_id=account_id,
        client_order_id="ord-1",
        broker="ctrader",
        stage=stage,
        outcome="info",
        symbol="EURUSD",
        side="buy",
        code="",
        message="test event",
        detail={},
    )
    session.add(row)
    session.commit()
    return row


def test_the_snapshot_is_durable_only(clean_db):
    data = snapshot()

    assert data["source"]["kind"] == "durable"
    assert data["source"]["broker_io"] is False
    assert "never by the dashboard poll" in data["source"]["note"]
    assert data["generated_at"]


def test_engines_and_accounts_are_joined(clean_db):
    account = _account()
    AccountService().register_engine(account["id"])

    data = snapshot()

    assert data["accounts"]["total"] == 1
    assert data["engines"]["registered"] == 1
    row = data["accounts"]["items"][0]
    assert row["engine"]["state"] == "STOPPED"
    assert row["engine"]["thread_alive"] is False
    assert row["halted"]["halted"] is False



def test_a_halted_account_is_counted_as_blocked(clean_db):
    account = _account()
    DatabaseExecutionControl().halt(f"account:{account['id']}", "loss review")
    state = AccountDailyStateService()
    state.observe(account["id"], balance=10_000.0, equity=10_000.0)
    state.set_policy(account["id"], "DAILY_LOSS_LIMIT", "lost 120")

    data = snapshot()

    assert data["accounts"]["blocked"] == 1
    row = data["accounts"]["items"][0]
    assert row["halted"]["reason"] == "loss review"
    assert row["policies"] == {"DAILY_LOSS_LIMIT": "lost 120"}
    risk = data["risk"]["accounts"][0]
    assert risk["opening_balance"] == pytest.approx(10_000.0)
    assert risk["policies"]


def test_orders_today_are_counted_by_status_and_account(clean_db, session):
    account = _account()
    _order(session, account_id=account["id"], status="submitted")
    _order(session, account_id=account["id"], status="rejected", client_order_id="ord-rej")
    _order(session, account_id=None, status="closed", profit=12.5, client_order_id="ord-cl")

    data = snapshot()

    today = data["orders"]["today"]
    assert today["total"] == 3
    assert today["rejected"] == 1
    assert today["open"] == 1
    assert today["closed"] == 1
    assert today["by_account"][account["id"]] == 2
    assert today["by_account"]["unassigned"] == 1
    assert len(data["orders"]["open"]) == 1
    assert data["orders"]["open"][0]["account_name"] == "Centre account"


def test_activity_honours_the_limit_and_the_account_filter(clean_db, session):
    account = _account()
    _event(session, account_id=account["id"], stage="submit")
    _event(session, account_id=None, stage="gate")

    everything = snapshot(activity_limit=10)
    assert len(everything["activity"]) == 2

    one = snapshot(activity_limit=1)
    assert len(one["activity"]) == 1
    assert one["activity"][0]["stage"] == "gate"  # newest first


def test_the_snapshot_never_opens_a_broker_session(clean_db, monkeypatch):
    from app.accounts.session_service import AccountSessionService

    _account()

    def explode(*args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("the command centre opened a broker session")

    monkeypatch.setattr(AccountSessionService, "snapshot", explode)
    monkeypatch.setattr(AccountSessionService, "positions", explode, raising=False)
    monkeypatch.setattr(AccountSessionService, "candles", explode, raising=False)

    data = snapshot()

    assert data["accounts"]["total"] == 1
    assert data["source"]["broker_io"] is False


def test_performance_is_summarised_from_the_ledger(clean_db, session):
    account = _account()
    _order(session, account_id=account["id"], status="closed", profit=100.0, client_order_id="p1")
    _order(session, account_id=account["id"], status="closed", profit=-40.0, client_order_id="p2")
    _order(session, account_id=account["id"], status="closed", profit=None, client_order_id="p3")

    data = snapshot()

    performance = data["performance"]
    assert performance["trades"] == 2
    assert performance["wins"] == 1
    assert performance["losses"] == 1
    assert performance["incomplete"] == 1
    assert performance["net"] == pytest.approx(60.0)
    assert performance["win_rate"] == pytest.approx(50.0)
    assert performance["profit_factor"] == pytest.approx(2.5)
    assert performance["series"]


def test_notifications_are_reported_as_monitoring_only(clean_db):
    data = snapshot()

    assert data["notifications"]["monitoring_only"] is True
    assert "events" in data["notifications"]



# --- API -----------------------------------------------------------------


def test_the_api_returns_the_snapshot(client):
    body = client.get("/api/command-centre?activity_limit=5").json()

    assert body["source"]["broker_io"] is False
    assert "engines" in body and "accounts" in body and "orders" in body
    assert body["deployment"]["live_trading_enabled"] is False


def test_the_activity_endpoint_filters_by_account(client, session):
    account = _account()
    _event(session, account_id=account["id"], stage="submit")
    _event(session, account_id=None, stage="gate")

    body = client.get(
        "/api/command-centre/activity", params={"account_id": account["id"]}
    ).json()

    assert body["count"] == 1
    assert body["events"][0]["account_id"] == account["id"]
    assert "exact" in body["note"]


def test_the_performance_endpoint_accepts_a_window(client):
    body = client.get("/api/analytics/performance?days=7").json()

    assert body["days"] == 7
    assert body["trades"] == 0
    assert "incomplete" in body["note"].lower()


def test_the_preview_renders_without_sending(client):
    body = client.post(
        "/api/notifications/preview",
        json={"event": "order_rejected", "message": "refused", "fields": {"symbol": "EURUSD"}},
    ).json()

    assert body["delivered"] is False
    assert "[MtaaGrid Auto] order_rejected" in body["text"]
    assert "symbol=EURUSD" in body["text"]
    assert "nothing was sent" in body["note"].lower()


def test_the_preview_refuses_an_unknown_event(client):
    response = client.post(
        "/api/notifications/preview", json={"event": "not_real", "message": "x"}
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "UNKNOWN_NOTIFICATION_EVENT"


def test_command_centre_paths_avoid_forbidden_segments(client):
    forbidden = ("orders", "execute", "execution", "live", "funding")
    document = client.get("/openapi.json").json()
    paths = [
        path
        for path in document["paths"]
        if path.startswith("/api/command-centre") or path.startswith("/api/analytics")
    ]
    assert len(paths) == 3
    for path in paths:
        assert not any(token in path.lower() for token in forbidden), path


def test_the_notification_status_lists_the_engine_events(client):
    body = client.get("/api/notifications/status").json()

    assert body["monitoring_only"] is True
    assert "engine_policy_pause" in body["event_catalogue"]
    assert "order_rejected" in body["event_catalogue"]
