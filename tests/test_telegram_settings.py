"""Telegram settings from the console: encrypted at rest, never returned.

No test contacts Telegram. The bot lookup is injected, and a token's shape is
checked before any lookup would happen. The suite also proves the audit row
cannot leak the token and that the channel cannot place an order.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from app.config import settings
from app.runtime_config.store import SettingsStore
from app.telegram.client import TelegramAPIError
from app.telegram.settings import TelegramConfigError, TelegramSettings, telegram_settings

# A shape-valid token (numeric id, long secret). Not a real credential.
TOKEN = "123456789:" + "AbCdEfGhIjKlMnOpQrStUvWxYz012345"
OTHER = "987654321:" + "ZzYyXxWwVvUuTtSsRrQqPpOoNn654321"
CHAT = "123456789"


def _fake_lookup(token):
    return {"id": 1, "username": "mtaagridautobot", "first_name": "Mtaagrid Auto"}


@pytest.fixture()
def baseline(monkeypatch, clean_db):
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "telegram_chat_id", "")
    monkeypatch.setattr(settings, "auth_telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "auth_telegram_verification_enabled", False)
    return settings


@pytest.fixture()
def service(baseline):
    return TelegramSettings(baseline, store=SettingsStore(), bot_lookup=_fake_lookup)


# --- the secret -------------------------------------------------------------
def test_a_saved_token_is_encrypted_at_rest_and_never_returned(service, baseline):
    result = service.save(
        {"bot_token": TOKEN, "chat_id": CHAT, "verification_enabled": True},
        actor="tester",
    )

    assert result["configured"] is True
    assert result["bot_token_masked"].startswith("****")
    assert TOKEN not in str(result)
    assert result["bot_username"] == "mtaagridautobot"
    assert result["verification_enabled"] is True

    raw = SettingsStore().load_key("telegram")
    assert raw["bot_token"].startswith("mgc1:")
    assert TOKEN not in str(raw)

    # The live settings object, which the notifier and auth service read.
    assert baseline.telegram_bot_token.get_secret_value() == TOKEN
    assert baseline.telegram_chat_id == CHAT
    assert baseline.auth_telegram_verification_enabled is True


def test_a_bad_token_shape_is_refused_without_a_lookup(service):
    def boom(token):  # pragma: no cover - must never be called
        raise AssertionError("the lookup must not run for a malformed token")

    service.bot_lookup = boom
    with pytest.raises(TelegramConfigError) as exc:
        service.save({"bot_token": "not-a-token"})
    assert exc.value.code == "TELEGRAM_TOKEN_INVALID"


def test_a_token_telegram_refuses_is_not_stored(service):
    def refuse(token):
        raise TelegramAPIError("Unauthorized", code="TELEGRAM_API_REFUSED", status=401)

    service.bot_lookup = refuse
    with pytest.raises(TelegramAPIError):
        service.save({"bot_token": TOKEN})
    assert SettingsStore().load_key("telegram") == {}


def test_a_chat_id_must_be_numeric(service):
    with pytest.raises(TelegramConfigError) as exc:
        service.save({"chat_id": "@someone"})
    assert exc.value.code == "TELEGRAM_CHAT_INVALID"


def test_the_audit_row_redacts_the_token(service):
    service.save({"bot_token": TOKEN, "chat_id": CHAT})

    entries = SettingsStore().recent_audit(10)
    assert any(row["setting"] == "telegram" for row in entries)
    assert TOKEN not in str(entries)
    assert "***REDACTED***" in str(entries)


# --- fallback and reset -----------------------------------------------------
def test_clearing_a_token_falls_back_to_the_deployment(monkeypatch, clean_db):
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr(OTHER))
    monkeypatch.setattr(settings, "telegram_chat_id", "")
    monkeypatch.setattr(settings, "auth_telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "auth_telegram_verification_enabled", False)
    svc = TelegramSettings(settings, store=SettingsStore(), bot_lookup=_fake_lookup)

    svc.save({"bot_token": TOKEN})
    assert settings.telegram_bot_token.get_secret_value() == TOKEN

    svc.save({"bot_token": ""})
    assert settings.telegram_bot_token.get_secret_value() == OTHER


def test_reset_restores_the_deployment_values(service, baseline):
    service.save({"bot_token": TOKEN, "chat_id": CHAT, "verification_enabled": True})

    service.reset(actor="tester")

    assert SettingsStore().load_key("telegram") == {}
    assert baseline.telegram_bot_token.get_secret_value() == ""
    assert baseline.telegram_chat_id == ""
    assert baseline.auth_telegram_verification_enabled is False


# --- over HTTP --------------------------------------------------------------
@pytest.fixture()
def api(monkeypatch, clean_db):
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "telegram_chat_id", "")
    monkeypatch.setattr(settings, "auth_telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "auth_telegram_verification_enabled", False)
    monkeypatch.setattr(telegram_settings, "bot_lookup", _fake_lookup)
    return telegram_settings


def test_the_console_saves_and_reads_without_seeing_the_token(client, api):
    saved = client.put(
        "/api/telegram",
        json={"bot_token": TOKEN, "chat_id": CHAT, "verification_enabled": True},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["configured"] is True
    assert TOKEN not in saved.text

    read = client.get("/api/telegram")
    assert read.status_code == 200
    assert TOKEN not in read.text
    assert read.json()["bot_username"] == "mtaagridautobot"
    assert read.json()["chat_id"] == CHAT


def test_an_invalid_token_is_a_stable_error(client, api):
    response = client.put("/api/telegram", json={"bot_token": "not-a-token"})

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "TELEGRAM_TOKEN_INVALID"


def test_an_unknown_field_is_refused(client, api):
    response = client.put("/api/telegram", json={"trading_mode": "live"})

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "UNKNOWN_SETTING"


def test_the_test_endpoint_reports_not_configured(client, api):
    body = client.post("/api/telegram/test").json()

    assert body["delivered"] is False
    assert body["code"] == "TELEGRAM_NOT_CONFIGURED"
    assert body["orders_sent"] == 0


def test_the_test_endpoint_delivers_without_placing_an_order(client, api, monkeypatch):
    client.put("/api/telegram", json={"bot_token": TOKEN, "chat_id": CHAT})
    sent = []
    monkeypatch.setattr(
        "app.api.routes_telegram.send_message",
        lambda token, chat, text: sent.append((chat, text)) or True,
    )

    body = client.post("/api/telegram/test").json()

    assert body["delivered"] is True
    assert body["orders_sent"] == 0
    assert sent and sent[0][0] == CHAT


def test_reset_clears_the_override(client, api):
    client.put("/api/telegram", json={"bot_token": TOKEN, "chat_id": CHAT})

    reset = client.delete("/api/telegram")

    assert reset.status_code == 200
    assert SettingsStore().load_key("telegram") == {}
    assert reset.json()["configured"] is False


def test_telegram_settings_require_auth_when_the_deployment_does(client, api, monkeypatch):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr("k" * 32))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    assert client.get("/api/telegram").status_code == 401


def test_enabling_verification_without_any_bot_token_is_refused(service):
    """Do not advertise a code gate that has no bot able to send a code."""

    with pytest.raises(TelegramConfigError) as exc:
        service.save({"verification_enabled": True})
    assert exc.value.code == "TELEGRAM_TOKEN_MISSING"
    assert SettingsStore().load_key("telegram") == {}
