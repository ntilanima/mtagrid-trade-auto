"""Password reset and email recovery, delivered through the linked Telegram chat.

No test contacts Telegram: the sender captures codes and notices. The reset flow
is proved end to end — request, code, new password, old password refused, new
password + login code accepted.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from app.auth.service import AuthError, AuthService
from app.config import settings

PASSWORD = "a-long-enough-password"
NEW_PASSWORD = "a-brand-new-password"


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

    def send_notice(self, chat_id, text):
        self.store.append({"chat_id": chat_id, "notice": text})
        return True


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


def _stub_bot(monkeypatch):
    monkeypatch.setattr(
        "app.auth.service.telegram_settings",
        SimpleNamespace(auth_bot_username=lambda: "testauthbot"),
    )
    monkeypatch.setattr("app.auth.service.get_updates", lambda token, **kwargs: [])


@pytest.fixture()
def sent():
    return []


@pytest.fixture()
def auth(monkeypatch, clean_db, sent):
    _enable(monkeypatch)
    _stub_bot(monkeypatch)
    return AuthService(settings, code_sender=FakeSender(sent))


def _verified(auth, sent, email="ops@example.com", phone="+254700000001", chat="555"):
    auth.register(email, PASSWORD, telegram_chat_id=chat, phone=phone)
    auth.verify_telegram(email, sent[-1]["code"])


# --- forgot password --------------------------------------------------------
def test_forgot_password_reset_flow(auth, sent):
    _verified(auth, sent)

    body = auth.request_password_reset("ops@example.com")
    assert body["requested"] is True
    reset_code = sent[-1]["code"]
    assert sent[-1]["purpose"] == "password_reset"

    assert auth.reset_password("ops@example.com", reset_code, NEW_PASSWORD)["reset"] is True

    with pytest.raises(AuthError) as old:
        auth.login("ops@example.com", PASSWORD)
    assert old.value.code == "CREDENTIALS_INVALID"

    challenge = auth.login("ops@example.com", NEW_PASSWORD)
    assert challenge["challenge"] == "telegram"
    assert auth.verify_login("ops@example.com", sent[-1]["code"])["access_token"]


def test_forgot_password_is_uniform_for_an_unknown_address(auth, sent):
    before = len(sent)

    body = auth.request_password_reset("nobody@example.com")

    assert body["requested"] is True
    assert len(sent) == before  # nothing sent, and the answer did not differ


def test_a_wrong_reset_code_is_refused(auth, sent):
    _verified(auth, sent)
    auth.request_password_reset("ops@example.com")
    code = sent[-1]["code"]
    wrong = "111111" if code == "000000" else "000000"

    with pytest.raises(AuthError) as exc:
        auth.reset_password("ops@example.com", wrong, NEW_PASSWORD)
    assert exc.value.code == "VERIFICATION_INVALID"


def test_a_short_new_password_does_not_consume_the_code(auth, sent):
    _verified(auth, sent)
    auth.request_password_reset("ops@example.com")
    code = sent[-1]["code"]

    with pytest.raises(AuthError) as short:
        auth.reset_password("ops@example.com", code, "short")
    assert short.value.code == "PASSWORD_REJECTED"

    assert auth.reset_password("ops@example.com", code, NEW_PASSWORD)["reset"] is True


def test_recovery_is_unavailable_without_a_bot_token(monkeypatch, clean_db):
    _enable(monkeypatch)
    monkeypatch.setattr(settings, "auth_telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr(""))
    service = AuthService(settings, code_sender=FakeSender([]))

    with pytest.raises(AuthError) as exc:
        service.request_password_reset("ops@example.com")
    assert exc.value.code == "RECOVERY_UNAVAILABLE"


# --- forgot email -----------------------------------------------------------
def test_email_recovery_sends_the_registered_email_to_the_chat(auth, sent):
    _verified(auth, sent)

    body = auth.recover_email("+254700000001")

    assert body["requested"] is True
    notice = next(row for row in sent if "notice" in row)
    assert notice["chat_id"] == "555"
    assert "ops@example.com" in notice["notice"]


def test_email_recovery_is_uniform_for_an_unknown_number(auth, sent):
    _verified(auth, sent)
    before = [row for row in sent if "notice" in row]

    body = auth.recover_email("+254799999999")

    assert body["requested"] is True
    assert [row for row in sent if "notice" in row] == before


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


def test_recovery_over_http(client, http):
    service = AuthService(settings, code_sender=FakeSender(http))
    service.register(
        "ops@example.com", PASSWORD, telegram_chat_id="555", phone="+254700000001"
    )
    service.verify_telegram("ops@example.com", http[-1]["code"])

    forgot = client.post(
        "/api/auth/password/forgot", json={"email": "ops@example.com"}
    )
    assert forgot.status_code == 200, forgot.text
    code = http[-1]["code"]
    assert http[-1]["purpose"] == "password_reset"

    reset = client.post(
        "/api/auth/password/reset",
        json={"email": "ops@example.com", "code": code, "password": NEW_PASSWORD},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["reset"] is True

    recovered = client.post(
        "/api/auth/email/recover", json={"phone": "+254700000001"}
    )
    assert recovered.status_code == 200, recovered.text
    assert any("ops@example.com" in row.get("notice", "") for row in http)

    status = client.get("/api/auth/status").json()
    assert status["password_reset_available"] is True
