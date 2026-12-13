"""Account risk API: state, exposure, halt and release."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.accounts import AccountService
from app.execution.control import DatabaseExecutionControl
from app.risk.account_state import AccountDailyStateService


def _account(name="Risk account", mode="paper") -> dict:
    return AccountService().create_account(
        {
            "name": name,
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": mode,
            "currency": "USD",
        }
    )


def test_risk_state_without_an_engine_is_explicit(client):
    account = _account()
    body = client.get(f"/api/accounts/{account['id']}/risk-state").json()

    assert body["trading_day"] is None
    assert body["policies"] == {}
    assert body["engine"] is None
    assert body["control"]["blocked"] is False
    assert body["control"]["account_scope"] == f"account:{account['id']}"


def test_risk_state_reports_the_trading_day_and_policies(client):
    account = _account()
    service = AccountDailyStateService()
    service.observe(account["id"], balance=10_000.0, equity=9_950.0)
    service.record_pnl(
        account["id"], realised_pnl=-50.0, trades_closed=2, consecutive_losses=1
    )
    service.set_policy(account["id"], "DAILY_LOSS_LIMIT", "lost 50")

    body = client.get(f"/api/accounts/{account['id']}/risk-state").json()

    assert body["trading_day"]["opening_balance"] == pytest.approx(10_000.0)
    assert body["trading_day"]["realised_pnl"] == pytest.approx(-50.0)
    assert body["trading_day"]["consecutive_losses"] == 1
    assert body["policies"] == {"DAILY_LOSS_LIMIT": "lost 50"}
    assert len(body["history"]) == 1


def test_risk_state_is_not_found_for_an_unknown_account(client):
    response = client.get("/api/accounts/does-not-exist/risk-state")
    assert response.status_code == 404


def test_exposure_reports_the_session_error_instead_of_inventing_a_book(client):
    account = _account(mode="disabled")
    response = client.get(f"/api/accounts/{account['id']}/exposure")
    # No credentials are stored, so there is no broker book to measure.
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "SESSION_UNAVAILABLE"


def test_exposure_of_a_paper_account_measures_its_own_ledger(client):
    account = _account(mode="paper")
    response = client.get(f"/api/accounts/{account['id']}/exposure")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["account_id"] == account["id"]
    assert body["exposure"]["positions"] == [] or isinstance(
        body["exposure"]["positions"], list
    )
    assert "equity" in body["exposure"]



def test_exposure_measures_positions_and_caps(client, monkeypatch):
    account = _account()
    monkeypatch.setattr(
        "app.accounts.session_service.AccountSessionService.snapshot",
        lambda self, account_id, **kwargs: {
            "account_id": account_id,
            "name": "Risk account",
            "currency": "USD",
            "balance": 10_000.0,
            "equity": 10_100.0,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "positions": [
                {
                    "symbol": "EURUSD",
                    "side": "buy",
                    "volume": 0.2,
                    "entry_price": 1.10,
                }
            ],
        },
    )

    body = client.get(f"/api/accounts/{account['id']}/exposure").json()

    assert body["exposure"]["gross_notional"] == pytest.approx(22_000.0)
    assert body["exposure"]["gross_leverage"] == pytest.approx(
        22_000.0 / 10_100.0, rel=1e-3
    )
    assert body["limits"]["gross"]["ok"] is True
    assert body["unmeasured"] == []


def test_exposure_lists_a_position_it_cannot_price(client, monkeypatch):
    account = _account()
    monkeypatch.setattr(
        "app.accounts.session_service.AccountSessionService.snapshot",
        lambda self, account_id, **kwargs: {
            "account_id": account_id,
            "currency": "USD",
            "balance": 10_000.0,
            "equity": 10_000.0,
            "positions": [
                {"symbol": "EURTRY", "side": "buy", "volume": 1.0, "entry_price": 35.0}
            ],
        },
    )

    body = client.get(f"/api/accounts/{account['id']}/exposure").json()

    assert body["exposure"]["gross_notional"] == 0.0
    assert body["unmeasured"] == ["EURTRY"]


def test_a_halt_blocks_that_account_only(client):
    first = _account(name="First")
    second = _account(name="Second")

    body = client.post(
        f"/api/accounts/{first['id']}/risk-halt", json={"reason": "loss review"}
    ).json()

    assert body["halted"] is True
    assert body["control"]["blocked"] is True
    assert body["control"]["account"]["halt_reason"] == "loss review"
    assert body["engine_paused"] is False  # nothing was running

    control = DatabaseExecutionControl()
    assert control.load(f"account:{first['id']}").halted is True
    assert control.load(f"account:{second['id']}").halted is False
    assert control.load().halted is False  # the deployment is untouched



def test_release_requires_the_account_name(client):
    account = _account(name="Confirm me")
    client.post(f"/api/accounts/{account['id']}/risk-halt", json={})

    wrong = client.post(
        f"/api/accounts/{account['id']}/risk-release", json={"confirmation": "nope"}
    )
    assert wrong.status_code == 400
    assert wrong.json()["detail"]["code"] == "CONFIRMATION_MISMATCH"
    assert DatabaseExecutionControl().load(f"account:{account['id']}").halted is True

    right = client.post(
        f"/api/accounts/{account['id']}/risk-release",
        json={"confirmation": "Confirm me"},
    )
    assert right.status_code == 200
    assert right.json()["halted"] is False
    assert DatabaseExecutionControl().load(f"account:{account['id']}").halted is False


def test_release_clears_todays_policy_flags(client):
    account = _account(name="Policies")
    service = AccountDailyStateService()
    service.observe(account["id"], balance=10_000.0, equity=10_000.0)
    service.set_policy(account["id"], "DAILY_LOSS_LIMIT", "lost 120")

    body = client.post(
        f"/api/accounts/{account['id']}/risk-release",
        json={"confirmation": "Policies"},
    ).json()

    assert body["policies"] == {}
    assert service.policies(account["id"]) == {}


def test_risk_paths_never_use_a_forbidden_segment(client):
    forbidden = ("orders", "execute", "execution", "live", "funding")
    document = client.get("/openapi.json").json()
    paths = [
        path
        for path in document["paths"]
        if path.startswith("/api/accounts") and ("risk" in path or "exposure" in path)
    ]
    assert len(paths) == 4
    for path in paths:
        assert not any(token in path.lower() for token in forbidden), path
