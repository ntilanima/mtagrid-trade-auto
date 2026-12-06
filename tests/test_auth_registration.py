"""Self-registration and Telegram verification: codes, expiry, and the login gate.

Every assertion here is about the account *and* the constant that survives it:
verification proves identity, never authority, and only a hash of each code is
stored. No network call is made: the sender is injected.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.auth.service import AuthError, AuthService
from app.config import settings

PASSWORD = "a-long-enough-password"
API_KEY = "k" * 32


def _different_code(code: str) -> str:
    return "111111" if code == "000000" else "000000"


class FakeSender:
    """Records what would have been sent. Never touches Telegram."""

    def __init__(self, store=None):
        self.store = store if store is not None else []

    @property
    def configured(self) -> bool:
        return True

    def send_code(self, chat_id, code, *, purpose="registration"):
        self.store.append((chat_id, code, purpose))
        return True

    def send_contact_request(self, chat_id):
        return True


def _enable(monkeypatch, *, verification: bool = True, registration: bool = True) -> None:
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr(API_KEY))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))
    monkeypatch.setattr(settings, "auth_users_enabled", True)
    monkeypatch.setattr(settings, "auth_jwt_secret", SecretStr("s" * 48))
    monkeypatch.setattr(settings, "auth_registration_enabled", registration)
    monkeypatch.setattr(settings, "auth_registration_role", "viewer")
    monkeypatch.setattr(settings, "auth_telegram_verification_enabled", verification)
    monkeypatch.setattr(settings, "auth_telegram_bot_token", SecretStr("123:abc"))
    monkeypatch.setattr(settings, "auth_verification_code_ttl_seconds", 600)
    monkeypatch.setattr(settings, "auth_verification_max_attempts", 3)
    monkeypatch.setattr(settings, "auth_verification_resend_seconds", 0)
    monkeypatch.setattr(settings, "auth_max_failed_logins", 100)
    monkeypatch.setattr(settings, "auth_lockout_minutes", 5)


@pytest.fixture()
def store() -> list:
    return []


@pytest.fixture()
def auth(monkeypatch, clean_db, store) -> AuthService:
    _enable(monkeypatch)
    monkeypatch.setattr(
        "app.auth.service.telegram_settings",
        SimpleNamespace(auth_bot_username=lambda: "testauthbot"),
    )
    monkeypatch.setattr("app.auth.service.get_updates", lambda token, **kwargs: [])
    return AuthService(settings, code_sender=FakeSender(store))


# --- the gate ---------------------------------------------------------------
def test_a_new_account_cannot_sign_in_until_the_telegram_code_is_entered(auth, store):
    result = auth.register("new@example.com", PASSWORD, telegram_chat_id="123456789")

    assert result["verification"]["required"] is True
    assert result["verification"]["delivered"] is True
    assert result["user"]["role"] == "viewer"
    assert result["user"]["is_verified"] is False
    with pytest.raises(AuthError) as blocked:
        auth.login("new@example.com", PASSWORD)
    assert blocked.value.code == "ACCOUNT_UNVERIFIED"

    chat, code, purpose = store[-1]
    assert chat == "123456789"
    assert purpose == "registration"

    assert auth.verify_telegram("new@example.com", code)["verified"] is True
    issued = auth.login("new@example.com", PASSWORD)
    assert issued["user"]["is_verified"] is True
    assert issued["user"]["role"] == "viewer"


def test_only_a_hash_of_the_code_is_stored(auth, store):
    from app.db.database import SessionLocal
    from app.db.models import AuthVerification

    result = auth.register("new@example.com", PASSWORD, telegram_chat_id="123456789")
    code = store[-1][1]

    with SessionLocal() as session:
        row = session.execute(select(AuthVerification)).scalars().one()
    assert row.code_hash != code
    assert len(row.code_hash) == 64
    assert code not in str(result)


def test_repeated_wrong_codes_are_capped(auth, store):
    auth.register("new@example.com", PASSWORD, telegram_chat_id="123456789")
    good = store[-1][1]
    wrong = _different_code(good)

    for _ in range(3):
        with pytest.raises(AuthError) as exc:
            auth.verify_telegram("new@example.com", wrong)
        assert exc.value.code == "VERIFICATION_INVALID"
    with pytest.raises(AuthError) as locked:
        auth.verify_telegram("new@example.com", good)
    assert locked.value.code == "VERIFICATION_LOCKED"


def test_an_expired_code_is_refused(auth, store, monkeypatch):
    monkeypatch.setattr(settings, "auth_verification_code_ttl_seconds", 0)
    auth.register("new@example.com", PASSWORD, telegram_chat_id="123456789")

    with pytest.raises(AuthError) as exc:
        auth.verify_telegram("new@example.com", store[-1][1])
    assert exc.value.code == "VERIFICATION_EXPIRED"


# --- resend ----------------------------------------------------------------
def test_resend_is_throttled(auth, monkeypatch):
    monkeypatch.setattr(settings, "auth_verification_resend_seconds", 3600)
    auth.register("new@example.com", PASSWORD, telegram_chat_id="123456789")

    with pytest.raises(AuthError) as exc:
        auth.resend_verification("new@example.com")
    assert exc.value.code == "RESEND_TOO_SOON"


def test_resend_invalidates_the_previous_code(auth, store):
    auth.register("new@example.com", PASSWORD, telegram_chat_id="123456789")
    first = store[-1][1]

    body = auth.resend_verification("new@example.com")

    assert body["requested"] is True and body["delivered"] is True
    assert len(store) == 2
    with pytest.raises(AuthError) as exc:
        auth.verify_telegram("new@example.com", first)
    assert exc.value.code == "VERIFICATION_INVALID"
    assert auth.verify_telegram("new@example.com", store[-1][1])["verified"] is True


# --- refusals ---------------------------------------------------------------
def test_registration_is_refused_when_switched_off(monkeypatch, clean_db):
    _enable(monkeypatch, registration=False, verification=False)
    service = AuthService(settings, code_sender=FakeSender())

    with pytest.raises(AuthError) as exc:
        service.register("anyone@example.com", PASSWORD)
    assert exc.value.code == "REGISTRATION_DISABLED"


def test_registration_without_a_chat_id_returns_a_link_instead_of_a_code(auth, store):
    result = auth.register("new@example.com", PASSWORD, phone="+254700000001")

    assert result["user"]["is_verified"] is False
    assert result["link"] is not None
    assert result["link"]["deep_link"].startswith("https://t.me/testauthbot?start=")
    assert result["link"]["token"]
    # No code is sent until the chat is linked from the console.
    assert result["verification"]["delivered"] is False
    assert store == []


def test_a_username_is_not_a_deliverable_chat_id(auth):
    with pytest.raises(AuthError) as exc:
        auth.register("new@example.com", PASSWORD, telegram_chat_id="@someone")
    assert exc.value.code == "TELEGRAM_INVALID"


def test_the_same_address_cannot_register_twice(auth):
    auth.register("new@example.com", PASSWORD, telegram_chat_id="123456789")

    with pytest.raises(AuthError) as exc:
        auth.register("NEW@example.com", PASSWORD, telegram_chat_id="123456789")
    assert exc.value.code == "EMAIL_TAKEN"


# --- other paths remain honest ---------------------------------------------
def test_an_operator_created_account_is_verified(monkeypatch, clean_db):
    _enable(monkeypatch)
    service = AuthService(settings, code_sender=FakeSender())
    service.create_user("ops@example.com", PASSWORD, role="operator")

    issued = service.login("ops@example.com", PASSWORD)
    assert issued["user"]["is_verified"] is True


def test_registration_without_verification_is_immediately_usable(monkeypatch, clean_db):
    _enable(monkeypatch, verification=False)
    service = AuthService(settings, code_sender=FakeSender())

    result = service.register("x@example.com", PASSWORD)
    assert result["verification"]["required"] is False
    assert result["user"]["is_verified"] is True
    assert service.login("x@example.com", PASSWORD)["user"]["role"] == "viewer"


# --- over HTTP --------------------------------------------------------------
@pytest.fixture()
def http_registration(monkeypatch, clean_db):
    _enable(monkeypatch)
    sent: list = []

    class _Capture(FakeSender):
        def __init__(self, *args, **kwargs):
            super().__init__(sent)

    monkeypatch.setattr("app.auth.service.TelegramCodeSender", _Capture)
    monkeypatch.setattr(
        "app.auth.service.telegram_settings",
        SimpleNamespace(auth_bot_username=lambda: "testauthbot"),
    )
    monkeypatch.setattr("app.auth.service.get_updates", lambda token, **kwargs: [])
    return sent


def test_the_full_flow_over_http(client, http_registration):
    created = client.post(
        "/api/auth/register",
        json={
            "email": "new@example.com",
            "password": PASSWORD,
            "telegram_chat_id": "123456789",
            "phone": "+254700000001",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["verification"]["required"] is True

    code = http_registration[-1][1]
    blocked = client.post(
        "/api/auth/login", json={"email": "new@example.com", "password": PASSWORD}
    )
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "ACCOUNT_UNVERIFIED"

    verified = client.post(
        "/api/auth/verify-telegram",
        json={"email": "new@example.com", "code": code},
    )
    assert verified.status_code == 200
    assert verified.json()["verified"] is True

    signed_in = client.post(
        "/api/auth/login", json={"email": "new@example.com", "password": PASSWORD}
    )
    assert signed_in.status_code == 200
    assert signed_in.json()["user"]["role"] == "viewer"


def test_registration_is_reachable_without_the_api_key(client, http_registration):
    response = client.post(
        "/api/auth/register",
        json={
            "email": "public@example.com",
            "password": PASSWORD,
            "telegram_chat_id": "123456789",
            "phone": "+254700000001",
        },
    )
    assert response.status_code == 201


def test_a_wrong_code_is_a_stable_error_over_http(client, http_registration):
    client.post(
        "/api/auth/register",
        json={
            "email": "new@example.com",
            "password": PASSWORD,
            "telegram_chat_id": "123456789",
            "phone": "+254700000001",
        },
    )
    wrong = _different_code(http_registration[-1][1])

    response = client.post(
        "/api/auth/verify-telegram", json={"email": "new@example.com", "code": wrong}
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "VERIFICATION_INVALID"


def test_the_status_endpoint_advertises_registration(client, http_registration):
    body = client.get("/api/auth/status").json()

    assert body["registration_available"] is True
    assert body["telegram_verification_required"] is True
    assert "viewer" in body["roles"]


def test_removing_the_bot_token_does_not_wave_unverified_accounts_through(
    auth, monkeypatch
):
    """The gate reads the flag, not "flag and a token exists" — fail closed."""

    auth.register("new@example.com", PASSWORD, telegram_chat_id="123456789")
    monkeypatch.setattr(settings, "auth_telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr(""))

    with pytest.raises(AuthError) as exc:
        auth.login("new@example.com", PASSWORD)
    assert exc.value.code == "ACCOUNT_UNVERIFIED"
