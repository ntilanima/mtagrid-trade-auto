"""MT5 connection manager: states, fail-closed verification, backoff, heartbeat.

No terminal, no gateway and no socket is involved: every test drives a fake
client, which is the point — the safety behaviour must be provable without a
broker.
"""

from __future__ import annotations

import pytest

from app.broker.mt5_connection import (
    MT5ConnectionManager,
    MT5ConnectionState,
    MT5EnvironmentRefused,
    verify_demo_environment,
)
from app.config import Settings


class FakeError(RuntimeError):
    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class FakeClient:
    """A gateway stand-in that records every call it receives."""

    def __init__(
        self,
        *,
        account: dict | None = None,
        fail_start: Exception | None = None,
        fail_times: int = 0,
        status_account: dict | None = None,
    ) -> None:
        self.started: dict[str, dict] = {}
        self.stopped: list[str] = []
        self._account = account if account is not None else demo_account()
        self._status = status_account if status_account is not None else self._account
        self._fail_start = fail_start
        self._fail_times = fail_times
        self.attempts = 0

    def start_session(self, account_id: str, **kwargs) -> dict:  # noqa: ANN003
        self.attempts += 1
        if self._fail_start is not None and self.attempts <= max(1, self._fail_times):
            raise self._fail_start
        self.started[account_id] = kwargs
        return {"ok": True}

    def account(self, account_id: str) -> dict:
        return dict(self._account)

    def status(self, account_id: str) -> dict:
        return dict(self._status)

    def stop_session(self, account_id: str) -> dict:
        self.stopped.append(account_id)
        return {"ok": True}


def demo_account(**overrides) -> dict:  # noqa: ANN003
    payload = {
        "login": "52012345",
        "server": "EGM Securities-Demo",
        "currency": "USD",
        "balance": 10000.0,
        "equity": 10050.0,
        "is_demo": True,
    }
    payload.update(overrides)
    return payload


def make_config(**overrides) -> Settings:
    values = {
        "mt5_enabled": True,
        "mt5_environment": "demo",
        "mt5_live_trading_enabled": False,
        "mt5_simulated": False,
        "mt5_reconnect_enabled": True,
        "mt5_heartbeat_interval": 1.0,
    }
    values.update(overrides)
    return Settings(**values)


def make_manager(client: FakeClient, **overrides) -> MT5ConnectionManager:
    sleeps: list[float] = []
    manager = MT5ConnectionManager(
        make_config(**overrides),
        client_factory=lambda: client,
        sleep=sleeps.append,
        clock=lambda: 0.0,
    )
    manager.sleeps = sleeps  # type: ignore[attr-defined]
    return manager


# --- the verification matrix ------------------------------------------------
@pytest.mark.parametrize(
    "payload,verified",
    [
        ({"is_demo": True}, True),
        ({"is_demo": "true"}, True),
        ({"environment": "demo"}, True),
        ({"is_demo": 1}, True),
        ({"is_demo": False}, False),
        ({"is_demo": "false"}, False),
        ({"environment": "live"}, False),
        ({}, False),
        ({"is_demo": None}, False),
        ({"is_demo": "maybe"}, False),
    ],
)
def test_environment_verification_is_explicit(payload, verified):
    assert verify_demo_environment(payload)[0] is verified


def test_a_missing_environment_is_never_assumed_demo():
    """The login alone must not be able to make an account look like a demo."""

    verified, reason = verify_demo_environment({"login": "52012345", "balance": 10})
    assert verified is False
    assert "does not say" in reason


# --- the gates --------------------------------------------------------------
def test_the_connector_is_off_until_it_is_switched_on():
    manager = MT5ConnectionManager(make_config(mt5_enabled=False))
    assert "MT5_ENABLED" in manager.refusal()
    with pytest.raises(MT5EnvironmentRefused):
        manager.connect("acc-1")


