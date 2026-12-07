"""Per-account execution adapters stay inside the existing safety envelope."""

from __future__ import annotations

import pytest

from app.broker.ctrader_account_execution import (
    AccountExecutionRefused,
    build_account_execution_adapter,
    overlay_for_account,
)
from app.broker.errors import BrokerNotConfigured, LiveTradingRefused
from app.config import Settings

ACCOUNT_ID = 987654
CREDS = {
    "client_id": "account-client-id",
    "client_secret": "account-client-secret",
    "access_token": "account-access-token",
    "refresh_token": "account-refresh-token",
    "account_id": str(ACCOUNT_ID),
}


def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        execution_layer_enabled=True,
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_execution_simulated=True,
        ctrader_is_demo=True,
        ctrader_host="demo.ctraderapi.com",
        ctrader_client_id="deployment-client",
        ctrader_client_secret="deployment-secret",
        ctrader_access_token="deployment-token",
        ctrader_account_id="111",
        ctrader_symbol_ids="EURUSD=1",
    )
    values.update(overrides)
    return Settings(**values)


def account(**overrides) -> dict:
    values = {
        "id": "account-uuid",
        "name": "Demo",
        "broker": "ctrader",
        "environment": "demo",
        "execution_mode": "demo",
    }
    values.update(overrides)
    return values


def test_overlay_carries_the_account_identity_not_the_deployment_one():
    overlay = overlay_for_account(
        account(), CREDS, config=config(), symbols={"EURUSD": 1, "GBPUSD": 2}
    )

    assert overlay.ctrader_account_id == str(ACCOUNT_ID)
    assert overlay.ctrader_access_token.get_secret_value() == "account-access-token"
    assert overlay.ctrader_client_id == "account-client-id"
    assert overlay.ctrader_client_secret.get_secret_value() == "account-client-secret"
    assert overlay.ctrader_host == "demo.ctraderapi.com"
    assert overlay.ctrader_symbol_ids == "EURUSD=1,GBPUSD=2"
    # The process settings are untouched.
    from app.config import settings as deployment

    assert deployment.ctrader_account_id != str(ACCOUNT_ID)


def test_overlay_refuses_a_live_account_before_touching_credentials():
    with pytest.raises(AccountExecutionRefused) as excinfo:
        overlay_for_account(account(environment="live"), CREDS, config=config())
    assert excinfo.value.code == "LIVE_ACCOUNT_LOCKED"
    assert isinstance(excinfo.value, LiveTradingRefused)


def test_overlay_requires_a_numeric_account_id_and_an_access_token():
    with pytest.raises(BrokerNotConfigured):
        overlay_for_account(account(), {**CREDS, "account_id": "abc"}, config=config())
    with pytest.raises(BrokerNotConfigured):
        overlay_for_account(account(), {**CREDS, "access_token": ""}, config=config())


def test_building_an_adapter_still_requires_the_execution_approval():
    # The Settings validators refuse an impossible combination at construction,
    # so the gate is exercised on an otherwise valid deployment configuration.
    disabled = config()
    disabled.ctrader_execution_enabled = False
    with pytest.raises(BrokerNotConfigured):
        build_account_execution_adapter(account(), CREDS, config=disabled)

    unapproved = config()
    unapproved.ctrader_api_approved = False
    with pytest.raises(BrokerNotConfigured):
        build_account_execution_adapter(account(), CREDS, config=unapproved)


def test_a_simulated_adapter_belongs_to_the_requested_account():
    adapter = build_account_execution_adapter(
        account(), CREDS, config=config(), symbols={"EURUSD": 1}
    )
    info = adapter.connect()
    try:
        assert info.environment.value == "demo"
        assert info.masked_account == f"****{str(ACCOUNT_ID)[-4:]}"
        assert info.currency
        assert adapter.instruments()
    finally:
        adapter.disconnect()


def test_two_accounts_get_independent_adapters():
    first = build_account_execution_adapter(
        account(id="a", name="A"),
        {**CREDS, "account_id": "222001"},
        config=config(),
        symbols={"EURUSD": 1},
    )
    second = build_account_execution_adapter(
        account(id="b", name="B"),
        {**CREDS, "account_id": "333002"},
        config=config(),
        symbols={"EURUSD": 1},
    )
    first_info = first.connect()
    second_info = second.connect()
    try:
        assert first_info.masked_account != second_info.masked_account
        assert first_info.masked_account.endswith("2001")
        assert second_info.masked_account.endswith("3002")
    finally:
        first.disconnect()
        second.disconnect()


# --- readiness ----------------------------------------------------------


def test_readiness_names_every_gate_and_is_ready_when_all_pass():
    from app.broker.ctrader_account_execution import execution_readiness

    result = execution_readiness(
        account(), CREDS, config=config(), symbols={"EURUSD": 1}
    )

    assert result["ready"] is True
    gates = {row["gate"]: row for row in result["gates"]}
    assert set(gates) == {
        "environment",
        "engine_wiring",
        "credentials",
        "execution_layer",
        "ctrader_execution",
        "api_approval",
        "symbol_map",
    }
    assert all(row["ok"] for row in result["gates"])
    assert result["simulated"] is True
    assert "not an order" in result["note"].lower()


