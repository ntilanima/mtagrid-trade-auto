"""The registry is the only source of broker sessions.

Every account must be registered (CONSTITUTION Article 2.6): the Automated
Trading console used to build an adapter from ``CTRADER_ACCOUNT_ID`` in ``.env``
and show a funded demo account the operator had never added, which is exactly the
class of bug these tests exist to prevent.  They use a fake service so the
resolution rules are provable without a database, and they never open a socket.
"""

from __future__ import annotations

import pytest

from app.accounts import AccountError
from app.config import Settings
from app.execution.account_sessions import (
    AccountAmbiguous,
    AccountBrokerMismatch,
    AccountNotExecutable,
    AccountNotRegistered,
    build_registered_adapters,
    executability,
    registry_report,
    resolve,
    routed_brokers,
)


def account(
    *,
    account_id: str = "a1",
    name: str = "Demo one",
    broker: str = "ctrader",
    environment: str = "demo",
    status: str = "verified",
    execution_mode: str = "demo",
    creds: bool = True,
    is_enabled: bool = True,
) -> dict:
    return {
        "id": account_id,
        "name": name,
        "broker": broker,
        "environment": environment,
        "account": "****6696",
        "status": status,
        "execution_mode": execution_mode,
        "is_enabled": is_enabled,
        "live_trading_authorised": False,
        "credentials": {"present": creds, "fields": ["access_token"] if creds else []},
        "engine": None,
    }


class FakeService:
    """The two registry reads a session resolver is allowed to make."""

    def __init__(self, accounts: list[dict], credentials: dict | None = None, *, fail=False):
        self.accounts = accounts
        self.credentials = credentials or {
            row["id"]: {"access_token": "session-token", "account_id": "99000123"}
            for row in accounts
        }
        self.fail = fail

    def list_accounts(self) -> list[dict]:
        if self.fail:
            raise AccountError("database unavailable")
        return [dict(row) for row in self.accounts]

    def get_credentials(self, account_id: str) -> dict[str, str]:
        return dict(self.credentials.get(account_id, {}))


