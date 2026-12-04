"""OAuth endpoints: link, callback, manual exchange, refresh (no network)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.broker.ctrader_oauth import TokenSet


def _create_account(client, *, name="OAuth demo", environment="demo") -> dict:
    response = client.post(
        "/api/accounts",
        json={
            "name": name,
            "broker": "ctrader",
            "environment": environment,
            "execution_mode": "paper",
            "symbols": ["EURUSD"],
            "timeframes": ["H1"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


class FakeOAuth:
    client_id = "fake-client-id"
    redirect_uri = "https://console.example.com/api/ctrader/oauth/callback"
    exchanged: list[str] = []
    refreshed: list[str] = []

    def __init__(self, client_id: str, client_secret: str, redirect_uri: str = "") -> None:
        self.client_id = client_id or "fake-client-id"
        self.redirect_uri = redirect_uri or FakeOAuth.redirect_uri

    def authorisation_url(self, *, scope="trading", state=None, redirect_uri=None):
        return (
            "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
            f"?client_id={self.client_id}&scope={scope}&state={state}&product=web"
        )

    def exchange_code(self, code, *, redirect_uri=None):
        FakeOAuth.exchanged.append(code)
        return TokenSet(
            access_token="exchanged-access-token-abc",
            refresh_token="exchanged-refresh-token-abc",
            expires_in=3600,
            obtained_at=datetime.now(timezone.utc),
        )

    def refresh(self, refresh_token):
        FakeOAuth.refreshed.append(refresh_token)
        return TokenSet(
            access_token="refreshed-access-token-abc",
            refresh_token="refreshed-refresh-token-abc",
            expires_in=3600,
            obtained_at=datetime.now(timezone.utc),
        )

    def application_credentials(self):
        return {"client_id": self.client_id, "client_secret": "fake-app-secret-value"}


@pytest.fixture()
def configured(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ctrader_client_id", "fake-client-id")
    monkeypatch.setattr(
        settings,
        "ctrader_client_secret",
        type(settings.ctrader_client_secret)("fake-client-secret"),
    )
    monkeypatch.setattr(
        settings,
        "ctrader_oauth_redirect_uri",
        "https://console.example.com/api/ctrader/oauth/callback",
    )
    from app.api import routes_ctrader_oauth

    routes_ctrader_oauth.reset_pending()
    yield settings
    routes_ctrader_oauth.reset_pending()


def test_status_reports_configuration_without_secrets(client, configured):
    body = client.get("/api/ctrader/oauth/status").json()

    assert body["client_id_configured"] is True
    assert body["client_secret_configured"] is True
    assert body["redirect_uri_configured"] is True
    assert "openapi.ctrader.com/apps/token" in body["token_url"]
    assert "fake-client-secret" not in str(body)


def test_authorisation_requires_a_configured_application(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ctrader_client_id", "")
    monkeypatch.setattr(
        settings, "ctrader_client_secret", type(settings.ctrader_client_secret)("")
    )
    created = _create_account(client, name="No app")

    response = client.get(f"/api/ctrader/oauth/authorisation?account_id={created['id']}")
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "OAUTH_CLIENT_NOT_CONFIGURED"


def test_authorisation_returns_the_documented_url_and_a_state(client, configured, monkeypatch):
    from app.api import routes_ctrader_oauth

    monkeypatch.setattr(routes_ctrader_oauth, "CTraderOAuth", FakeOAuth)
    created = _create_account(client, name="Link me")

    response = client.get(f"/api/ctrader/oauth/authorisation?account_id={created['id']}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "grantingaccess" in body["url"]
    assert "client_id=fake-client-id" in body["url"]
    assert "product=web" in body["url"]
    assert body["state"]
    assert body["environment"] == "demo"

    second = client.get(
        f"/api/ctrader/oauth/authorisation?account_id={created['id']}"
    ).json()
    assert second["state"] != body["state"]
    assert client.get("/api/ctrader/oauth/status").json()["pending_flows"] == 2


def test_callback_rejects_an_unknown_state_and_a_missing_code(client, configured):
    unknown = client.get("/api/ctrader/oauth/callback?code=abc&state=unknown")
    assert unknown.status_code == 400
    assert unknown.json()["detail"]["code"] == "AUTHORISATION_STATE_UNKNOWN"

    missing = client.get("/api/ctrader/oauth/callback?state=whatever")
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "AUTHORISATION_CODE_MISSING"


def test_manual_exchange_stores_tokens_without_returning_them(client, configured, monkeypatch):
    from app.api import routes_ctrader_oauth
    from app.accounts import AccountService

    monkeypatch.setattr(routes_ctrader_oauth, "CTraderOAuth", FakeOAuth)
    created = _create_account(client, name="Manual exchange")
    service = AccountService()
    service.set_credentials(
        created["id"],
        {
            "client_id": "existing-client-id",
            "client_secret": "existing-client-secret-value",
            "access_token": "old-access-token",
            "account_id": "998877",
        },
    )

    response = client.post(
        "/api/ctrader/oauth/token",
        json={"account_id": created["id"], "code": "auth-code-1", "verify": False},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "exchanged-access-token-abc" not in response.text
    assert "exchanged-refresh-token-abc" not in response.text
    assert body["token"]["present"] is True
    assert body["stored"] is True

    stored = service.get_credentials(created["id"])
    assert stored["access_token"] == "exchanged-access-token-abc"
    assert stored["refresh_token"] == "exchanged-refresh-token-abc"
    assert stored["client_secret"] == "existing-client-secret-value"
    assert stored["account_id"] == "998877"

    public = client.get(f"/api/accounts/{created['id']}").text
    assert "exchanged-access-token-abc" not in public
    assert "existing-client-secret-value" not in public


def test_exchange_into_a_fresh_account_stores_the_application_identity(client, configured, monkeypatch):
    from app.api import routes_ctrader_oauth
    from app.accounts import AccountService

    monkeypatch.setattr(routes_ctrader_oauth, "CTraderOAuth", FakeOAuth)
    created = _create_account(client, name="Fresh exchange")

    response = client.post(
        "/api/ctrader/oauth/token",
        json={"account_id": created["id"], "code": "auth-code-2", "verify": False},
    )
    assert response.status_code == 200, response.text

    stored = AccountService().get_credentials(created["id"])
    assert stored["client_id"] == "fake-client-id"
    assert stored["client_secret"] == "fake-app-secret-value"
    assert stored["access_token"].startswith("exchanged-")


def test_exchange_into_a_live_account_requires_the_risk_acknowledgement(client, configured, monkeypatch):
    from app.api import routes_ctrader_oauth

    monkeypatch.setattr(routes_ctrader_oauth, "CTraderOAuth", FakeOAuth)
    created = _create_account(client, name="Live exchange", environment="live")

    response = client.post(
        "/api/ctrader/oauth/token",
        json={"account_id": created["id"], "code": "auth-code-3", "verify": False},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "LIVE_ACKNOWLEDGEMENT_REQUIRED"

    allowed = client.post(
        "/api/ctrader/oauth/token",
        json={
            "account_id": created["id"],
            "code": "auth-code-3",
            "verify": False,
            "acknowledge_live": True,
        },
    )
    assert allowed.status_code == 200, allowed.text


def test_refresh_replaces_the_pair_and_keeps_the_secret(client, configured, monkeypatch):
    from app.accounts import AccountService
    from app.broker import ctrader_oauth

    monkeypatch.setattr(ctrader_oauth, "CTraderOAuth", FakeOAuth)
    created = _create_account(client, name="Refresh me")
    service = AccountService()
    service.set_credentials(
        created["id"],
        {
            "client_id": "client-id-value",
            "client_secret": "client-secret-value-xyz",
            "access_token": "old-access-token",
            "refresh_token": "old-refresh-token",
            "account_id": "998877",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        },
    )

    response = client.post(
        "/api/ctrader/oauth/refresh", json={"account_id": created["id"]}
    )
    assert response.status_code == 200, response.text
    assert "refreshed-access-token-abc" not in response.text
    assert response.json()["token"]["present"] is True

    stored = service.get_credentials(created["id"])
    assert stored["access_token"] == "refreshed-access-token-abc"
    assert stored["refresh_token"] == "refreshed-refresh-token-abc"
    assert stored["client_secret"] == "client-secret-value-xyz"
    assert stored["expires_at"]
    assert FakeOAuth.refreshed[-1] == "old-refresh-token"


def test_refresh_without_a_refresh_token_is_refused(client, configured):
    from app.accounts import AccountService

    created = _create_account(client, name="No refresh token")
    AccountService().set_credentials(
        created["id"],
        {"client_id": "cid", "client_secret": "sec", "access_token": "tok"},
    )

    response = client.post(
        "/api/ctrader/oauth/refresh", json={"account_id": created["id"]}
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "REFRESH_TOKEN_MISSING"