def test_an_unset_environment_refuses_the_session():
    manager = MT5ConnectionManager(make_config(mt5_environment="unset"))
    assert "explicitly 'demo'" in manager.refusal()
    with pytest.raises(MT5EnvironmentRefused):
        manager.require_permitted()


def test_a_live_environment_refuses_the_session():
    manager = MT5ConnectionManager(make_config(mt5_environment="live"))
    with pytest.raises(MT5EnvironmentRefused):
        manager.require_permitted()


def test_the_ten_states_are_the_documented_ones():
    assert MT5ConnectionState.ALL == (
        "DISCONNECTED",
        "CONNECTING",
        "CONNECTED",
        "AUTHENTICATION_FAILED",
        "BROKER_UNAVAILABLE",
        "TERMINAL_UNAVAILABLE",
        "ACCOUNT_UNVERIFIED",
        "DEMO_VERIFIED",
        # AM-2 added the live counterpart rather than reusing DEMO_VERIFIED
        # for a real-money link.
        "LIVE_VERIFIED",
        "ERROR",
    )
    assert MT5ConnectionState.VERIFIED_STATES == ("DEMO_VERIFIED", "LIVE_VERIFIED")


# --- connecting -------------------------------------------------------------
def test_a_verified_demo_session_reaches_demo_verified():
    client = FakeClient()
    manager = make_manager(client)

    payload = manager.connect("acc-1", credentials={"login": "52012345"})

    assert payload["is_demo"] is True
    link = manager.link("acc-1")
    assert link.state == MT5ConnectionState.DEMO_VERIFIED
    assert link.verified_demo is True
    assert link.server == "EGM Securities-Demo"
    # The login is masked in everything a caller or a log could see.
    assert link.login_masked == "****2345"
    assert "52012345" not in str(link.to_dict())
    assert client.started["acc-1"]["environment"] == "demo"
    assert manager.is_connected("acc-1") is True


def test_an_unverified_account_is_refused_and_its_session_is_closed():
    client = FakeClient(account={"login": "52012345", "balance": 10.0})
    manager = make_manager(client)

    with pytest.raises(MT5EnvironmentRefused) as excinfo:
        manager.connect("acc-1")

    assert manager.link("acc-1").state == MT5ConnectionState.ACCOUNT_UNVERIFIED
    assert manager.link("acc-1").verified_demo is False
    assert "MT5_ENVIRONMENT_REFUSED" in str(excinfo.value.code)
    # The half-open session is torn down rather than left running.
    assert client.stopped == ["acc-1"]
    assert manager.is_connected("acc-1") is False


def test_a_live_account_is_refused():
    client = FakeClient(account=demo_account(is_demo=False))
    manager = make_manager(client)

    with pytest.raises(MT5EnvironmentRefused):
        manager.connect("acc-1")

    assert manager.link("acc-1").verified_demo is False
    assert client.stopped == ["acc-1"]


def test_a_bad_login_is_classified_as_an_authentication_failure():
    client = FakeClient(fail_start=FakeError("invalid account", code="UNAUTHORIZED"))
    manager = make_manager(client)

    with pytest.raises(Exception):
        manager.connect("acc-1")

    assert manager.link("acc-1").state == MT5ConnectionState.AUTHENTICATION_FAILED
    assert manager.link("acc-1").failures == 1


def test_a_missing_terminal_is_classified_as_terminal_unavailable():
    client = FakeClient(
        fail_start=FakeError("terminal not running", code="TERMINAL_UNAVAILABLE")
    )
    manager = make_manager(client)

    with pytest.raises(Exception):
        manager.connect("acc-1")

    assert manager.link("acc-1").state == MT5ConnectionState.TERMINAL_UNAVAILABLE


# --- retries and backoff ----------------------------------------------------
def test_a_transient_failure_is_retried_and_then_succeeds():
    client = FakeClient(
        fail_start=FakeError("gateway unreachable", code="GATEWAY_UNREACHABLE"),
        fail_times=1,
    )
    manager = make_manager(client)

    manager.connect("acc-1", retries=2)

    assert client.attempts == 2
    assert manager.link("acc-1").state == MT5ConnectionState.DEMO_VERIFIED
    assert manager.link("acc-1").attempts == 2
    assert manager.sleeps == [2.0]


