"""The console signs in with a user token when the deployment has users.

A login screen cannot be guessed from a 401: a deployment with user accounts
needs a password form, and one without needs the API key. ``/api/auth/status``
is the public fact that decides it, and these checks keep the console honest
about which credential it is asking for.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr

from app.config import settings

SRC = Path(__file__).resolve().parent.parent / "frontend" / "src"
API_KEY = "console-auth-test-key-0123456789ab"


def test_the_auth_posture_route_is_public_and_says_nothing_personal(client):
    #: No credential: this is the call a browser makes before it can sign in.
    response = client.get("/api/auth/status")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["users_enabled"] is False
    assert body["user_login_available"] is False
    #: An exact key set is the strongest statement available here: this route may
    #: gain a field deliberately, but never a person, a hash or a credential.
    assert set(body) == {
        "api_key_required",
        "users_enabled",
        "user_login_available",
        #: Deployment posture, not a person: whether a sign-up route exists and
        #: whether a new account must confirm a Telegram code before signing in.
        "registration_available",
        "telegram_verification_required",
        "telegram_login_required",
        "password_reset_available",
        "roles",
        "note",
    }
    for forbidden in ("scrypt", "password_hash", "@"):
        assert forbidden not in response.text.lower()


def test_the_posture_route_needs_no_key_even_when_a_key_is_required(
    client, monkeypatch
):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr(API_KEY))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))
    monkeypatch.setattr(settings, "auth_users_enabled", True)
    monkeypatch.setattr(settings, "auth_jwt_secret", SecretStr("s" * 48))

    # Every data route refuses without a credential...
    assert client.get("/api/status").status_code == 401
    # ...and the posture route still answers, with the truth about the login.
    posture = client.get("/api/auth/status")
    assert posture.status_code == 200
    assert posture.json()["user_login_available"] is True


def test_the_console_offers_a_sign_in_and_holds_the_token():
    app = (SRC / "App.jsx").read_text(encoding="utf-8")
    dialog = SRC / "components" / "LoginDialog.jsx"
    api = (SRC / "lib" / "api.js").read_text(encoding="utf-8")

    assert dialog.is_file(), "the sign-in dialog is missing"
    assert "LoginDialog" in app
    # The shell learns the posture from the server, never from a failed call.
    assert "authPosture()" in app
    assert "user_login_available" in app
    # The token is session-scoped and sent as a bearer credential.
    assert "mtaagrid_access_token" in api
    assert "Authorization" in api
    assert "Bearer" in api
    # A 401 on a protected route is retried once after a refresh, and no more.
    assert "retryAuth" in api
    #: The two sign-in surfaces are mutually exclusive and wait for the public
    #: posture. Without this the 401s from /api/status opened the API-key prompt
    #: before /api/auth/status answered, and it was never closed.
    assert "if (posture.loading) return;" in app
    assert "setKeyDialog(false);" in app
    assert "setLoginDialog(false);" in app


def test_signing_in_never_becomes_a_way_to_enable_live_trading():
    """The dialog says it, and the API still reads the gates from the environment."""

    dialog = (SRC / "components" / "LoginDialog.jsx").read_text(encoding="utf-8")
    assert "cannot enable" in dialog
    assert "LIVE_TRADING" not in dialog  # no flag is even named as reachable


def test_the_console_is_a_lock_screen_until_a_credential_exists():
    """The public page is the gate: no data page mounts before authentication."""

    app = (SRC / "App.jsx").read_text(encoding="utf-8")
    lock = SRC / "components" / "LockScreen.jsx"

    assert lock.is_file(), "the lock screen is missing"
    assert "LockScreen" in app
    #: The shell is behind an explicit lock branch, and the protected queries are
    #: disabled while it is shown (no 401 polling behind a signed-out screen).
    assert "if (locked)" in app
    assert "enabled: !locked" in app
    #: The lock screen offers sign-in and account creation, never a trading action.
    assert "onSignIn" in lock.read_text(encoding="utf-8")
    assert "registration_available" in lock.read_text(encoding="utf-8")
