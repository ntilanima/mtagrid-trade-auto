"""The auth service: login, rotation, replay detection, devices and lockout."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from app.auth.service import AuthError, AuthService
from app.config import settings

PASSWORD = "a-long-enough-password"


@pytest.fixture()
def auth(monkeypatch) -> AuthService:
    monkeypatch.setattr(settings, "auth_users_enabled", True)
    monkeypatch.setattr(settings, "auth_jwt_secret", SecretStr("k" * 48))
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "auth_access_token_seconds", 900)
    monkeypatch.setattr(settings, "auth_refresh_token_days", 7)
    monkeypatch.setattr(settings, "auth_max_failed_logins", 3)
    monkeypatch.setattr(settings, "auth_lockout_minutes", 5)
    return AuthService(settings)


@pytest.fixture()
def user(auth, clean_db) -> dict:
    return auth.create_user("ops@example.com", PASSWORD, role="operator")


def test_a_created_user_never_exposes_its_hash(auth, user):
    assert "scrypt" not in str(user)
    assert "password" not in str(user).lower()


def test_a_duplicate_email_is_refused(auth, user):
    with pytest.raises(AuthError) as excinfo:
        auth.create_user("OPS@example.com", PASSWORD)

    assert excinfo.value.code == "EMAIL_TAKEN"


def test_a_short_password_is_refused_at_creation(auth, clean_db):
    with pytest.raises(AuthError) as excinfo:
        auth.create_user("short@example.com", "tiny")

    assert excinfo.value.code == "PASSWORD_REJECTED"


def test_set_role_promotes_and_makes_the_old_token_stop_working(auth, user, clean_db):
    """A self-registered viewer is promoted by an operator with shell access.

    The token carries the role it was issued with, so a promotion (or demotion)
    must not leave a live token claiming the old one.
    """

    issued = auth.login("ops@example.com", PASSWORD)
    assert auth.verify_access_token(issued["access_token"])["role"] == "operator"

    updated = auth.set_role(user["id"], "admin")
    assert updated["role"] == "admin"

    with pytest.raises(AuthError):
        auth.verify_access_token(issued["access_token"])

    again = auth.login("ops@example.com", PASSWORD)
    assert again["user"]["role"] == "admin"


def test_set_role_refuses_an_unknown_role_and_leaves_the_user_alone(auth, user, clean_db):
    with pytest.raises(AuthError) as excinfo:
        auth.set_role(user["id"], "owner")

    assert excinfo.value.code == "ROLE_INVALID"
    assert [u for u in auth.list_users() if u["id"] == user["id"]][0]["role"] == "operator"


def test_login_issues_a_pair_and_verifies_the_access_token(auth, user):
    issued = auth.login("ops@example.com", PASSWORD)

    assert issued["token_type"] == "bearer"
    assert issued["user"]["role"] == "operator"
    assert issued["access_token"].count(".") == 2
    assert len(issued["refresh_token"]) >= 40
    verified = auth.verify_access_token(issued["access_token"])
    assert verified["id"] == user["id"]
    assert verified["role"] == "operator"


def test_login_is_case_insensitive_about_the_email(auth, user):
    issued = auth.login("OPS@Example.com", PASSWORD)

    assert issued["user"]["id"] == user["id"]


def test_a_wrong_password_and_an_unknown_email_fail_identically(auth, user):
    with pytest.raises(AuthError) as wrong:
        auth.login("ops@example.com", "the-wrong-password")
    with pytest.raises(AuthError) as unknown:
        auth.login("nobody@example.com", PASSWORD)

    assert wrong.value.code == unknown.value.code == "CREDENTIALS_INVALID"
    assert str(wrong.value) == str(unknown.value)


def test_repeated_failures_lock_the_account(auth, user):
    for _ in range(3):
        with pytest.raises(AuthError):
            auth.login("ops@example.com", "wrong-password-123")

    with pytest.raises(AuthError) as excinfo:
        auth.login("ops@example.com", PASSWORD)
    assert excinfo.value.code == "ACCOUNT_LOCKED"


def test_refresh_rotates_the_lineage(auth, user):
    first = auth.login("ops@example.com", PASSWORD)
    second = auth.refresh(first["refresh_token"])

    assert second["session_id"] != first["session_id"]
    assert second["refresh_token"] != first["refresh_token"]
    assert auth.verify_access_token(second["access_token"])["id"] == user["id"]


def test_replaying_a_rotated_refresh_token_revokes_everything(auth, user):
    first = auth.login("ops@example.com", PASSWORD)
    second = auth.refresh(first["refresh_token"])

    with pytest.raises(AuthError) as replay:
        auth.refresh(first["refresh_token"])
    assert replay.value.code == "REFRESH_REPLAYED"

    # The whole lineage is now dead, including the token issued after rotation.
    with pytest.raises(AuthError) as dead:
        auth.refresh(second["refresh_token"])
    assert dead.value.code == "SESSION_REVOKED"

    with pytest.raises(AuthError):
        auth.verify_access_token(second["access_token"])


def test_logout_revokes_the_refresh_token_and_is_idempotent(auth, user):
    issued = auth.login("ops@example.com", PASSWORD)

    assert auth.logout(issued["refresh_token"]) == {"revoked": True}
    assert auth.logout(issued["refresh_token"]) == {"revoked": True}
    with pytest.raises(AuthError) as excinfo:
        auth.refresh(issued["refresh_token"])
    assert excinfo.value.code == "SESSION_REVOKED"


def test_a_device_is_registered_once_and_reused(auth, user):
    device = {"fingerprint": "pixel-7a", "name": "Pixel", "platform": "android"}
    first = auth.login("ops@example.com", PASSWORD, device=device)
    second = auth.login("ops@example.com", PASSWORD, device=device)

    devices = auth.list_devices(user["id"])
    assert len(devices) == 1
    assert devices[0]["platform"] == "android"
    assert first["user"]["id"] == second["user"]["id"]


def test_revoking_a_device_kills_its_sessions_and_blocks_re_registration(auth, user):
    device = {"fingerprint": "lost-phone", "name": "Lost", "platform": "android"}
    issued = auth.login("ops@example.com", PASSWORD, device=device)
    device_id = auth.list_devices(user["id"])[0]["id"]

    result = auth.revoke_device(device_id)

    assert result["is_revoked"] is True
    assert result["sessions_revoked"] == 1
    with pytest.raises(AuthError) as revoked:
        auth.refresh(issued["refresh_token"])
    assert revoked.value.code == "SESSION_REVOKED"
    with pytest.raises(AuthError):
        auth.verify_access_token(issued["access_token"])
    # Re-registering the same fingerprint must not restore a stolen device.
    with pytest.raises(AuthError) as again:
        auth.login("ops@example.com", PASSWORD, device=device)
    assert again.value.code == "DEVICE_REVOKED"


def test_changing_a_password_revokes_existing_sessions(auth, user):
    issued = auth.login("ops@example.com", PASSWORD)

    auth.set_password(user["id"], "an-entirely-different-pw")

    with pytest.raises(AuthError):
        auth.refresh(issued["refresh_token"])
    auth.login("ops@example.com", "an-entirely-different-pw")


def test_a_role_change_invalidates_an_old_token(auth, user):
    """A demotion must bite immediately, not at token expiry."""

    issued = auth.login("ops@example.com", PASSWORD)
    from app.db.database import SessionLocal
    from app.db.models import User

    with SessionLocal() as session:
        row = session.get(User, user["id"])
        row.role = "viewer"
        session.commit()

    with pytest.raises(AuthError) as excinfo:
        auth.verify_access_token(issued["access_token"])
    assert excinfo.value.code == "TOKEN_STALE"


def test_disabling_a_user_blocks_login_and_verification(auth, user):
    issued = auth.login("ops@example.com", PASSWORD)
    auth.set_active(user["id"], False)

    with pytest.raises(AuthError) as login:
        auth.login("ops@example.com", PASSWORD)
    assert login.value.code == "ACCOUNT_DISABLED"
    with pytest.raises(AuthError):
        auth.verify_access_token(issued["access_token"])


def test_login_is_refused_when_users_are_switched_off(monkeypatch, clean_db):
    monkeypatch.setattr(settings, "auth_users_enabled", False)
    service = AuthService(settings)

    with pytest.raises(AuthError) as excinfo:
        service.login("anyone@example.com", PASSWORD)
    assert excinfo.value.code == "AUTH_DISABLED"

