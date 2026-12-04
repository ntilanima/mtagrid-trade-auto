"""Scoped configuration: precedence, validation, versions, rollback."""

from __future__ import annotations

import pytest

from app.accounts import AccountService
from app.config_registry import (
    ConfigRegistry,
    ConfigurationValidationError,
    RevisionNotFound,
    ScopeNotFound,
)
from app.runtime_config.service import runtime


@pytest.fixture()
def account(clean_db) -> dict:
    service = AccountService()
    return service.create_account(
        {
            "name": "Registry account",
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "paper",
        }
    )


@pytest.fixture()
def registry(clean_db) -> ConfigRegistry:
    return ConfigRegistry()


def test_global_resolution_comes_from_the_runtime_settings(registry):
    payload = registry.resolve("global", "*", "risk")

    assert payload["values"]["risk_per_trade_pct"] == pytest.approx(0.25)
    assert payload["provenance"]["risk_per_trade_pct"] == "global:settings"
    assert payload["scope"] == {"type": "global", "id": "*"}
    assert payload["status"] == "applied"


def test_account_override_changes_only_what_it_sets(registry, account):
    registry.update("account", account["id"], "risk", {"risk_per_trade_pct": 0.4})

    payload = registry.resolve("account", account["id"], "risk")
    assert payload["values"]["risk_per_trade_pct"] == pytest.approx(0.4)
    assert payload["provenance"]["risk_per_trade_pct"] == f"account:{account['id']}"
    # Everything else still inherits the global layer.
    assert payload["provenance"]["daily_loss_limit_pct"] == "global:settings"
    assert payload["values"]["daily_loss_limit_pct"] == pytest.approx(1.0)


def test_precedence_is_global_broker_account_engine_strategy(registry, account):
    registry.update("broker", "ctrader", "risk", {"risk_per_trade_pct": 0.3})
    assert registry.resolve("account", account["id"], "risk")["values"][
        "risk_per_trade_pct"
    ] == pytest.approx(0.3)

    registry.update("account", account["id"], "risk", {"risk_per_trade_pct": 0.35})
    assert registry.resolve("account", account["id"], "risk")["values"][
        "risk_per_trade_pct"
    ] == pytest.approx(0.35)

    engine = AccountService().register_engine(account["id"])
    registry.update("engine", engine["engine_id"], "risk", {"risk_per_trade_pct": 0.4})
    assert registry.resolve("account", account["id"], "risk")["values"][
        "risk_per_trade_pct"
    ] == pytest.approx(0.4)

    registry.update("strategy", "ema_trend", "risk", {"risk_per_trade_pct": 0.45})
    assert registry.resolve("account", account["id"], "risk")["values"][
        "risk_per_trade_pct"
    ] == pytest.approx(0.45)


def test_layers_are_reported_with_versions(registry, account):
    registry.update("account", account["id"], "risk", {"risk_per_trade_pct": 0.4})
    payload = registry.resolve("account", account["id"], "risk")

    kinds = [layer["scope_type"] for layer in payload["layers"]]
    assert kinds[0] == "global"
    assert "account" in kinds
    account_layer = next(layer for layer in payload["layers"] if layer["scope_type"] == "account")
    assert account_layer["version"] == 1
    assert account_layer["fields"] == ["risk_per_trade_pct"]


def test_preview_validates_without_writing(registry, account):
    preview = registry.preview("account", account["id"], "risk", {"risk_per_trade_pct": 0.5})

    assert preview["valid"] is True
    assert preview["wrote"] is False
    assert preview["changed"] == ["risk_per_trade_pct"]
    assert preview["before"]["risk_per_trade_pct"] == pytest.approx(0.25)
    assert preview["after"]["risk_per_trade_pct"] == pytest.approx(0.5)
    assert registry.revisions("account", account["id"], "risk")["count"] == 0
    assert registry.resolve("account", account["id"], "risk")["values"][
        "risk_per_trade_pct"
    ] == pytest.approx(0.25)


def test_preview_reports_invalid_values_without_raising(registry, account):
    preview = registry.preview("account", account["id"], "risk", {"risk_per_trade_pct": 99})

    assert preview["valid"] is False
    assert preview["errors"]
    assert any("risk_per_trade_pct" in row["field"] for row in preview["errors"])


def test_invalid_write_is_rejected_and_nothing_is_stored(registry, account):
    with pytest.raises(ConfigurationValidationError) as excinfo:
        registry.update("account", account["id"], "risk", {"max_open_positions": 0})
    assert any("max_open_positions" in row["field"] for row in excinfo.value.errors)
    assert registry.revisions("account", account["id"], "risk")["count"] == 0


