"""HTTP reads for the Live Trading Room (first frame and polling fallback)."""

from __future__ import annotations

from app.accounts import AccountService
from app.live.events import EVENT_TYPES, publish_event


def _paper(name: str = "HTTP room paper") -> dict:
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


def test_the_room_lists_only_paper_and_demo_accounts(client):
    paper = _paper()
    live = AccountService().create_account(
        {
            "name": "HTTP live excluded",
            "broker": "mt5",
            "environment": "live",
            "execution_mode": "disabled",
            "currency": "USD",
        }
    )
    body = client.get("/api/trading-room/accounts").json()
    ids = {row["id"] for row in body["accounts"]}
    assert paper["id"] in ids
    assert live["id"] not in ids
    assert {item["id"] for item in body["filters"]} == {"all", "paper", "mt5", "ctrader"}


def test_event_types_are_published_by_the_backend(client):
    body = client.get("/api/trading-room/event-types").json()
    assert set(EVENT_TYPES) <= set(body["event_types"])
    assert body["severity"]["ORDER_REJECTED"] == "warning"


def test_a_snapshot_is_account_scoped_and_contains_the_real_book(client):
    account = _paper()
    publish_event(
        "ENGINE_STARTED",
        account_id=account["id"],
        engine_id="engine-http",
        source="ENGINE",
        message="started",
    )
    response = client.get(f"/api/trading-room/accounts/{account['id']}/snapshot")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["account"]["id"] == account["id"]
    assert body["money"]["balance"] == 5_000
    assert body["events"]
    assert body["agents"]["LOGGER"]["persisted_events"] >= 1
    assert "credentials" not in response.text.lower()


def test_the_events_route_honours_the_cursor_and_filters(client):
    account = _paper()
    first = publish_event(
        "SIGNAL_GENERATED", account_id=account["id"], symbol="EURUSD"
    )
    second = publish_event(
        "RISK_APPROVED", account_id=account["id"], symbol="GBPUSD"
    )
    body = client.get(
        f"/api/trading-room/accounts/{account['id']}/events?since_id={first}"
    ).json()
    assert [row["id"] for row in body["events"]] == [second]
    filtered = client.get(
        f"/api/trading-room/accounts/{account['id']}/events?types=SIGNAL_GENERATED"
    ).json()
    assert [row["event_type"] for row in filtered["events"]] == ["SIGNAL_GENERATED"]
    by_symbol = client.get(
        f"/api/trading-room/accounts/{account['id']}/events?symbol=GBPUSD"
    ).json()
    assert [row["id"] for row in by_symbol["events"]] == [second]


def test_a_broker_demo_without_a_session_is_unavailable_not_fabricated(clean_db, monkeypatch):
    from app.accounts.session_service import AccountSessionService, SessionUnavailable
    from app.live.service import account_snapshot

    account = AccountService().create_account(
        {
            "name": "MT5 demo unavailable",
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": "demo",
            "currency": "USD",
            "symbols": ["EURUSD"],
            "timeframes": ["H1"],
        }
    )

    def unavailable(self, account_id, **kwargs):
        raise SessionUnavailable("MT5_BRIDGE_URL is not configured")

    monkeypatch.setattr(AccountSessionService, "snapshot", unavailable)
    monkeypatch.setattr(AccountSessionService, "positions", unavailable)
    monkeypatch.setattr(AccountSessionService, "deals", unavailable)

    snapshot = account_snapshot(account["id"])
    assert snapshot["money"]["balance"] is None
    assert snapshot["money"]["equity"] is None
    assert snapshot["status"]["account_connection"]["state"] == "unavailable"
    assert snapshot["status"]["execution"]["available"] is False
    assert snapshot["status"]["execution"]["reason"]
    assert snapshot["performance"]["realised_pnl"] is None
    assert snapshot["performance"]["metric_states"]["realised_pnl"] == "not_calculated"


def test_a_missing_or_live_account_is_refused_by_the_http_route(client):
    missing = client.get("/api/trading-room/accounts/does-not-exist/snapshot")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "ACCOUNT_NOT_FOUND"

    live = AccountService().create_account(
        {
            "name": "HTTP live refused",
            "broker": "mt5",
            "environment": "live",
            "execution_mode": "disabled",
            "currency": "USD",
        }
    )
    refused = client.get(f"/api/trading-room/accounts/{live['id']}/snapshot")
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "ACCOUNT_NOT_MONITORED"
