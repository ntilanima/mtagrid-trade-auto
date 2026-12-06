"""The admin-only MT5 transport switch: backup, atomic write, restart_required.

The thing under test is a **process setting** changed by a web request, which is
exactly the kind of feature that must not lie. So every test here is about what
the answer says and what the file shows afterwards, never about the request
succeeding.

Auth is exercised at both levels: the HTTP middleware (which refuses a viewer's
write) and this route's own rule (an **operator** may write settings but not the
transport, because it decides the endpoint every order is sent to).
"""

from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import select

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.auth.service import AuthService  # noqa: E402
from app.config import settings  # noqa: E402
from app.db.models import SettingsAudit  # noqa: E402

PASSWORD = "a-long-enough-password"
API_KEY = "k" * 32
TOKEN = "t" * 32
NEW_TOKEN = "n" * 40


@pytest.fixture()
def env_file(tmp_path, monkeypatch) -> Path:
    target = tmp_path / ".env"
    target.write_text(
        "# deployment\nMT5_BRIDGE_URL=http://127.0.0.1:8790\n"
        "MT5_BRIDGE_TOKEN=" + TOKEN + "\nMT5_SIMULATED=false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "deployment_env_file", str(target))
    return target


@pytest.fixture()
def auth_enabled(monkeypatch, clean_db):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr(API_KEY))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))
    monkeypatch.setattr(settings, "auth_users_enabled", True)
    monkeypatch.setattr(settings, "auth_jwt_secret", SecretStr("s" * 48))
    monkeypatch.setattr(settings, "auth_access_token_seconds", 900)
    monkeypatch.setattr(settings, "auth_max_failed_logins", 100)
    return settings


def _token_for(client, role: str, email: str) -> str:
    AuthService(settings).create_user(email, PASSWORD, role=role)
    response = client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _post(client, payload: dict, *, token: str | None = None, api_key: bool = False):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if api_key:
        headers["X-API-Key"] = API_KEY
    return client.post("/api/deployment/mt5-transport", json=payload, headers=headers)


