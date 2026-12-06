"""Telegram is the second factor on every login, and linking happens in the UI.

No test contacts Telegram: the sender captures codes and ``get_updates`` is
injected. The link flow is proved end to end — register, poll the deep link,
bind the chat, verify, then log in with a one-time code.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from app.auth.service import AuthError, AuthService
from app.config import settings

PASSWORD = "a-long-enough-password"


class FakeSender:
    def __init__(self, store):
        self.store = store

    @property
    def configured(self):
        return True

    def send_code(self, chat_id, code, *, purpose="registration"):
        self.store.append({"chat_id": chat_id, "code": code, "purpose": purpose})
        return True

    def send_contact_request(self, chat_id):
        return True


def _start_update(token, chat=777, username="alice"):
    return {
        "message": {
            "text": f"/start {token}",
            "chat": {"id": chat},
            "from": {"id": chat, "username": username},
        }
    }


def _contact_update(chat=777, phone="+254700000001", owner=None):
    return {
        "message": {
            "chat": {"id": chat},
            "from": {"id": chat},
            "contact": {
                "phone_number": phone,
                "user_id": chat if owner is None else owner,
                "first_name": "Alice",
            },
        }
    }


def _enable(monkeypatch):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "auth_users_enabled", True)
    monkeypatch.setattr(settings, "auth_jwt_secret", SecretStr("s" * 48))
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_registration_role", "viewer")
    monkeypatch.setattr(settings, "auth_telegram_verification_enabled", True)
    monkeypatch.setattr(settings, "auth_telegram_login_required", True)
    monkeypatch.setattr(settings, "auth_telegram_bot_token", SecretStr("123:abc"))
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "auth_verification_code_ttl_seconds", 600)
    monkeypatch.setattr(settings, "auth_verification_max_attempts", 3)
    monkeypatch.setattr(settings, "auth_verification_resend_seconds", 0)
    monkeypatch.setattr(settings, "auth_max_failed_logins", 100)
    monkeypatch.setattr(settings, "telegram_link_token_ttl_seconds", 600)


def _stub_bot(monkeypatch, updates=None):
    monkeypatch.setattr(
        "app.auth.service.telegram_settings",
        SimpleNamespace(auth_bot_username=lambda: "testauthbot"),
    )
    monkeypatch.setattr(
        "app.auth.service.get_updates", lambda token, **kwargs: list(updates or [])
    )


@pytest.fixture()
def sent():
    return []


@pytest.fixture()
def auth(monkeypatch, clean_db, sent):
    _enable(monkeypatch)
    _stub_bot(monkeypatch)
    return AuthService(settings, code_sender=FakeSender(sent))


def _linked_verified(auth, sent, email="ops@example.com"):
    auth.register(email, PASSWORD, telegram_chat_id="555")
    auth.verify_telegram(email, sent[-1]["code"])


# --- login is password + Telegram code --------------------------------------
def test_login_returns_a_telegram_challenge_not_tokens(auth, sent):
    _linked_verified(auth, sent)

    challenge = auth.login("ops@example.com", PASSWORD)

    assert challenge["challenge"] == "telegram"
    assert "access_token" not in challenge
    assert challenge["delivered"] is True
    assert sent[-1] == {"chat_id": "555", "code": sent[-1]["code"], "purpose": "login"}


def test_verify_login_issues_the_token_pair(auth, sent):
    _linked_verified(auth, sent)
    auth.login("ops@example.com", PASSWORD)

    issued = auth.verify_login("ops@example.com", sent[-1]["code"])

    assert issued["access_token"] and issued["refresh_token"]
    assert issued["user"]["email"] == "ops@example.com"


def test_a_wrong_login_code_is_refused(auth, sent):
    _linked_verified(auth, sent)
    auth.login("ops@example.com", PASSWORD)
    code = sent[-1]["code"]
    wrong = "111111" if code == "000000" else "000000"

    with pytest.raises(AuthError) as exc:
        auth.verify_login("ops@example.com", wrong)
    assert exc.value.code == "VERIFICATION_INVALID"


def test_an_unlinked_account_cannot_sign_in(auth):
    auth.create_user("ops@example.com", PASSWORD, role="operator")  # verified, no chat

    with pytest.raises(AuthError) as exc:
        auth.login("ops@example.com", PASSWORD)
    assert exc.value.code == "TELEGRAM_NOT_LINKED"


# --- linking from the frontend ---------------------------------------------
def test_linking_binds_chat_and_phone_then_verifies_then_logs_in(auth, sent, monkeypatch):
    result = auth.register("new@example.com", PASSWORD, phone="+254700000001")
    link = result["link"]
    assert link["deep_link"].endswith(link["token"])

    _stub_bot(monkeypatch, [_start_update(link["token"]), _contact_update()])

    first = auth.poll_link(link["token"])
    assert first["linked"] is False
    assert first["stage"] == "phone"
    assert sent == []  # no code yet: the phone is still missing

    second = auth.poll_link(link["token"])
    assert second["linked"] is True
    assert second["phone_masked"].startswith("****")
    assert second["verification_sent"] is True
    assert sent[-1]["chat_id"] == "777"
    assert sent[-1]["purpose"] == "registration"

    auth.verify_telegram("new@example.com", sent[-1]["code"])
    challenge = auth.login("new@example.com", PASSWORD)
    assert challenge["challenge"] == "telegram"
    assert sent[-1]["purpose"] == "login"
    assert auth.verify_login("new@example.com", sent[-1]["code"])["access_token"]


def test_a_forwarded_contact_card_is_ignored(auth, monkeypatch):
    link = auth.register("spoof@example.com", PASSWORD, phone="+254700000001")["link"]
    _stub_bot(monkeypatch, [_start_update(link["token"]), _contact_update(owner=999)])

    assert auth.poll_link(link["token"])["stage"] == "phone"
    status = auth.poll_link(link["token"])

    assert status["linked"] is False
    assert status["stage"] == "phone"


def test_polling_before_start_reports_not_linked(auth):
    result = auth.register("new2@example.com", PASSWORD, phone="+254700000001")

    status = auth.poll_link(result["link"]["token"])

    assert status["linked"] is False
    assert status["stage"] == "start"


def test_signup_requires_a_phone_number(auth):
    with pytest.raises(AuthError) as exc:
        auth.register("nophone@example.com", PASSWORD)
    assert exc.value.code == "PHONE_REQUIRED"


def test_a_signup_phone_that_differs_is_corrected_by_telegram(auth, monkeypatch):
    result = auth.register("correct@example.com", PASSWORD, phone="+254700000099")
    link = result["link"]
    _stub_bot(
        monkeypatch,
        [_start_update(link["token"]), _contact_update(phone="+254700000001")],
    )

    assert auth.poll_link(link["token"])["stage"] == "phone"
    status = auth.poll_link(link["token"])

    assert status["linked"] is True
    assert status["phone_corrected"] is True
    assert status["user"]["phone_verified"] is True


def test_a_verified_account_cannot_link_a_different_phone(auth, sent, monkeypatch):
    auth.register(
        "ops@example.com", PASSWORD, telegram_chat_id="555", phone="+254700000099"
    )
    auth.verify_telegram("ops@example.com", sent[-1]["code"])
    started = auth.start_link("ops@example.com", PASSWORD)
    _stub_bot(
        monkeypatch,
        [
            _start_update(started["token"], chat=555),
            _contact_update(chat=555, phone="+254700000001"),
        ],
    )

    assert auth.poll_link(started["token"])["stage"] == "phone"
    with pytest.raises(AuthError) as exc:
        auth.poll_link(started["token"])
    assert exc.value.code == "PHONE_MISMATCH"


def test_start_link_rechecks_the_password(auth):
    auth.create_user("ops@example.com", PASSWORD, role="operator")

    started = auth.start_link("ops@example.com", PASSWORD)
    assert started["deep_link"].startswith("https://t.me/testauthbot?start=")
    with pytest.raises(AuthError) as exc:
        auth.start_link("ops@example.com", "wrong-password-999")
    assert exc.value.code == "CREDENTIALS_INVALID"


# --- over HTTP --------------------------------------------------------------
@pytest.fixture()
def http(monkeypatch, clean_db, sent):
    _enable(monkeypatch)
    _stub_bot(monkeypatch)

    class _Capture(FakeSender):
        def __init__(self, *args, **kwargs):
            super().__init__(sent)

    monkeypatch.setattr("app.auth.service.TelegramCodeSender", _Capture)
    return sent


def test_login_challenge_and_verify_over_http(client, http):
    service = AuthService(settings, code_sender=FakeSender(http))
    service.register("ops@example.com", PASSWORD, telegram_chat_id="555")
    service.verify_telegram("ops@example.com", http[-1]["code"])

    challenge = client.post(
        "/api/auth/login", json={"email": "ops@example.com", "password": PASSWORD}
    )
    assert challenge.status_code == 200, challenge.text
    assert challenge.json()["challenge"] == "telegram"

    issued = client.post(
        "/api/auth/login/verify",
        json={"email": "ops@example.com", "code": http[-1]["code"]},
    )
    assert issued.status_code == 200, issued.text
    assert issued.json()["access_token"]


def test_link_start_and_status_over_http(client, http, monkeypatch):
    # An unknown account gets the same answer as a wrong password.
    missing = client.post(
        "/api/auth/telegram/link/start",
        json={"email": "nobody@example.com", "password": PASSWORD},
    )
    assert missing.status_code == 401

    created = client.post(
        "/api/auth/register",
        json={
            "email": "new@example.com",
            "password": PASSWORD,
            "phone": "+254711111111",
        },
    )
    assert created.status_code == 201, created.text
    link = created.json()["link"]

    _stub_bot(
        monkeypatch,
        [
            _start_update(link["token"], chat=888, username="bob"),
            _contact_update(chat=888, phone="+254711111111"),
        ],
    )
    first = client.get(f"/api/auth/telegram/link/status?token={link['token']}")
    assert first.status_code == 200, first.text
    assert first.json()["linked"] is False
    assert first.json()["stage"] == "phone"

    second = client.get(f"/api/auth/telegram/link/status?token={link['token']}")
    assert second.status_code == 200, second.text
    assert second.json()["linked"] is True
    assert second.json()["verification_sent"] is True
    assert second.json()["phone_masked"].startswith("****")

    verified = client.post(
        "/api/auth/verify-telegram",
        json={"email": "new@example.com", "code": http[-1]["code"]},
    )
    assert verified.status_code == 200
