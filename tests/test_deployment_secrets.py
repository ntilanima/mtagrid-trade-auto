"""Admin secret rotation: write-only, audited, and refused for authority keys.

The point of this file is the **refusal**. A browser that can edit `LIVE_TRADING_ENABLED`
or mint itself an `API_KEY` would quietly undo Article 1 and Article 3.3, so each
protected key is asserted to be refused *by name*, with the file unchanged
afterwards.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.deployment import env_file as env_file_module  # noqa: E402
from app.deployment import env_secrets  # noqa: E402

TOKEN = "123456:AAH-this-is-a-test-token"
NEW_TOKEN = "654321:AAH-this-is-the-rotated-token"


@pytest.fixture()
def env_path(tmp_path, monkeypatch) -> Path:
    target = tmp_path / ".env"
    target.write_text(
        "# deployment\n"
        f"TELEGRAM_BOT_TOKEN={TOKEN}\n"
        "TELEGRAM_CHAT_ID=4242\n"
        "LIVE_TRADING_ENABLED=false\n"
        "API_KEY=" + ("k" * 32) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "deployment_env_file", str(target))
    monkeypatch.setattr(env_file_module, "DEFAULT_BACKUPS", tmp_path / "backups")
    return target


def test_posture_reports_presence_and_fingerprint_but_never_a_value(env_path):
    posture = env_secrets.posture(settings_obj=settings)

    rows = {row["key"]: row for row in posture["secrets"]}
    token = rows["TELEGRAM_BOT_TOKEN"]
    assert token["configured"] is True
    assert token["in_file"] is True
    assert token["fingerprint"] == env_secrets.fingerprint(TOKEN)
    assert token["masked"].endswith("oken")
    #: The value itself must not appear anywhere in the payload.
    assert TOKEN not in str(posture)
    assert posture["requires_role"] == "admin"
    assert posture["restart_required_after_change"] is True


def test_every_authority_key_is_refused_by_name(env_path):
    """The conditions that decide real money, and the bootstrap roots."""

    for key in (
        "LIVE_TRADING_ENABLED",
        "EXECUTION_LAYER_ENABLED",
        "EXECUTION_ENVIRONMENT",
        "LIVE_TRADING_ACKNOWLEDGEMENT",
        "API_AUTH_ENABLED",
        "APP_ENV",
        "MT5_LIVE_TRADING_ENABLED",
        "CTRADER_IS_DEMO",
        "API_KEY",
        "AUTH_JWT_SECRET",
        "CREDENTIAL_ENCRYPTION_KEY",
        "DATABASE_URL",
    ):
        plan = env_secrets.preview(
            [env_secrets.SecretChange(key=key, value="true")], settings_obj=settings
        )
        assert plan["ok"] is False, key
        assert plan["changes"][key]["action"] == "refused"
        assert any(key in blocker for blocker in plan["blockers"])
        with pytest.raises(env_secrets.SecretRefused):
            env_secrets.apply(
                [env_secrets.SecretChange(key=key, value="true")], settings_obj=settings
            )

    #: Nothing was written by any of those attempts.
    assert "LIVE_TRADING_ENABLED=false" in env_path.read_text(encoding="utf-8")


def test_a_secret_rotates_atomically_with_a_backup_and_says_restart_required(env_path):
    plan = env_secrets.apply(
        [env_secrets.SecretChange(key="TELEGRAM_BOT_TOKEN", value=NEW_TOKEN)],
        settings_obj=settings,
    )

    assert plan["ok"] is True
    assert plan["applied"] is True
    assert plan["restart_required"] is True
    #: Keys and fingerprints only: the response never carries the value.
    assert NEW_TOKEN not in str(plan)
    assert plan["changes"]["TELEGRAM_BOT_TOKEN"]["next_fingerprint"] == (
        env_secrets.fingerprint(NEW_TOKEN)
    )

    text = env_path.read_text(encoding="utf-8")
    assert f"TELEGRAM_BOT_TOKEN={NEW_TOKEN}" in text
    assert TOKEN not in text
    #: The unrelated lines are untouched, including the protected one.
    assert "TELEGRAM_CHAT_ID=4242" in text
    assert "LIVE_TRADING_ENABLED=false" in text
    assert plan["backup"] and Path(plan["backup"]).is_file()


def test_an_empty_value_clears_the_key(env_path):
    env_secrets.apply(
        [env_secrets.SecretChange(key="TELEGRAM_CHAT_ID", value="")], settings_obj=settings
    )
    assert "TELEGRAM_CHAT_ID=\n" in env_path.read_text(encoding="utf-8")


def test_a_malformed_value_is_refused_before_anything_is_written(env_path):
    original = env_path.read_text(encoding="utf-8")
    plan = env_secrets.preview(
        [env_secrets.SecretChange(key="TELEGRAM_CHAT_ID", value="not-a-chat-id")],
        settings_obj=settings,
    )
    assert plan["ok"] is False
    assert plan["changes"]["TELEGRAM_CHAT_ID"]["reason"] == "bad format"
    assert env_path.read_text(encoding="utf-8") == original


def test_an_unknown_key_is_refused_rather_than_appended(env_path):
    plan = env_secrets.preview(
        [env_secrets.SecretChange(key="TOTALLY_NEW_KEY", value="x")],
        settings_obj=settings,
    )
    assert plan["ok"] is False
    assert plan["changes"]["TOTALLY_NEW_KEY"]["reason"] == "not in the editable set"


def test_the_route_answers_posture_and_refuses_a_protected_key(env_path, client):
    posture = client.get("/api/deployment/secrets")
    assert posture.status_code == 200
    body = posture.json()
    assert {row["key"] for row in body["secrets"]} >= {"TELEGRAM_BOT_TOKEN"}
    assert TOKEN not in posture.text
    assert {row["key"] for row in body["protected"]} >= {"LIVE_TRADING_ENABLED"}

    refused = client.post(
        "/api/deployment/secrets",
        json={"changes": {"LIVE_TRADING_ENABLED": "true"}, "apply": True},
    )
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "DEPLOYMENT_SECRET_REFUSED"
    assert any("LIVE_TRADING_ENABLED" in blocker for blocker in detail["blockers"])
    assert "LIVE_TRADING_ENABLED=false" in env_path.read_text(encoding="utf-8")

    checked = client.post(
        "/api/deployment/secrets",
        json={"changes": {"TELEGRAM_BOT_TOKEN": NEW_TOKEN}, "apply": False},
    )
    assert checked.status_code == 200
    assert checked.json()["applied"] is False
    assert NEW_TOKEN not in checked.text
    #: A check writes nothing.
    assert TOKEN in env_path.read_text(encoding="utf-8")
