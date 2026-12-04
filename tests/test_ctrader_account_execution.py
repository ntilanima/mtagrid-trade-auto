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
    values = {"id": "account-uuid", "name": "Demo", "broker": "ctrader", "environment": "demo"}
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
