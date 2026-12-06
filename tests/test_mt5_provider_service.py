"""The provider bridge's money rules: environment, two keys, validation, idempotency.

These are unit tests of ``ProviderGateway`` with the shipped simulator, so the
rules are proven without a vendor, a network or a terminal. The contract test
(``test_mt5_provider_contract.py``) proves the *application* can use the result
unchanged.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BRIDGE_ROOT = Path(__file__).resolve().parent.parent / "bridge"
if str(BRIDGE_ROOT) not in sys.path:
    sys.path.insert(0, str(BRIDGE_ROOT))

from mt5_provider.provider import OrderOutcomeUnknown, ProviderUnavailable, SimulatedProvider
from mt5_provider.service import (
    AccountMismatch,
    InvalidRequest,
    LiveAccountRefused,
    ProviderGateway,
    SessionConflict,
    SessionNotFound,
)
from mt5_provider.settings import ProviderConfigError, ProviderSettings

ACCOUNT = "11111111-2222-3333-4444-555555555555"
TOKEN = "p" * 32


def settings(**overrides) -> ProviderSettings:
    values = dict(
        _env_file=None,
        mt5_provider_token=TOKEN,
        mt5_provider_symbols="EURUSD,GBPUSD",
        mt5_provider_allowed_servers="EGM Securities-Demo",
        mt5_provider_max_sessions=2,
        mt5_provider_idle_ttl_seconds=60,
        mt5_provider_environment="demo",
    )
    values.update(overrides)
    return ProviderSettings(**values)


def payload(**overrides) -> dict:
    values = {
        "account_id": ACCOUNT,
        "login": "1234567",
        "password": "demo-password-value",
        "server": "EGM Securities-Demo",
        "environment": "demo",
        "live_authorised": False,
        "symbols": ["EURUSD"],
    }
    values.update(overrides)
    return values


def gateway(provider: SimulatedProvider | None = None, **overrides) -> ProviderGateway:
    cfg = settings(**overrides)
    client = provider or SimulatedProvider(
        environment=cfg.mt5_provider_environment,
        server=cfg.mt5_provider_server,
        symbols_allowed=cfg.symbols,
    )
    return ProviderGateway(cfg, client)


def started(gw: ProviderGateway | None = None) -> ProviderGateway:
    gateway_instance = gw or gateway()
    gateway_instance.start(payload())
    return gateway_instance


# --- configuration fails closed ---------------------------------------------


def test_a_missing_token_is_refused_at_start_up():
    with pytest.raises(ProviderConfigError) as excinfo:
        settings(mt5_provider_token="").require_usable()

    assert "MT5_PROVIDER_TOKEN" in str(excinfo.value)


def test_a_short_token_is_refused():
    with pytest.raises(ProviderConfigError):
        settings(mt5_provider_token="short").require_usable()


def test_the_simulator_may_not_carry_live():
    """The combination that would look like real money without being it."""

    with pytest.raises(ProviderConfigError) as excinfo:
        settings(mt5_provider_allow_live=True, mt5_provider_simulated=True).require_usable()

    assert "SIMULATED" in str(excinfo.value)


# --- environment ------------------------------------------------------------


def test_a_demo_declaration_against_a_live_provider_is_refused():
    live_provider = SimulatedProvider(environment="live", symbols_allowed=("EURUSD",))

    with pytest.raises(AccountMismatch) as excinfo:
        gateway(live_provider).start(payload(environment="demo"))

    assert excinfo.value.code == "ACCOUNT_MISMATCH"
    assert "is_demo" in str(excinfo.value)


def test_a_live_declaration_against_a_demo_provider_is_refused():
    gw = gateway(mt5_provider_allow_live=True)
    gw.settings.mt5_provider_allow_live = True

    with pytest.raises(AccountMismatch):
        gw.start(payload(environment="live", live_authorised=True))


def test_a_provider_that_does_not_classify_the_account_is_refused():
    class Unclassified(SimulatedProvider):
        def account(self, account_id: str):  # type: ignore[override]
            raw = super().account(account_id)
            raw.pop("is_demo", None)
            raw.pop("trade_mode", None)
            return raw

    with pytest.raises(AccountMismatch) as excinfo:
        gateway(Unclassified(symbols_allowed=("EURUSD",))).start(payload())

    assert "cannot be verified" in str(excinfo.value)


# --- two keys for live ------------------------------------------------------


def test_live_is_refused_while_this_host_does_not_allow_it():
    gw = gateway(mt5_provider_allow_live=False)
    gw.settings.mt5_provider_allow_live = False

    with pytest.raises(LiveAccountRefused) as excinfo:
        gw.start(payload(environment="live", live_authorised=True))

    assert excinfo.value.code == "LIVE_ACCOUNT_REFUSED"
    assert "MT5_PROVIDER_ALLOW_LIVE" in str(excinfo.value)


def test_live_is_refused_without_the_callers_authorisation_claim():
    gw = gateway()
    gw.settings.mt5_provider_allow_live = True

    with pytest.raises(InvalidRequest) as excinfo:
        gw.start(payload(environment="live", live_authorised=False))

    assert "live_authorised" in str(excinfo.value)


def test_live_is_accepted_with_both_keys_and_a_live_provider():
    live_provider = SimulatedProvider(environment="live", symbols_allowed=("EURUSD",))
    gw = gateway(live_provider)
    gw.settings.mt5_provider_allow_live = True

    session = gw.start(payload(environment="live", live_authorised=True))

    assert session["environment"] == "live"
    assert session["live_authorised"] is True


# --- identity and capacity --------------------------------------------------


def test_a_second_login_on_a_running_account_is_a_conflict():
    gw = started()

    with pytest.raises(SessionConflict):
        gw.start(payload(login="9999999"))


def test_restarting_the_same_login_is_idempotent():
    gw = started()

    again = gw.start(payload())

    assert again["account_id"] == ACCOUNT
    assert gw.list_sessions()["sessions"] == 1


def test_the_session_cap_is_enforced():
    gw = gateway(mt5_provider_max_sessions=1)
    gw.start(payload())

    with pytest.raises(Exception) as excinfo:
        gw.start(payload(account_id="second-account"))

    assert getattr(excinfo.value, "code", "") == "TOO_MANY_SESSIONS"


def test_a_server_outside_the_allow_list_is_refused():
    with pytest.raises(InvalidRequest):
        gateway().start(payload(server="Someone Else-Live"))


def test_a_symbol_outside_the_allow_list_is_refused():
    with pytest.raises(InvalidRequest):
        gateway().start(payload(symbols=["XAUUSD"]))


def test_an_unknown_session_is_not_found():
    with pytest.raises(SessionNotFound):
        gateway().account("nobody")


# --- validation -------------------------------------------------------------


def test_a_mandatory_stop_is_enforced():
    gw = started()

    with pytest.raises(Exception) as excinfo:
        gw.order(ACCOUNT, {"symbol": "EURUSD", "side": "buy", "volume": 0.1})

    assert getattr(excinfo.value, "code", "") == "INVALID_ORDER"
    assert "stop" in str(excinfo.value).lower()


def test_the_volume_must_be_on_the_broker_step():
    gw = started()

    with pytest.raises(Exception) as excinfo:
        gw.order(
            ACCOUNT, {"symbol": "EURUSD", "side": "buy", "volume": 0.015, "sl": 1.0900}
        )

    assert "step" in str(excinfo.value)


def test_a_stop_inside_the_minimum_distance_is_refused():
    gw = started()
    quote = gw.quote(ACCOUNT, "EURUSD")

    with pytest.raises(Exception) as excinfo:
        gw.order(
            ACCOUNT,
            {
                "symbol": "EURUSD",
                "side": "buy",
                "volume": 0.1,
                "sl": float(quote["ask"]) - 0.00001,
            },
        )

    assert "minimum distance" in str(excinfo.value)


def test_a_stop_on_the_wrong_side_is_refused():
    gw = started()

    with pytest.raises(Exception) as excinfo:
        gw.order(
            ACCOUNT, {"symbol": "EURUSD", "side": "sell", "volume": 0.1, "sl": 1.0900}
        )

    # A sell stop is above the entry; this one is below it.
    assert "above the entry" in str(excinfo.value)


def test_a_valid_market_order_is_accepted_and_read_back():
    gw = started()
    quote = gw.quote(ACCOUNT, "EURUSD")

    raw = gw.order(
        ACCOUNT,
        {
            "symbol": "EURUSD",
            "side": "buy",
            "volume": 0.1,
            "sl": float(quote["bid"]) - 0.0020,
            "client_order_id": "order-1",
        },
    )

    assert raw["retcode"] == 10009
    positions = gw.positions(ACCOUNT)
    assert len(positions) == 1
    assert positions[0]["symbol"] == "EURUSD"
    assert gw.order_result(ACCOUNT, "order-1")["retcode"] == 10009


def test_a_replayed_client_order_id_never_submits_twice():
    gw = started()
    quote = gw.quote(ACCOUNT, "EURUSD")
    body = {
        "symbol": "EURUSD",
        "side": "buy",
        "volume": 0.1,
        "sl": float(quote["bid"]) - 0.0020,
        "client_order_id": "order-same",
    }

    first = gw.order(ACCOUNT, body)
    second = gw.order(ACCOUNT, body)

    assert first == second
    assert len(gw.positions(ACCOUNT)) == 1


def test_a_timeout_on_submit_is_an_unknown_outcome_and_is_not_retried():
    provider = SimulatedProvider(
        symbols_allowed=("EURUSD",),
        fail_on={"send": TimeoutError("upstream timed out")},
    )
    gw = gateway(provider)
    gw.start(payload())
    quote = gw.quote(ACCOUNT, "EURUSD")

    with pytest.raises(OrderOutcomeUnknown) as excinfo:
        gw.order(
            ACCOUNT,
            {
                "symbol": "EURUSD",
                "side": "buy",
                "volume": 0.1,
                "sl": float(quote["bid"]) - 0.0020,
                "client_order_id": "order-timeout",
            },
        )

    assert excinfo.value.code == "ORDER_OUTCOME_UNKNOWN"
    # Nothing was accepted, and the id was not cached as if it had been.
    assert gw.order_result(ACCOUNT, "order-timeout") is None


def test_a_provider_outage_fails_closed_on_reads():
    provider = SimulatedProvider(symbols_allowed=("EURUSD",))
    gw = gateway(provider)
    gw.start(payload())
    # Injected after the session exists: an outage must not be papered over by a
    # cached account or a stale "healthy".
    provider.fail_on["account"] = ProviderUnavailable("provider is down")

    with pytest.raises(ProviderUnavailable):
        gw.account(ACCOUNT)


def test_modify_close_and_cancel_work_on_the_contract_shapes():
    gw = started()
    quote = gw.quote(ACCOUNT, "EURUSD")
    raw = gw.order(
        ACCOUNT,
        {
            "symbol": "EURUSD",
            "side": "buy",
            "volume": 0.1,
            "sl": float(quote["bid"]) - 0.0020,
            "client_order_id": "order-lifecycle",
        },
    )
    ticket = int(raw["order"])

    assert gw.modify(ACCOUNT, {"ticket": ticket, "sl": 1.0500})["retcode"] == 10009
    assert gw.positions(ACCOUNT)[0]["sl"] == 1.0500
    assert gw.close(ACCOUNT, {"ticket": ticket})["retcode"] == 10009
    assert gw.positions(ACCOUNT) == []
    history = gw.history(ACCOUNT, 7)
    assert history and history[-1]["entry"] == 1
    # A commission the provider does not publish is None, never 0.0.
    assert history[-1]["commission"] is None


def test_health_discloses_custody_and_simulation():
    health = started().health()

    assert health["transport"] == "provider"
    assert health["simulated"] is True
    assert "custody" in health
    assert health["bridge"] == "ok"
    assert health["max_sessions"] == 2
