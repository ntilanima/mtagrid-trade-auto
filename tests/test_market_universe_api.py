"""The market-universe observability endpoint."""

from __future__ import annotations


def test_universe_for_an_unknown_engine_is_404(client):
    response = client.get("/api/engines/does-not-exist/universe")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "ENGINE_NOT_FOUND"


def test_universe_without_a_running_engine_is_an_honest_empty(client):
    from app.accounts import AccountService

    accounts = AccountService()
    account = accounts.create_account(
        {
            "name": "Universe API account",
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "demo",
        }
    )
    engine = accounts.register_engine(account["id"])

    body = client.get(f"/api/engines/{engine['engine_id']}/universe").json()

    assert body["available"] is False
    assert body["universe"] is None
    assert "No automatic universe" in body["note"]
