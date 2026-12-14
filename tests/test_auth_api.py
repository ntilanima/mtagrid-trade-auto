"""Auth over HTTP: login, tokens on real endpoints, and role enforcement."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from app.auth.service import AuthService
from app.config import settings

PASSWORD = "a-long-enough-password"
API_KEY = "k" * 32


@pytest.fixture()
def auth_enabled(monkeypatch):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr(API_KEY))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))
    monkeypatch.setattr(settings, "auth_users_enabled", True)
    monkeypatch.setattr(settings, "auth_jwt_secret", SecretStr("s" * 48))
    monkeypatch.setattr(settings, "auth_access_token_seconds", 900)
    monkeypatch.setattr(settings, "auth_max_failed_logins", 100)
    return settings


def _make_user(role: str = "operator", email: str = "ops@example.com") -> dict:
    return AuthService(settings).create_user(email, PASSWORD, role=role)


def _login(client, email: str = "ops@example.com", **extra) -> dict:
    response = client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD, **extra}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# --- the public half --------------------------------------------------------
def test_login_is_reachable_without_credentials(client, auth_enabled, clean_db):
    _make_user()

    body = _login(client, device_fingerprint="pixel-1", device_platform="android")

    assert body["token_type"] == "bearer"
    assert body["user"]["email"] == "ops@example.com"
    assert body["access_token"]
    assert body["refresh_token"]


def test_a_bad_password_is_401_with_a_stable_code(client, auth_enabled, clean_db):
    _make_user()

    response = client.post(
        "/api/auth/login", json={"email": "ops@example.com", "password": "nope-nope-nope"}
    )

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "CREDENTIALS_INVALID"


def test_login_is_503_when_users_are_switched_off(client, clean_db):
    response = client.post(
        "/api/auth/login", json={"email": "ops@example.com", "password": PASSWORD}
    )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "AUTH_DISABLED"


# --- the token is a real credential ----------------------------------------
def test_a_user_token_reaches_a_protected_endpoint(client, auth_enabled, clean_db):
    _make_user()
    tokens = _login(client)

    response = client.get("/api/status", headers=_bearer(tokens["access_token"]))

    assert response.status_code == 200
    assert response.json()["safety"]["live_trading_enabled"] is False


def test_no_credential_is_still_refused(client, auth_enabled, clean_db):
    response = client.get("/api/status")

    assert response.status_code == 401
    assert response.json()["code"] == "AUTH_REQUIRED"


def test_the_api_key_still_has_machine_authority(client, auth_enabled, clean_db):
    response = client.get("/api/status", headers={"X-API-Key": API_KEY})

    assert response.status_code == 200


def test_a_garbage_token_is_refused(client, auth_enabled, clean_db):
    response = client.get("/api/status", headers=_bearer("not-a-jwt"))

    assert response.status_code == 401



# --- roles ------------------------------------------------------------------
def test_a_viewer_may_read_but_not_write(client, auth_enabled, clean_db):
    _make_user(role="viewer", email="viewer@example.com")
    tokens = _login(client, email="viewer@example.com")

    read = client.get("/api/status", headers=_bearer(tokens["access_token"]))
    write = client.post(
        "/api/paper/tick",
        headers=_bearer(tokens["access_token"]),
        json={"symbol": "EURUSD", "timeframe": "H1"},
    )

    assert read.status_code == 200
    assert write.status_code == 403
    assert write.json()["code"] == "ROLE_REQUIRED"


def test_an_operator_may_write(client, auth_enabled, clean_db):
    _make_user(role="operator")
    tokens = _login(client)

    response = client.post(
        "/api/paper/tick",
        headers=_bearer(tokens["access_token"]),
        json={"symbol": "EURUSD", "timeframe": "H1"},
    )

    # The call reaches the handler: any status except the role refusal is fine.
    assert response.status_code != 403


def test_an_operator_cannot_manage_users(client, auth_enabled, clean_db):
    _make_user(role="operator")
    tokens = _login(client)

    response = client.get("/api/auth/users", headers=_bearer(tokens["access_token"]))

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ROLE_REQUIRED"


def test_an_admin_can_list_users(client, auth_enabled, clean_db):
    _make_user(role="admin", email="admin@example.com")
    tokens = _login(client, email="admin@example.com")

    response = client.get("/api/auth/users", headers=_bearer(tokens["access_token"]))

    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert "password" not in response.text.lower()


# --- identity, refresh, devices over HTTP -----------------------------------
def test_me_returns_the_caller(client, auth_enabled, clean_db):
    _make_user()
    tokens = _login(client)

    body = client.get("/api/auth/me", headers=_bearer(tokens["access_token"])).json()

    assert body["user"]["email"] == "ops@example.com"
    assert body["user"]["role"] == "operator"


def test_refresh_over_http_rotates_and_the_old_token_dies(client, auth_enabled, clean_db):
    _make_user()
    tokens = _login(client)

    rotated = client.post(
        "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )

    assert rotated.status_code == 200
    assert rotated.json()["refresh_token"] != tokens["refresh_token"]
    replay = client.post(
        "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert replay.status_code == 401
    assert replay.json()["detail"]["code"] == "REFRESH_REPLAYED"


def test_device_listing_and_revocation_over_http(client, auth_enabled, clean_db):
    _make_user()
    tokens = _login(client, device_fingerprint="tab-9", device_platform="web")
    headers = _bearer(tokens["access_token"])

    devices = client.get("/api/auth/devices", headers=headers).json()["devices"]
    assert len(devices) == 1
    assert devices[0]["platform"] == "web"

    revoked = client.delete(f"/api/auth/devices/{devices[0]['id']}", headers=headers)
    assert revoked.status_code == 200
    assert revoked.json()["is_revoked"] is True

    # The token that device was using no longer works.
    assert client.get("/api/status", headers=headers).status_code == 401


def test_a_user_cannot_revoke_another_users_device(client, auth_enabled, clean_db):
    """Ownership is checked: a guessed id is reported as absent, not revoked."""

    _make_user(email="owner@example.com")
    owner_tokens = _login(
        client, email="owner@example.com", device_fingerprint="owner-tab"
    )
    owner_devices = client.get(
        "/api/auth/devices", headers=_bearer(owner_tokens["access_token"])
    ).json()["devices"]

    _make_user(email="other@example.com")
    other_tokens = _login(
        client, email="other@example.com", device_fingerprint="other-tab"
    )
    response = client.delete(
        f"/api/auth/devices/{owner_devices[0]['id']}",
        headers=_bearer(other_tokens["access_token"]),
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "DEVICE_NOT_FOUND"
    # The owner's session is untouched.
    assert (
        client.get("/api/status", headers=_bearer(owner_tokens["access_token"])).status_code
        == 200
    )


def test_a_refused_login_is_reported_to_the_notifier(
    client, auth_enabled, clean_db, monkeypatch
):
    """A password spray must reach the operator, not vanish into an AttributeError."""

    from app.observability import notifications

    calls: list[tuple] = []
    monkeypatch.setattr(
        notifications, "notify_async", lambda *args, **kwargs: calls.append((args, kwargs))
    )
    _make_user()

    response = client.post(
        "/api/auth/login",
        json={"email": "ops@example.com", "password": "wrong-password-value"},
    )

    assert response.status_code == 401
    assert calls, "a refused login must notify"
    assert calls[0][0][0] == "auth_login_failed"
    assert calls[0][1]["email"] == "ops@example.com"


def test_logout_over_http_ends_the_session(client, auth_enabled, clean_db):
    _make_user()
    tokens = _login(client)

    # Logout is not a public path: only a signed-in caller may end its session.
    headers = _bearer(tokens["access_token"])
    assert (
        client.post(
            "/api/auth/logout",
            json={"refresh_token": tokens["refresh_token"]},
            headers=headers,
        ).status_code
        == 200
    )
    again = client.post(
        "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert again.status_code == 401


def test_no_response_ever_contains_a_hash_or_a_password(client, auth_enabled, clean_db):
    _make_user(role="admin")
    tokens = _login(client)

    bodies = [
        client.post(
            "/api/auth/login", json={"email": "ops@example.com", "password": PASSWORD}
        ).text,
        client.get("/api/auth/me", headers=_bearer(tokens["access_token"])).text,
        client.get("/api/auth/users", headers=_bearer(tokens["access_token"])).text,
        client.get("/api/auth/devices", headers=_bearer(tokens["access_token"])).text,
    ]
    for body in bodies:
        assert "scrypt" not in body.lower()
        assert PASSWORD not in body


# --- the console learns whether a login exists, without trying one ----------


def test_meta_and_status_advertise_a_user_login_when_it_exists(
    client, auth_enabled, clean_db
):
    """The console draws a sign-in form from a reported fact, not from a 401."""

    headers = {"X-API-Key": API_KEY}

    meta = client.get("/api/meta", headers=headers).json()
    assert meta["auth"] == {
        "api_key_required": True,
        "users_enabled": True,
        "user_login_available": True,
    }

    status = client.get("/api/status", headers=headers).json()
    assert status["security"]["users_enabled"] is True
    assert status["security"]["user_login_available"] is True


def test_a_deployment_without_users_advertises_no_login(client, clean_db):
    """Users are off by default: the console must fall back to the API key."""

    meta = client.get("/api/meta").json()
    assert meta["auth"]["users_enabled"] is False
    assert meta["auth"]["user_login_available"] is False

    status = client.get("/api/status").json()
    assert status["security"]["user_login_available"] is False


def test_users_without_a_signing_secret_advertise_no_login(
    client, clean_db, monkeypatch
):
    """A login nobody can verify is not offered: enabled is not the same as usable."""

    monkeypatch.setattr(settings, "auth_users_enabled", True)
    monkeypatch.setattr(settings, "auth_jwt_secret", SecretStr(""))

    meta = client.get("/api/meta").json()
    assert meta["auth"]["users_enabled"] is True
    assert meta["auth"]["user_login_available"] is False
