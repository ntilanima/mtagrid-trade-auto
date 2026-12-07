"""Deployment readiness: preflight checks, the API, and the runner switch."""

from __future__ import annotations

import pytest

from app.config import settings
from app.deployment import preflight


def _check(report: dict, name: str) -> dict:
    return next(row for row in report["checks"] if row["name"] == name)


def test_the_report_is_self_contained(clean_db):
    report = preflight.report()

    assert set(report) >= {
        "ready",
        "generated_at",
        "environment",
        "counts",
        "blocking",
        "checks",
        "note",
    }
    assert report["counts"]["ok"] + report["counts"]["warn"] + report["counts"]["fail"] == len(
        report["checks"]
    )
    assert "no broker is contacted" in report["note"]


def test_a_development_database_is_reported_as_bootstrap_managed(clean_db):
    report = preflight.report()
    migrations = _check(report, "migrations")

    # ``clean_db`` builds the schema with create_all, so there is no alembic row.
    assert migrations["status"] == "warn"
    assert "alembic_version" in migrations["detail"]


def test_live_trading_is_reported_locked(clean_db):
    report = preflight.report()
    environment = _check(report, "environment")

    assert environment["status"] == "ok"
    assert environment["evidence"]["live_trading_enabled"] is False
    assert "locked" in environment["detail"]


def test_the_engine_isolation_warning_names_the_switch(clean_db):
    report = preflight.report()
    isolation = _check(report, "engine_isolation")

    assert isolation["status"] in ("ok", "warn")
    if isolation["status"] == "warn":
        assert "ENGINE_RUNNER=process" in isolation["hint"]


def test_the_kill_switch_is_read_not_assumed(clean_db):
    from app.execution.control import DatabaseExecutionControl

    DatabaseExecutionControl().halt("global", "preflight drill")

    report = preflight.report()
    kill_switch = _check(report, "kill_switch")

    assert kill_switch["status"] == "ok"
    assert kill_switch["evidence"]["halted"] is True


def test_authentication_disabled_in_production_blocks_readiness(clean_db, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "api_auth_enabled", False)

    report = preflight.report()

    assert report["ready"] is False
    assert "api_authentication" in report["blocking"]
    auth = _check(report, "api_authentication")
    assert auth["status"] == "fail"
    assert "API_AUTH_ENABLED" in auth["hint"]


def test_sqlite_in_production_blocks_readiness(clean_db, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")

    report = preflight.report()

    database = _check(report, "database")
    assert database["status"] == "fail"
    assert "PostgreSQL" in database["hint"]


def test_a_broker_without_its_integration_is_a_warning(clean_db, monkeypatch):
    from app.accounts import AccountService

    AccountService().create_account(
        {
            "name": "Gateway account",
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": "paper",
        }
    )
    monkeypatch.setattr(settings, "mt5_bridge_url", "")
    monkeypatch.setattr(settings, "mt5_bridge_token", "")

    report = preflight.report()

    gateway = _check(report, "mt5_gateway")
    assert gateway["status"] == "warn"
    assert "MT5_BRIDGE_URL" in gateway["hint"]


def test_credentials_without_a_key_are_a_warning_not_a_failure(clean_db, monkeypatch):
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "credential_encryption_key", SecretStr(""))

    report = preflight.report()

    key = _check(report, "credential_encryption")
    assert key["status"] == "warn"
    assert "--generate" in key["hint"]
    # A missing key blocks storing credentials, not running the platform.
    assert report["ready"] is True


# --- API -----------------------------------------------------------------


def test_the_readiness_endpoint_serves_the_report(client):
    body = client.get("/api/deployment/readiness").json()

    assert body["counts"]["fail"] == 0
    assert body["deployment"]["live_trading_locked"] is True
    assert body["deployment"]["process_isolation"] is False


def test_the_info_endpoint_never_leaks_a_secret(client):
    import json

    body = client.get("/api/deployment/info").json()
    rendered = json.dumps(body)

    assert set(body) >= {"app", "version", "environment", "engine_runner"}
    assert "://" not in body["database"]
    assert not any(
        key in body
        for key in ("api_key", "credential_encryption_key", "database_url", "token")
    )
    for secret in (
        settings.api_key.get_secret_value(),
        settings.credential_encryption_key.get_secret_value(),
        settings.mt5_bridge_token,
    ):
        if secret:
            assert secret not in rendered


def test_deployment_paths_avoid_forbidden_segments(client):
    forbidden = ("orders", "execute", "execution", "live", "funding")
    document = client.get("/openapi.json").json()
    paths = {
        path: operations
        for path, operations in document["paths"].items()
        if path.startswith("/api/deployment")
    }

    assert set(paths) == {
        "/api/deployment/readiness",
        "/api/deployment/info",
        "/api/deployment/mt5-transport",
        #: Admin-only infrastructure secrets (Article 3.7, amendment AM-3). It
        #: writes an environment file; it cannot arm execution, and the segments
        #: below are the check that no path here ever reads like an order route.
        "/api/deployment/secrets",
    }
    for path in paths:
        assert not any(token in path.lower() for token in forbidden), path

    # The invariant this test used to encode was "nothing here is a control".
    # It is now "exactly these routes write": the readiness report and the build
    # info stay read-only, and a further writing route has to be a deliberate
    # decision with its own tests — which the secret rotation has
    # (`tests/test_deployment_secrets.py`), because it writes the environment file.
    writers = [
        path
        for path, operations in paths.items()
        if set(operations) - {"get", "head", "options"}
    ]
    assert set(writers) == {
        "/api/deployment/mt5-transport",
        "/api/deployment/secrets",
    }


# --- the runner switch ----------------------------------------------------


def test_the_supervisor_takes_its_runner_from_the_deployment(monkeypatch):
    from app.engines.supervisor import EngineSupervisor

    monkeypatch.setattr(settings, "engine_runner", "process")
    supervisor = EngineSupervisor()

    assert supervisor.runner == "process"
    assert supervisor.process_mode is True


def test_an_unknown_runner_falls_back_to_threads(monkeypatch):
    from app.engines.supervisor import EngineSupervisor

    monkeypatch.setattr(settings, "engine_runner", "quantum")
    supervisor = EngineSupervisor()

    assert supervisor.runner == "thread"
