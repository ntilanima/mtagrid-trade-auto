"""Security tests: authentication, rate limiting, headers, configuration.

These tests assert the server-side controls, not the dashboard: a browser
control is a convenience, never an enforcement point.
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.config import Settings, settings
from app.security import constant_time_match, install_security_middleware

API_KEY = "test-api-key-0123456789abcdef"
OTHER_KEY = "previous-key-0123456789abcdef"


@pytest.fixture()
def secured_client(client, monkeypatch):
    """The application with authentication switched on for this test only."""

    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr(API_KEY))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))
    return client


def test_an_api_request_without_a_key_is_refused(secured_client):
    response = secured_client.get("/api/meta")
    assert response.status_code == 401
    assert response.json()["code"] == "AUTH_REQUIRED"
    assert response.headers["WWW-Authenticate"].startswith("X-API-Key")


def test_a_wrong_key_is_refused_without_revealing_the_expected_value(secured_client):
    response = secured_client.get("/api/meta", headers={"X-API-Key": "wrong-key"})
    assert response.status_code == 401
    assert response.json()["code"] == "AUTH_INVALID"
    assert API_KEY not in response.text


def test_the_correct_key_is_accepted_as_header_or_bearer(secured_client):
    assert (
        secured_client.get("/api/meta", headers={"X-API-Key": API_KEY}).status_code == 200
    )
    bearer = secured_client.get(
        "/api/meta", headers={"Authorization": f"Bearer {API_KEY}"}
    )
    assert bearer.status_code == 200


def test_health_and_readiness_stay_public_for_probes(secured_client):
    for path in ("/health", "/ready", "/livez", "/healthz", "/dashboard"):
        assert secured_client.get(path).status_code == 200, path
    # "/" redirects to the console when a build exists, and is public either way.
    assert secured_client.get("/", follow_redirects=False).status_code in (200, 307)


def test_control_endpoints_are_not_reachable_without_a_key(secured_client):
    for path in ("/api/autotrader/halt", "/api/autotrader/connect"):
        response = secured_client.post(path, json={})
        assert response.status_code == 401, path


def test_a_rotating_key_is_accepted_while_previous_is_configured(secured_client, monkeypatch):
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(OTHER_KEY))
    assert (
        secured_client.get("/api/meta", headers={"X-API-Key": API_KEY}).status_code == 200
    )
    assert (
        secured_client.get("/api/meta", headers={"X-API-Key": OTHER_KEY}).status_code
        == 200
    )


def test_constant_time_match_never_accepts_an_empty_key():
    assert constant_time_match("", ("abc",)) is False
    assert constant_time_match("abc", ()) is False
    assert constant_time_match("abc", ("abc",)) is True
    assert constant_time_match("abd", ("abc",)) is False


def test_security_headers_are_present_on_every_response(client):
    response = client.get("/api/meta")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert response.headers["Cache-Control"] == "no-store"


def test_hsts_is_only_added_behind_tls(client):
    assert "Strict-Transport-Security" not in client.get("/api/meta").headers
    proxied = client.get("/api/meta", headers={"X-Forwarded-Proto": "https"})
    assert "Strict-Transport-Security" in proxied.headers


def test_a_request_id_is_generated_and_echoed(client):
    first = client.get("/api/meta")
    assert first.headers["X-Request-ID"]
    supplied = client.get("/api/meta", headers={"X-Request-ID": "corr-123"})
    assert supplied.headers["X-Request-ID"] == "corr-123"


def test_an_untrusted_request_id_is_replaced(client):
    hostile = "x" * 200
    response = client.get("/api/meta", headers={"X-Request-ID": hostile})
    assert response.headers["X-Request-ID"] != hostile
    assert len(response.headers["X-Request-ID"]) <= 64


def test_rate_limit_returns_429_with_retry_after(monkeypatch):
    """A dedicated app keeps the limiter state out of the shared test client."""

    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_requests", 2)
    monkeypatch.setattr(settings, "rate_limit_window_seconds", 60)
    monkeypatch.setattr(settings, "api_auth_enabled", False)

    application = FastAPI()

    @application.get("/probe")
    def probe() -> dict:
        return {"ok": True}

    install_security_middleware(application, settings)
    with TestClient(application) as scoped:
        assert scoped.get("/probe").status_code == 200
        assert scoped.get("/probe").status_code == 200
        limited = scoped.get("/probe")
        assert limited.status_code == 429
        assert limited.headers["Retry-After"].isdigit()
        assert limited.json()["code"] == "RATE_LIMITED"


def test_an_oversized_body_is_refused_before_parsing(client, monkeypatch):
    monkeypatch.setattr(settings, "max_request_bytes", 32)
    payload = {"symbol": "EURUSD", "timeframe": "H1", "limit": 400}
    response = client.post("/api/paper/tick", json=payload)
    assert response.status_code == 413
    assert response.json()["code"] == "REQUEST_TOO_LARGE"


def test_production_refuses_an_unhardened_configuration():
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, app_env="production")
    message = str(error.value)
    for required in ("API_AUTH_ENABLED", "API_KEY", "ALLOWED_HOSTS", "PostgreSQL"):
        assert required in message


def test_production_accepts_a_hardened_configuration():
    config = Settings(
        _env_file=None,
        app_env="production",
        api_auth_enabled=True,
        api_key=API_KEY,
        allowed_hosts="mtaagrid.example.com",
        database_url="postgresql+psycopg://user:pass@localhost:5432/mtaagrid",
        rate_limit_enabled=True,
        security_headers_enabled=True,
    )
    assert config.auth_required is True
    assert config.docs_available is False  # never published in production


def test_a_short_api_key_is_refused():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, api_auth_enabled=True, api_key="too-short")


def test_a_rotating_key_must_differ(data_dir=None):
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            api_auth_enabled=True,
            api_key=API_KEY,
            api_key_previous=API_KEY,
        )


def test_a_wildcard_cors_origin_is_refused_outside_development():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="test", cors_allowed_origins="*")


def test_simulated_ctrader_execution_cannot_be_turned_off_quietly():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ctrader_execution_simulated=False)
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            ctrader_execution_enabled=True,
            ctrader_api_approved=True,
            ctrader_execution_simulated=False,
            ctrader_is_demo=False,
        )


def test_no_secret_appears_in_a_public_response(client, monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr("123:SECRET-TOKEN"))
    monkeypatch.setattr(settings, "ctrader_client_secret", SecretStr("ct-secret"))
    monkeypatch.setattr(settings, "mt5_password", SecretStr("mt5-password"))
    for path in ("/health", "/ready", "/metrics", "/api/meta", "/api/status"):
        body = json.dumps(client.get(path).json())
        assert "SECRET-TOKEN" not in body, path
        assert "ct-secret" not in body, path
        assert "mt5-password" not in body, path


def test_the_console_gets_a_stricter_script_csp_than_the_legacy_dashboard(client):
    """The bundled console needs no inline script, so it must not be allowed one."""

    console = client.get("/app")
    console_csp = console.headers["Content-Security-Policy"]
    assert "script-src 'self';" in console_csp
    assert "script-src 'self' 'unsafe-inline'" not in console_csp

    legacy_csp = client.get("/dashboard").headers["Content-Security-Policy"]
    assert "script-src 'self' 'unsafe-inline'" in legacy_csp