def _body(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# --- posture ----------------------------------------------------------------


def test_posture_reports_the_transport_without_the_token(client, env_file):
    response = client.get("/api/deployment/mt5-transport")

    assert response.status_code == 200, response.text
    body = response.json()
    # The running process has no bridge URL in the test environment, while the
    # file it would load on restart does: that gap is what `restart_pending` is.
    assert body["transport"] == "unconfigured"
    assert body["file"]["url"] == "http://127.0.0.1:8790"
    assert body["restart_pending"] is True
    assert body["env_file"] == str(env_file)
    assert body["writable"] is True
    assert body["requires_role"] == "admin"
    assert body["restart_required_after_change"] is True
    assert TOKEN not in response.text
    # The effective token is unset here; the file's fingerprint is what identifies
    # the secret a restart would load, and it is never the secret itself.
    assert body["effective"]["token_fingerprint"] == ""
    assert len(body["file"]["token_fingerprint"]) == 12


# --- check (the default) ----------------------------------------------------


def test_a_check_writes_nothing_and_explains_the_change(client, env_file):
    before = _body(env_file)

    response = _post(client, {"url": "https://mt5.example.com", "token": NEW_TOKEN})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["applied"] is False
    assert body["ok"] is True
    assert body["restart_required"] is True
    assert body["changes"]["MT5_SIMULATED"] == "false"
    assert body["changes"]["MT5_BRIDGE_TOKEN"].startswith("****")
    assert body["next"]["url"] == "https://mt5.example.com"
    assert len(body["next"]["token_fingerprint"]) == 12
    assert NEW_TOKEN not in response.text
    assert _body(env_file) == before


# --- apply ------------------------------------------------------------------


def test_apply_writes_the_file_with_a_backup(client, env_file, monkeypatch, tmp_path):
    from app.deployment import env_file as env_module

    monkeypatch.setattr(env_module, "DEFAULT_BACKUPS", tmp_path / "backups")

    response = _post(
        client, {"url": "https://mt5.example.com", "token": NEW_TOKEN, "apply": True}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["applied"] is True
    assert body["written"] is True
    assert body["restart_required"] is True
    backup = Path(body["backup"])
    assert backup.exists()
    assert "backups" in str(backup)

    text = _body(env_file)
    assert "MT5_BRIDGE_URL=https://mt5.example.com" in text
    assert f"MT5_BRIDGE_TOKEN={NEW_TOKEN}" in text
    assert "MT5_SIMULATED=false" in text
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert NEW_TOKEN not in response.text


def test_applying_the_same_value_again_is_idempotent(
    client, env_file, monkeypatch, tmp_path
):
    from app.deployment import env_file as env_module

    monkeypatch.setattr(env_module, "DEFAULT_BACKUPS", tmp_path / "backups")
    payload = {"url": "https://mt5.example.com", "token": NEW_TOKEN, "apply": True}
    _post(client, payload)

    second = _post(client, payload)

    assert second.status_code == 200, second.text
    body = second.json()
    assert body["applied"] is True
    assert body["written"] is False
    assert body["backup"] == ""
    assert any("already said this" in note for note in body["notes"])


def test_clearing_removes_the_transport(client, env_file, monkeypatch, tmp_path):
    from app.deployment import env_file as env_module

    monkeypatch.setattr(env_module, "DEFAULT_BACKUPS", tmp_path / "backups")

    response = _post(client, {"clear": True, "apply": True})

    assert response.status_code == 200, response.text
    text = _body(env_file)
    assert "MT5_BRIDGE_URL=\n" in text
    assert "MT5_BRIDGE_TOKEN=\n" in text
    assert any(
        "MT5_GATEWAY_NOT_CONFIGURED" in note for note in response.json()["notes"]
    )


# --- refusals ---------------------------------------------------------------


@pytest.mark.parametrize(
    "payload, needle",
    [
        ({"url": "http://mt5.example.com", "token": NEW_TOKEN}, "https"),
        ({"url": "ftp://mt5.example.com", "token": NEW_TOKEN}, "http://"),
        ({"url": "https://user:pw@mt5.example.com", "token": NEW_TOKEN}, "credentials"),
        ({"url": "https://mt5.example.com?a=1", "token": NEW_TOKEN}, "query"),
        ({"url": "https://mt5.example.com", "token": "short"}, "16 characters"),
        ({"url": "https://mt5.example.com"}, "TOKEN"),
        ({"token": NEW_TOKEN}, "required"),
    ],
)
def test_blockers_refuse_and_write_nothing(client, env_file, payload, needle):
    before = _body(env_file)

    response = _post(client, {**payload, "apply": True})

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "MT5_TRANSPORT_REFUSED"
    assert any(needle.lower() in item.lower() for item in detail["blockers"]), detail
    assert _body(env_file) == before


def test_an_unwritable_env_file_is_refused_with_the_reason(
    client, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "deployment_env_file", str(tmp_path))

    response = _post(
        client, {"url": "https://mt5.example.com", "token": NEW_TOKEN, "apply": True}
    )

    assert response.status_code == 409, response.text
    blockers = response.json()["detail"]["blockers"]
    assert any("directory" in item for item in blockers), blockers


# --- authority --------------------------------------------------------------


def test_an_operator_may_change_settings_but_not_the_transport(
    client, env_file, auth_enabled
):
    token = _token_for(client, "operator", "ops@example.com")

    response = _post(
        client, {"url": "https://mt5.example.com", "token": NEW_TOKEN}, token=token
    )

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "ADMIN_REQUIRED"


def test_a_viewer_is_refused_by_the_middleware(client, env_file, auth_enabled):
    token = _token_for(client, "viewer", "viewer@example.com")

    response = _post(
        client, {"url": "https://mt5.example.com", "token": NEW_TOKEN}, token=token
    )

    assert response.status_code == 403


def test_an_admin_may_check_and_apply(
    client, env_file, auth_enabled, monkeypatch, tmp_path
):
    from app.deployment import env_file as env_module

    monkeypatch.setattr(env_module, "DEFAULT_BACKUPS", tmp_path / "backups")
    token = _token_for(client, "admin", "admin@example.com")

    response = _post(
        client,
        {"url": "https://mt5.example.com", "token": NEW_TOKEN, "apply": True},
        token=token,
    )

    assert response.status_code == 200, response.text
    assert response.json()["applied"] is True


def test_the_api_key_counts_as_admin(client, env_file):
    response = _post(
        client, {"url": "https://mt5.example.com", "token": NEW_TOKEN}, api_key=True
    )

    assert response.status_code == 200, response.text


# --- audit ------------------------------------------------------------------


def test_the_change_is_audited_without_the_token(
    client, env_file, auth_enabled, session, monkeypatch, tmp_path
):
    from app.deployment import env_file as env_module

    monkeypatch.setattr(env_module, "DEFAULT_BACKUPS", tmp_path / "backups")
    token = _token_for(client, "admin", "admin@example.com")

    _post(
        client,
        {"url": "https://mt5.example.com", "token": NEW_TOKEN, "apply": True},
        token=token,
    )

    rows = (
        session.execute(
            select(SettingsAudit).where(
                SettingsAudit.setting == "deployment:mt5-transport"
            )
        )
        .scalars()
        .all()
    )
    assert rows
    row = rows[-1]
    assert row.source == "deployment-api"
    assert row.validation == "ok"
    assert NEW_TOKEN not in str(row.new_value)
    assert NEW_TOKEN not in str(row.old_value)