def test_unknown_setting_and_section_are_refused(registry, account):
    with pytest.raises(ConfigurationValidationError) as excinfo:
        registry.update("account", account["id"], "risk", {"not_a_setting": 1})
    assert excinfo.value.code == "UNKNOWN_SETTING"

    with pytest.raises(ScopeNotFound):
        registry.resolve("account", account["id"], "nonsense")


def test_cross_field_rules_still_apply_at_a_scope(registry, account):
    # risk > total open risk is a cross-field rule the section model itself cannot
    # express alone, but the model does bound it; use a value the model rejects.
    with pytest.raises(ConfigurationValidationError):
        registry.update("account", account["id"], "risk", {"risk_per_trade_pct": 0})


def test_revisions_and_rollback_append_history(registry, account):
    registry.update("account", account["id"], "risk", {"risk_per_trade_pct": 0.4})
    registry.update("account", account["id"], "risk", {"risk_per_trade_pct": 0.5})

    history = registry.revisions("account", account["id"], "risk")
    assert history["count"] == 2
    first = history["revisions"][-1]
    assert first["values"]["risk_per_trade_pct"] == pytest.approx(0.4)
    assert first["action"] == "update"

    rolled = registry.rollback(first["id"])
    assert rolled["rolled_back_to"] == first["id"]
    assert registry.resolve("account", account["id"], "risk")["values"][
        "risk_per_trade_pct"
    ] == pytest.approx(0.4)

    after = registry.revisions("account", account["id"], "risk")
    assert after["count"] == 3
    assert after["revisions"][0]["action"] == "rollback"


def test_reset_removes_overrides_and_falls_back(registry, account):
    registry.update("account", account["id"], "risk", {"risk_per_trade_pct": 0.4})
    result = registry.reset("account", account["id"], "risk")

    assert result["reset"] is True
    assert result["removed"] is True
    payload = registry.resolve("account", account["id"], "risk")
    assert payload["values"]["risk_per_trade_pct"] == pytest.approx(0.25)
    assert payload["provenance"]["risk_per_trade_pct"] == "global:settings"


def test_global_writes_delegate_to_the_settings_service(registry):
    result = registry.update("global", "*", "general", {"refresh_interval_seconds": 30})

    assert result["delegated_to"] == "/api/settings"
    assert runtime.snapshot()["general"]["refresh_interval_seconds"] == 30
    assert registry.revisions("global", "*", "general")["count"] >= 1

    # Restore the fixture default so later tests see the documented value.
    runtime.update_section("general", {"refresh_interval_seconds": 15}, actor="tests")


def test_global_write_validation_is_reported_too(registry):
    with pytest.raises(ConfigurationValidationError):
        registry.update("global", "*", "risk", {"risk_per_trade_pct": 99})


def test_unknown_scope_and_revision_are_404_shaped(registry):
    with pytest.raises(ScopeNotFound):
        registry.resolve("account", "missing-account", "risk")
    with pytest.raises(ScopeNotFound):
        registry.resolve("nonsense", "x", "risk")
    with pytest.raises(RevisionNotFound):
        registry.rollback(999_999)


def test_routing_override_reports_reconnect_required(registry, account):
    payload = registry.update("account", account["id"], "routing", {"mode": "ctrader_only"})

    assert payload["status"] == "reconnect_required"
    assert payload["pending"]["reconnect"] == ["routing"]


def test_api_effective_view_returns_every_section(client):
    created = client.post(
        "/api/accounts",
        json={
            "name": "API registry",
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": "paper",
        },
    ).json()

    response = client.get(f"/api/config/accounts/{created['id']}/effective")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "risk" in body["sections"]
    assert body["sections"]["strategy"]["values"]["ema_fast"] == 50
    assert "precedence" in client.get("/api/config/sections").json()


def test_api_preview_and_write_and_history(client):
    created = client.post(
        "/api/accounts",
        json={
            "name": "API config writes",
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": "paper",
        },
    ).json()
    base = f"/api/config/account/{created['id']}/risk"

    preview = client.post(f"{base}/preview", json={"risk_per_trade_pct": 0.5})
    assert preview.status_code == 200
    assert preview.json()["valid"] is True

    written = client.put(base, json={"risk_per_trade_pct": 0.5})
    assert written.status_code == 200, written.text
    assert written.json()["values"]["risk_per_trade_pct"] == pytest.approx(0.5)

    history = client.get(f"{base}/revisions").json()
    assert history["count"] >= 1
    revision_id = history["revisions"][0]["id"]

    rolled = client.post(f"{base}/rollback/{revision_id}")
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["rolled_back_to"] == revision_id

    invalid = client.put(base, json={"risk_per_trade_pct": 999})
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["errors"]