def test_retries_are_bounded_and_reported_when_exhausted():
    client = FakeClient(
        fail_start=FakeError("gateway unreachable", code="GATEWAY_UNREACHABLE"),
        fail_times=99,
    )
    manager = make_manager(client)

    with pytest.raises(Exception):
        manager.connect("acc-1", retries=3)

    link = manager.link("acc-1")
    assert link.state == MT5ConnectionState.BROKER_UNAVAILABLE
    assert link.failures == 3
    assert manager.sleeps == [2.0, 4.0]
    assert link.next_retry_at is not None
    assert link.to_dict()["next_retry_in_seconds"] is not None


# --- heartbeat, disconnect, reads -------------------------------------------
def test_a_heartbeat_confirms_the_demo_environment():
    client = FakeClient()
    manager = make_manager(client)
    manager.connect("acc-1")

    link = manager.heartbeat("acc-1")

    assert link["state"] == MT5ConnectionState.DEMO_VERIFIED
    assert link["heartbeats"] == 1
    assert link["last_heartbeat_at"] is not None


def test_a_heartbeat_demotes_an_account_that_stops_proving_it_is_demo():
    client = FakeClient()
    manager = make_manager(client)
    manager.connect("acc-1")
    # The gateway starts answering without the demo flag: the account is no
    # longer verified, so it must not stay in DEMO_VERIFIED.
    client._status = {"login": "52012345", "balance": 1.0}

    link = manager.heartbeat("acc-1")

    assert link["state"] == MT5ConnectionState.ACCOUNT_UNVERIFIED
    assert link["verified_demo"] is False


def test_a_heartbeat_failure_never_raises():
    class Broken(FakeClient):
        def status(self, account_id: str) -> dict:
            raise FakeError("socket closed", code="TERMINAL_UNAVAILABLE")

    manager = make_manager(Broken())
    manager.connect("acc-1")

    link = manager.heartbeat("acc-1")

    assert link["state"] == MT5ConnectionState.TERMINAL_UNAVAILABLE
    assert link["failures"] == 1


def test_disconnect_closes_the_session_and_clears_verification():
    client = FakeClient()
    manager = make_manager(client)
    manager.connect("acc-1")

    link = manager.disconnect("acc-1")

    assert link["state"] == MT5ConnectionState.DISCONNECTED
    assert link["verified_demo"] is False
    assert client.stopped == ["acc-1"]
    assert manager.is_connected("acc-1") is False


def test_reads_are_refused_without_a_verified_session():
    manager = make_manager(FakeClient())

    with pytest.raises(MT5EnvironmentRefused):
        manager.client_for("acc-1")


def test_reads_use_the_verified_session_once_it_is_open():
    client = FakeClient()
    manager = make_manager(client)
    manager.connect("acc-1")

    assert manager.client_for("acc-1") is client


def test_reset_closes_everything():
    client = FakeClient()
    manager = make_manager(client)
    manager.connect("acc-1")
    manager.connect("acc-2")

    manager.reset()

    assert sorted(client.stopped) == ["acc-1", "acc-2"]
    assert manager.links() == []



def test_reconnect_can_be_switched_off():
    client = FakeClient(fail_start=FakeError("boom"), fail_times=99)
    manager = make_manager(client, mt5_reconnect_enabled=False)

    with pytest.raises(Exception):
        manager.connect("acc-1", retries=3)

    assert client.attempts == 1
    assert manager.sleeps == []


def test_backoff_doubles_and_caps():
    manager = MT5ConnectionManager(make_config())
    assert [manager.backoff(n) for n in (1, 2, 3)] == [2.0, 4.0, 8.0]
    assert manager.backoff(20) == manager.BACKOFF_MAX_SECONDS