def config(**overrides) -> Settings:
    values = {
        "execution_layer_enabled": True,
        "execution_environment": "demo",
        "broker_routing": "ctrader_only",
        "ctrader_execution_enabled": True,
        "ctrader_api_approved": True,
        "ctrader_is_demo": True,
        "ctrader_execution_simulated": True,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_routed_brokers_follow_the_routing():
    assert routed_brokers(config(broker_routing="mt5_only")) == ["mt5"]
    assert routed_brokers(config(broker_routing="ctrader_only")) == ["ctrader"]
    assert routed_brokers(config(broker_routing="hybrid")) == ["mt5", "ctrader"]


def test_a_registered_account_is_the_session():
    service = FakeService([account()])

    session = resolve("ctrader", config=config(), service=service)

    assert session.account_id == "a1"
    assert session.broker == "ctrader"
    assert session.environment == "demo"
    assert session.credentials["access_token"] == "session-token"


def test_the_identity_payload_carries_no_secret():
    service = FakeService([account()])

    described = resolve("ctrader", config=config(), service=service).describe()

    assert described["source"] == "registry"
    assert described["account_id"] == "a1"
    assert described["account"] == "****6696"
    assert "session-token" not in str(described)
    assert "99000123" not in str(described)


def test_no_registered_account_refuses_and_says_how_to_fix_it():
    with pytest.raises(AccountNotRegistered) as raised:
        resolve("ctrader", config=config(), service=FakeService([]))

    assert raised.value.code == "ACCOUNT_NOT_REGISTERED"
    assert "Account registry" in str(raised.value)
    assert "CTRADER_ACCOUNT_ID" in str(raised.value)


def test_a_retired_account_is_not_a_session():
    retired = account(status="deleted")

    with pytest.raises(AccountNotRegistered) as raised:
        resolve("ctrader", config=config(), service=FakeService([retired]))

    assert "retired" in str(raised.value)


def test_a_disabled_account_named_explicitly_is_not_executable():
    with pytest.raises(AccountNotExecutable) as raised:
        resolve(
            "ctrader",
            account_id="a1",
            config=config(),
            service=FakeService([account(status="disabled")]),
        )

    assert "disabled" in str(raised.value)


def test_a_paper_account_is_not_a_broker_session():
    paper = account(execution_mode="paper")

    assert executability(paper) == "EXECUTION_MODE_PAPER"
    with pytest.raises(AccountNotRegistered):
        resolve("ctrader", config=config(), service=FakeService([paper]))
    with pytest.raises(AccountNotExecutable):
        resolve(
            "ctrader", account_id="a1", config=config(), service=FakeService([paper])
        )


def test_a_disabled_account_is_not_a_session():
    assert executability(account(is_enabled=False)) == "ACCOUNT_DISABLED"


def test_missing_credentials_are_reported_as_such():
    assert executability(account(creds=False)) == "CREDENTIALS_MISSING"

    with pytest.raises(AccountNotRegistered) as raised:
        resolve("ctrader", config=config(), service=FakeService([account(creds=False)]))

    assert "credentials missing" in str(raised.value)


def test_two_eligible_accounts_are_ambiguous_until_one_is_named():
    rows = [
        account(account_id="a1", name="Demo one"),
        account(account_id="a2", name="Demo two"),
    ]
    service = FakeService(rows)

    with pytest.raises(AccountAmbiguous) as raised:
        resolve("ctrader", config=config(), service=service)

    assert raised.value.code == "ACCOUNT_AMBIGUOUS"
    assert "Demo one" in str(raised.value) and "Demo two" in str(raised.value)

    chosen = resolve("ctrader", account_id="a2", config=config(), service=service)
    assert chosen.account_id == "a2"


def test_naming_an_account_of_the_other_broker_is_refused():
    service = FakeService([account(account_id="m1", broker="mt5", name="MT5 demo")])

    with pytest.raises(AccountBrokerMismatch) as raised:
        resolve("ctrader", account_id="m1", config=config(), service=service)

    assert raised.value.code == "ACCOUNT_BROKER_MISMATCH"


def test_an_unknown_broker_is_refused():
    from app.broker.errors import BrokerError

    with pytest.raises(BrokerError) as raised:
        resolve("ig", config=config(), service=FakeService([]))

    assert raised.value.code == "UNKNOWN_BROKER"


def test_the_report_names_every_obstacle_and_the_eligible_accounts():
    rows = [
        account(account_id="a1", name="Ready demo"),
        account(account_id="a2", name="Paper one", execution_mode="paper"),
        account(account_id="m1", name="MT5 demo", broker="mt5"),
    ]

    report = registry_report(
        config=config(broker_routing="hybrid"), service=FakeService(rows)
    )

    assert report["source"] == "trading_accounts"
    assert report["available"] is True
    assert report["brokers"]["ctrader"]["eligible"] == ["a1"]
    assert report["brokers"]["mt5"]["eligible"] == ["m1"]
    by_id = {row["account_id"]: row for row in report["accounts"]}
    assert by_id["a2"]["reason"] == "EXECUTION_MODE_PAPER"
    assert by_id["a2"]["eligible"] is False


def test_the_report_fails_closed_when_the_registry_cannot_be_read():
    report = registry_report(config=config(), service=FakeService([], fail=True))

    assert report["available"] is False
    assert report["reason"] == "ACCOUNT_REGISTRY_UNAVAILABLE"
    assert report["accounts"] == []


def test_no_registered_account_builds_no_adapter():
    adapters, provenance = build_registered_adapters(config(), service=FakeService([]))

    assert adapters == {}
    assert provenance == {}


def test_an_mt5_account_without_a_bridge_is_not_eligible():
    """Stored credentials are not a connection; eligibility must say so."""

    config = Settings(
        _env_file=None,
        mt5_enabled=True,
        mt5_simulated=False,
        mt5_bridge_url="",
        mt5_bridge_token="",
    )
    row = account(broker="mt5", name="MT5 demo")

    assert executability(row, config) == "BROKER_NOT_CONFIGURED"
