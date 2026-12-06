"""MT5 connector API: posture, refusals and read routes.

The suite runs with ``MT5_ENABLED`` unset, which must mean *off*: several tests
below exist purely to prove that an unconfigured deployment refuses rather than
assumes.
"""

from __future__ import annotations

import pytest

from app.accounts import AccountService
from app.broker.mt5_connection import (
    MT5ConnectionManager,
    MT5ConnectionState,
    manager as global_manager,
)


def _mt5_account(service: AccountService, *, environment: str = "demo", name: str = "EGM demo") -> dict:
    return service.create_account(
        {"name": name, "broker": "mt5", "environment": environment}
    )


# --- posture ----------------------------------------------------------------
def test_status_reports_the_connector_as_off_by_default(client):
    response = client.get("/api/mt5/status")

    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is False
    assert body["permitted"] is False
    assert "MT5_ENABLED" in body["refusal"]
    assert body["live_trading_enabled"] is False
    assert body["states"] == list(MT5ConnectionState.ALL)


def test_status_names_what_blocks_every_mt5_session(client, monkeypatch):
    """An unconfigured gateway is a named gap, not an empty-looking posture."""

    from pydantic import SecretStr

    from app.config import settings

    monkeypatch.setattr(settings, "mt5_bridge_url", "")
    monkeypatch.setattr(settings, "mt5_bridge_token", SecretStr(""))

    body = client.get("/api/mt5/status").json()

    assert body["gateway_configured"] is False
    blocking = " ".join(body["blocking"])
    assert "MT5_BRIDGE_URL" in blocking
    assert "MT5_BRIDGE_TOKEN" in blocking
    # The Windows half of a live decision is named as belonging to that host, so
    # an operator does not look for it in this deployment's .env.
    assert any(
        "MT5_BRIDGE_ALLOW_LIVE" in row and "Windows" in row
        for row in body["live_windows_requirements"]
    )


def test_status_lists_registered_mt5_accounts_without_secrets(client, clean_db):
    service = AccountService()
    _mt5_account(service, name="EGM demo one")

    body = client.get("/api/mt5/status").json()

    assert body["accounts"]
    account = body["accounts"][0]
    assert account["name"] == "EGM demo one"
    assert account["environment"] == "demo"
    assert account["credentials_present"] is False
    # No password, token or secret field may ever appear here.
    assert not any("password" in key or "token" in key for key in account)


def test_accounts_endpoint_starts_with_no_links(client, clean_db):
    service = AccountService()
    _mt5_account(service)

    body = client.get("/api/mt5/accounts").json()

    assert body["count"] == 1
    assert body["accounts"][0]["link"] is None


def test_a_ctrader_account_is_not_served_by_the_mt5_connector(client, clean_db):
    service = AccountService()
    account = service.create_account(
        {"name": "cTrader demo", "broker": "ctrader", "environment": "demo"}
    )

    response = client.get(f"/api/mt5/accounts/{account['id']}/account")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "NOT_AN_MT5_ACCOUNT"


def test_an_unknown_account_is_a_404(client, clean_db):
    response = client.get("/api/mt5/accounts/does-not-exist/account")

    assert response.status_code == 404


def test_a_live_account_is_refused_by_the_route(client, clean_db):
    service = AccountService()
    account = _mt5_account(service, environment="live", name="EGM live")

    response = client.get(f"/api/mt5/accounts/{account['id']}/account")

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "LIVE_ACCOUNT_LOCKED"


# --- session control --------------------------------------------------------
def test_opening_a_session_is_refused_while_the_connector_is_off(client, clean_db):
    service = AccountService()
    account = _mt5_account(service)

    response = client.post("/api/mt5/sessions", json={"account_id": account["id"]})

    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["code"] == "MT5_ENVIRONMENT_REFUSED"
    assert "MT5_ENABLED" in detail["message"]


def test_opening_a_session_for_a_ctrader_account_is_refused(client, clean_db):
    service = AccountService()
    account = service.create_account(
        {"name": "cTrader demo 2", "broker": "ctrader", "environment": "demo"}
    )

    response = client.post("/api/mt5/sessions", json={"account_id": account["id"]})

    assert response.status_code == 409


def test_closing_a_session_for_an_unknown_account_is_a_404(client, clean_db):
    assert client.delete("/api/mt5/sessions/nope").status_code == 404


# --- no execution surface ---------------------------------------------------
@pytest.mark.parametrize(
    "path",
    [
        "/api/mt5/orders",
        "/api/mt5/demo/orders",
        "/api/mt5/accounts/x/orders",
        "/api/mt5/execute",
        "/api/mt5/live",
    ],
)
def test_the_connector_exposes_no_order_or_execution_path(client, path):
    """The safety middleware refuses these before any router sees them."""

    response = client.post(path, json={})

    assert response.status_code == 403
    assert response.json()["code"] == "EXECUTION_UNAVAILABLE"


def test_the_mt5_routes_contain_no_forbidden_segment():
    from app.api import routes_mt5
    from app.safety import FORBIDDEN_REQUEST_PATTERN

    for route in routes_mt5.router.routes:
        assert not FORBIDDEN_REQUEST_PATTERN.search(route.path), route.path