def test_readiness_reports_each_missing_gate():
    from app.broker.ctrader_account_execution import execution_readiness

    live = execution_readiness(account(environment="live"), CREDS, config=config())
    assert live["ready"] is False
    assert {row["gate"] for row in live["gates"] if not row["ok"]} >= {"environment"}

    no_creds = execution_readiness(account(), {}, config=config())
    assert no_creds["ready"] is False
    assert {row["gate"] for row in no_creds["gates"] if not row["ok"]} >= {"credentials"}

    disabled = config()
    disabled.execution_layer_enabled = False
    blocked = execution_readiness(account(), CREDS, config=disabled, symbols={"EURUSD": 1})
    assert blocked["ready"] is False
    assert "EXECUTION_LAYER_ENABLED" in next(
        row["detail"] for row in blocked["gates"] if row["gate"] == "execution_layer"
    )

    no_symbols = execution_readiness(account(), CREDS, config=config())
    assert no_symbols["ready"] is False
    assert {row["gate"] for row in no_symbols["gates"] if not row["ok"]} == {"symbol_map"}


def test_readiness_never_contains_a_credential_value():
    from app.broker.ctrader_account_execution import execution_readiness

    result = execution_readiness(account(), CREDS, config=config(), symbols={"EURUSD": 1})
    text = str(result)
    assert "account-access-token" not in text
    assert "account-client-secret" not in text


def test_api_readiness_is_gate_by_gate_and_secret_free(clean_db, client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "ctrader_execution_enabled", True)
    monkeypatch.setattr(settings, "ctrader_api_approved", True)

    created = client.post(
        "/api/accounts",
        json={
            "name": "Readiness",
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "demo",
        },
    ).json()
    client.put(
        f"/api/accounts/{created['id']}/credentials",
        json={
            "credentials": {
                "client_id": "readiness-client-id",
                "client_secret": "readiness-secret-value",
                "access_token": "readiness-access-value",
                "account_id": "998877",
            }
        },
    )

    response = client.get(f"/api/accounts/{created['id']}/readiness")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "readiness-access-value" not in response.text
    assert "readiness-secret-value" not in response.text
    # The symbol map is genuinely unknown until discovery runs, so the honest
    # answer is "not ready yet" with that gate named. The account is a *demo*
    # cTrader account, which is the case this broker report is about: a paper-mode
    # account now answers its own ledger question instead (see
    # ``test_a_paper_account_gets_the_ledger_answer_not_the_broker_one`` below).
    assert body["ready"] is False
    assert {row["gate"] for row in body["gates"] if not row["ok"]} == {"symbol_map"}
    wiring = next(row for row in body["gates"] if row["gate"] == "engine_wiring")
    assert wiring["ok"] is True
    assert "demo" in wiring["detail"]


def test_a_paper_account_gets_the_ledger_answer_not_the_broker_one(
    clean_db, client, monkeypatch
):
    """The endpoint answers the question the account actually asks.

    A paper account is executable — on its own ledger. Handing it to the broker
    reports made a ready account read ``engine_wiring: false``, which is the same
    confusion as showing a deployment transport as a registered account.
    """

    created = client.post(
        "/api/accounts",
        json={
            "name": "Readiness paper",
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "paper",
            "symbols": ["EURUSD"],
            "timeframes": ["H1"],
        },
    ).json()

    body = client.get(f"/api/accounts/{created['id']}/readiness").json()

    assert body["broker"] == "paper"
    assert body["simulated"] is True
    assert body["reaches_broker"] is False
    assert body["ready"] is True
    gates = {row["gate"]: row for row in body["gates"]}
    assert gates["broker"]["ok"] is True
    assert "not required" in gates["broker"]["detail"]


def test_api_readiness_for_mt5_names_the_gateway(clean_db, client, monkeypatch):
    from app.config import settings

    # Pin the gateway configuration so a developer's .env cannot change what the
    # test asserts.
    monkeypatch.setattr(settings, "mt5_bridge_url", "")
    monkeypatch.setattr(settings, "mt5_bridge_token", type(settings.mt5_bridge_token)(""))
    created = client.post(
        "/api/accounts",
        json={"name": "MT5 readiness", "broker": "mt5", "environment": "demo"},
    ).json()

    body = client.get(f"/api/accounts/{created['id']}/readiness").json()
    assert body["broker"] == "mt5"
    assert body["ready"] is False
    gates = {row["gate"]: row for row in body["gates"]}
    assert gates["environment"]["ok"] is True
    assert gates["gateway"]["ok"] is False
    assert "MT5_BRIDGE_URL" in gates["gateway"]["detail"]
    assert gates["credentials"]["ok"] is False


def test_api_session_health_uses_the_account_session(clean_db, client, monkeypatch):
    from app.accounts import session_service

    class FakeSession:
        def __init__(self, credentials, **kwargs):
            self.credentials = credentials

        def health(self):
            return {
                "broker": "ctrader",
                "account": "****8877",
                "environment": "demo",
                "connected": False,
                "authenticated": False,
                "order_capable": False,
                "requests_sent": 0,
                "allowed_request_types": [2100, 2102],
            }

        def close(self):
            return None

    monkeypatch.setattr(session_service, "CTraderAccountSession", FakeSession)
    created = client.post(
        "/api/accounts",
        json={
            "name": "Session health",
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "paper",
        },
    ).json()
    client.put(
        f"/api/accounts/{created['id']}/credentials",
        json={
            "credentials": {
                "client_id": "health-client-id",
                "client_secret": "health-secret-value",
                "access_token": "health-access-value",
                "account_id": "998877",
            }
        },
    )

    response = client.get(f"/api/accounts/{created['id']}/session")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["order_capable"] is False
    assert body["environment"] == "demo"
    assert "health-access-value" not in response.text
    assert "health-secret-value" not in response.text
