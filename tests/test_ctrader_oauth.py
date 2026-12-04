"""OAuth 2.0 against the documented cTrader endpoints (no network)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.broker.ctrader_oauth import (
    ACCESS_TOKEN_LIFETIME_SECONDS,
    AUTHORISATION_URL,
    DEMO_HOST,
    LIVE_HOST,
    TOKEN_URL,
    CTraderOAuth,
    OAuthError,
    TokenSet,
    environment_for_host,
    host_for_environment,
)
from app.config import Settings

CLIENT_ID = "app-123"
CLIENT_SECRET = "super-secret-app-secret"
REDIRECT = "https://console.example.com/api/ctrader/oauth/callback"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _token_response(**overrides) -> dict:
    body = {
        "accessToken": "access-token-value",
        "refreshToken": "refresh-token-value",
        "expiresIn": 2_628_000,
        "tokenType": "bearer",
    }
    body.update(overrides)
    return body


def test_authorisation_url_carries_the_documented_parameters():
    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT)
    url = oauth.authorisation_url(scope="accounts", state="state-123")

    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == AUTHORISATION_URL
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [REDIRECT]
    assert query["scope"] == ["accounts"]
    assert query["product"] == ["web"]
    assert query["state"] == ["state-123"]
    # The secret never appears in a URL an operator can copy.
    assert CLIENT_SECRET not in url


def test_authorisation_url_refuses_an_unknown_scope_or_missing_redirect():
    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT)
    with pytest.raises(OAuthError) as excinfo:
        oauth.authorisation_url(scope="funding")
    assert excinfo.value.code == "OAUTH_SCOPE_INVALID"

    without = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, "")
    with pytest.raises(OAuthError) as excinfo:
        without.authorisation_url()
    assert excinfo.value.code == "OAUTH_REDIRECT_URI_MISSING"


def test_exchange_code_uses_the_documented_grant_and_parses_tokens():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url).split("?")[0]
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json=_token_response())

    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT, client=_client(handler))
    token = oauth.exchange_code("authorisation-code")

    assert seen["url"] == TOKEN_URL
    assert seen["params"]["grant_type"] == "authorization_code"
    assert seen["params"]["code"] == "authorisation-code"
    assert seen["params"]["redirect_uri"] == REDIRECT
    assert seen["params"]["client_id"] == CLIENT_ID
    assert seen["params"]["client_secret"] == CLIENT_SECRET
    assert token.access_token == "access-token-value"
    assert token.refresh_token == "refresh-token-value"
    assert token.token_type == "bearer"


def test_refresh_uses_the_refresh_token_grant():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json=_token_response(accessToken="new-access"))

    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT, client=_client(handler))
    token = oauth.refresh("old-refresh-token")

    assert seen["params"]["grant_type"] == "refresh_token"
    assert seen["params"]["refresh_token"] == "old-refresh-token"
    assert token.access_token == "new-access"


def test_token_set_reports_expiry_and_masks_values():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    token = TokenSet(
        access_token="a" * 32,
        refresh_token="r" * 32,
        expires_in=3600,
        obtained_at=now,
    )

    assert token.expires_at == now + timedelta(seconds=3600)
    assert token.is_expired(now=now) is False
    assert token.is_expired(now=now + timedelta(seconds=3500)) is True  # 300s leeway
    masked = token.masked()
    assert masked["expires_in_seconds"] == 3600
    assert "a" * 32 not in str(masked)
    assert "r" * 32 not in str(masked)
    assert "a" * 32 not in repr(token)
    assert token.to_credentials()["access_token"] == "a" * 32


def test_default_expiry_matches_the_documented_lifetime():
    token = TokenSet(access_token="a", refresh_token="b")
    assert token.expires_in == ACCESS_TOKEN_LIFETIME_SECONDS


def test_provider_error_code_is_surfaced_without_secrets():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"errorCode": "INVALID_REQUEST", "description": "bad code"}
        )

    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT, client=_client(handler))
    with pytest.raises(OAuthError) as excinfo:
        oauth.exchange_code("code")
    assert excinfo.value.code == "INVALID_REQUEST"
    assert "bad code" in str(excinfo.value)
    assert CLIENT_SECRET not in str(excinfo.value)


def test_http_failure_is_wrapped_and_malformed_body_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT, client=_client(handler))
    with pytest.raises(OAuthError) as excinfo:
        oauth.exchange_code("code")
    assert excinfo.value.code == "OAUTH_MALFORMED_RESPONSE"

    def html(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>nope</html>")

    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT, client=_client(html))
    with pytest.raises(OAuthError) as excinfo:
        oauth.refresh("refresh")
    assert excinfo.value.code == "OAUTH_MALFORMED_RESPONSE"


def test_transport_failure_does_not_leak_the_secret_or_code():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failure")

    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT, client=_client(handler))
    with pytest.raises(OAuthError) as excinfo:
        oauth.exchange_code("a-very-secret-code")
    assert excinfo.value.code == "OAUTH_TRANSPORT_ERROR"
    assert CLIENT_SECRET not in str(excinfo.value)
    assert "a-very-secret-code" not in str(excinfo.value)


def test_code_and_refresh_tokens_are_validated():
    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT, client=_client(lambda r: httpx.Response(200)))
    for value in ("", "   ", "has space"):
        with pytest.raises(OAuthError):
            oauth.exchange_code(value)


def test_client_credentials_come_from_settings_and_are_required():
    configured = Settings(
        _env_file=None,
        ctrader_client_id="from-env",
        ctrader_client_secret="env-secret",
        ctrader_oauth_redirect_uri=REDIRECT,
    )
    oauth = CTraderOAuth.from_settings(configured)
    assert oauth.client_id == "from-env"
    assert oauth.redirect_uri == REDIRECT

    empty = Settings(_env_file=None, ctrader_client_id="", ctrader_client_secret="")
    with pytest.raises(OAuthError) as excinfo:
        CTraderOAuth.from_settings(empty)
    assert excinfo.value.code == "OAUTH_CLIENT_NOT_CONFIGURED"


def test_environment_hosts_are_explicit():
    assert host_for_environment("demo") == DEMO_HOST
    assert host_for_environment("live") == LIVE_HOST
    assert environment_for_host(DEMO_HOST) == "demo"
    assert environment_for_host(LIVE_HOST) == "live"
    with pytest.raises(ValueError):
        host_for_environment("staging")


def test_repr_hides_the_client_secret():
    oauth = CTraderOAuth(CLIENT_ID, CLIENT_SECRET, REDIRECT)
    assert CLIENT_SECRET not in repr(oauth)
    assert CLIENT_ID in repr(oauth)
    assert "client_secret" not in repr(oauth)
