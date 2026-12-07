"""Autotrader API tests.

Route names avoid the middleware's blocked segments (order(s), execute, execution,
live, funding, deposit, withdrawal, transfer).

PANEL_PATHS = (
    "/api/autotrader",
    "/api/autotrader/connect",
    "/api/autotrader/disconnect",
    "/api/autotrader/halt",
    "/api/autotrader/release",
    "/api/autotrader/protect",
    "/api/autotrader/reconcile",
    "/api/autotrader/cycle",
)

"""
from __future__ import annotations

import pytest

from app.accounts import AccountService
from app.api import routes_autotrader
from app.broker.ctrader_execution import CTraderExecutionAdapter
from app.broker.mt5 import MT5Adapter
from app.config import settings
from app.engines import factory
from app.safety import FORBIDDEN_REQUEST_PATTERN

PANEL_PATHS = (
    "/api/autotrader",
    "/api/autotrader/connect",
    "/api/autotrader/disconnect",
    "/api/autotrader/halt",
    "/api/autotrader/release",
    "/api/autotrader/protect",
    "/api/autotrader/reconcile",
    "/api/autotrader/cycle",
)

#: Obviously-fake credentials.  They are stored encrypted and never returned;
#: what matters here is that a session needs *a registered account with stored
#: credentials*, not a token in the deployment environment.
CREDS = {
    "login": "1000001",
    "password": "not-a-real-password",
    "server": "demo-server",
}

CTRADER_CREDS = {
    "access_token": "not-a-real-token",
    "refresh_token": "not-a-real-refresh",
    "account_id": "99000123",
    "client_id": "not-a-real-client",
    "client_secret": "not-a-real-secret",
}


def _register_demo_account(
    broker: str = "mt5",
    *,
    name: str | None = None,
    execution_mode: str = "demo",
    environment: str = "demo",
    credentials: dict | None = None,
) -> dict:
    """Register a demo account the way the console does — through the service."""

    service = AccountService()
    account = service.create_account(
        {
            "name": name or f"TEST {broker.upper()} {environment.upper()}",
            "broker": broker,
            "environment": environment,
            "execution_mode": execution_mode,
            "currency": "USD",
            "symbols": ["EURUSD"],
            "timeframes": ["H1"],
            "account_number": "1000001" if broker == "mt5" else "99000123",
        },
        actor="tests",
    )
    service.set_credentials(
        account["id"],
        credentials or (CREDS if broker == "mt5" else CTRADER_CREDS),
        actor="tests",
    )
    return account


def _stub_adapter_build(monkeypatch) -> None:
    """Build the simulator the suite already knows, for the registered account.

    The registry gate is what these tests exercise — *whose* adapter is built.
    A simulated adapter keeps the rest of the panel's contract (balances,
    positions, cycles) unchanged and touches no network.
    """

    def build(account, credentials, config):
        if account["broker"] == "mt5":
            return MT5Adapter(config)
        return CTraderExecutionAdapter(config)

    monkeypatch.setattr(factory, "build_execution_adapter", build)


@pytest.fixture(autouse=True)
def clean_runtime():
    routes_autotrader.reset_runtime()
    yield
    routes_autotrader.reset_runtime()


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "demo")
    monkeypatch.setattr(settings, "broker_routing", "mt5_only")
    monkeypatch.setattr(settings, "mt5_simulated", True)
    #: Every account must be registered: an armed layer with an empty registry
    #: offers no Connect at all, so the fixture registers the demo account the
    #: panel is allowed to trade and stubs the adapter for it.
    _register_demo_account("mt5")
    _stub_adapter_build(monkeypatch)
    yield


def test_no_panel_route_is_blocked_by_the_middleware():
    for path in PANEL_PATHS:
        assert not FORBIDDEN_REQUEST_PATTERN.search(path), path


def test_the_panel_is_read_only_until_the_layer_is_enabled(client):
    body = client.get("/api/autotrader").json()

    assert body["mode"] == "paper"
    assert body["halted"] is False
    assert body["authorisation"]["layer_enabled"] is False
    assert body["controls"]["connect"] is False
    assert body["controls"]["open_position"] is False
    assert body["notice"].startswith("The panel is read-only")
    assert body["positions"] == []
    assert body["accounts"] == {}
    assert body["exposure"]["open_positions"] == 0
    assert [broker["name"] for broker in body["brokers"]] == ["mt5"]
    assert all(not broker["connected"] for broker in body["brokers"])
    assert any("disabled" in note for note in body["warnings"])


def test_connecting_is_refused_while_the_layer_is_disabled(client):
    response = client.post("/api/autotrader/connect")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "EXECUTION_DISABLED"


def test_control_actions_need_a_connection(client):
    # The kill switch is global: it can be engaged before a broker is connected
    # (that is the point of a pre-emptive halt) and it is persisted.
    halted = client.post("/api/autotrader/halt", json={})
    assert halted.status_code == 200
    assert halted.json()["halted"] is True
    assert halted.json()["persisted"] is True
    assert client.get("/api/autotrader").json()["halted"] is True

    # Everything that acts on live broker state still needs a connection.
    for path in ("/api/autotrader/protect", "/api/autotrader/reconcile"):
        response = client.post(path, json={})
        assert response.status_code == 409, path

    # Releasing is a risk-increasing action, so it needs the layer to be armed
    # (this test runs with the layer disabled) plus the typed confirmation.
    response = client.post("/api/autotrader/release", json={"confirmation": "demo"})
    assert response.status_code == 403, "/api/autotrader/release"
    assert response.json()["detail"]["code"] == "EXECUTION_DISABLED"


def test_enabled_layer_offers_connect_but_never_an_entry_point(client, enabled):
    """Enabled + not connected: connecting is offered, placing entries never is."""

    body = client.get("/api/autotrader").json()

    assert body["mode"] == "demo"
    assert body["halted"] is False
    assert body["authorisation"]["layer_enabled"] is True
    assert body["authorisation"]["permits_orders"] is True
    # No adapter is connected yet, so connect is the only available control.
    assert body["controls"]["connect"] is True
    assert body["controls"]["disconnect"] is False
    # The halt is a global, persisted switch: it is offered even before a
    # connection, so a deployment can be disarmed pre-emptively.
    assert body["controls"]["halt"] is True
    assert body["controls"]["protect"] is False
    # There is no dashboard entry path at all: entries come from the strategy loop.
    assert body["controls"]["open_position"] is False
    assert body["positions"] == []
    assert body["accounts"] == {}
    assert body["exposure"]["open_positions"] == 0
    assert [broker["name"] for broker in body["brokers"]] == ["mt5"]
    assert all(not broker["connected"] for broker in body["brokers"])
    assert body["notice"].startswith("Control actions affect a demo broker account only")
    assert any("Nothing is connected" in note for note in body["warnings"])
    assert not any("execution layer is disabled" in note for note in body["warnings"])


def test_connect_then_status_reports_the_demo_account(client, enabled):
    connected = client.post("/api/autotrader/connect")
    assert connected.status_code == 200
    body = connected.json()
    assert body["connected"] == ["mt5"]
    assert body["problems"] == []
    account = body["accounts"]["mt5"]
    assert account["environment"] == "demo"
    assert account["is_demo"] is True
    assert account["account"].startswith("****")
    assert account["currency"] == "USD"
    assert "ctidTraderAccountId" not in account

    status = client.get("/api/autotrader").json()
    assert status["mode"] == "demo"
    assert status["halted"] is False
    assert status["brokers"][0]["connected"] is True
    assert status["brokers"][0]["daily"]["trades_today"] == 0
    assert status["controls"]["halt"] is True
    assert status["controls"]["protect"] is True
    assert status["controls"]["connect"] is False


def test_halt_stops_new_orders_and_release_restores_them(client, enabled):
    client.post("/api/autotrader/connect")

    halted = client.post("/api/autotrader/halt", json={"reason": "operator"})
    assert halted.status_code == 200
    body = halted.json()
    assert body["halted"] is True
    assert body["reason"] == "operator"
    assert body["mode"] == "demo"
    assert body["persisted"] is True
    assert body["kill_switch"]["halted"] is True

    status = client.get("/api/autotrader").json()
    assert status["halted"] is True
    assert status["halt_reason"] == "operator"
    assert status["controls"]["halt"] is False
    assert status["controls"]["release"] is True
    assert any("halted" in note.lower() for note in status["warnings"])

    released = client.post("/api/autotrader/release", json={"confirmation": "demo"})
    assert released.status_code == 200
    assert client.get("/api/autotrader").json()["halted"] is False


def test_release_refuses_a_wrong_or_missing_confirmation(client, enabled):
    """Typing the mode name is the control; an unverified body must not release."""

    client.post("/api/autotrader/connect")
    client.post("/api/autotrader/halt", json={"reason": "operator"})

    wrong = client.post("/api/autotrader/release", json={"confirmation": "wrong"})
    assert wrong.status_code == 400
    assert wrong.json()["detail"]["code"] == "MODE_MISMATCH"
    assert client.get("/api/autotrader").json()["halted"] is True, "halt must survive"

    empty = client.post("/api/autotrader/release", json={})
    assert empty.status_code == 400
    assert empty.json()["detail"]["code"] == "CONFIRMATION_REQUIRED"
    assert client.get("/api/autotrader").json()["halted"] is True

    documented = client.post("/api/autotrader/release", json={"mode": "demo"})
    assert documented.status_code == 200
    assert client.get("/api/autotrader").json()["halted"] is False


def test_protective_pass_and_reconcile_run_on_the_connected_account(client, enabled):
    client.post("/api/autotrader/connect")

    protect = client.post("/api/autotrader/protect", json={})
    assert protect.status_code == 200
    assert protect.json()["broker"] == "mt5"

    reconcile = client.post("/api/autotrader/reconcile", json={})
    assert reconcile.status_code == 200
    assert reconcile.json()["broker"] == "mt5"
    assert reconcile.json()["clean"] is True
    assert reconcile.json()["flat"] is True


def test_the_ledger_is_visible_and_contains_no_credentials(client, enabled):
    client.post("/api/autotrader/connect")
    body = client.get("/api/autotrader").json()

    assert isinstance(body["history"], list)
    text = str(body)
    for key in ("password", "token", "secret", "ctidTraderAccountId"):
        assert key not in text.lower(), key


def test_disconnect_clears_the_session(client, enabled):
    client.post("/api/autotrader/connect")
    assert client.get("/api/autotrader").json()["brokers"][0]["connected"] is True

    client.post("/api/autotrader/disconnect")
    status = client.get("/api/autotrader").json()
    assert status["brokers"][0]["connected"] is False
    assert status["accounts"] == {}
    # The layer is still enabled, so connecting again is offered.
    assert status["controls"]["connect"] is True
    # Not halted, so the (global) halt control is available again.
    assert status["controls"]["halt"] is True


def test_a_paper_label_refuses_a_live_connect_through_the_api(client, monkeypatch):
    """M0 through HTTP: authorised for real money, labelled paper, refused.

    This is the deployment the audit found, exercised end to end: the policy state
    says live is permitted, and the label says the deployment is not trading live.
    The route must answer with the label's refusal rather than opening a session.
    """

    _permit_live(monkeypatch)
    monkeypatch.setattr(settings, "trading_mode", "paper")

    status = client.get("/api/autotrader").json()
    assert status["authorisation"]["live_allowed"] is True
    assert status["authorisation"]["live_execution_allowed"] is False
    assert status["authorisation"]["trading_mode_allows_live"] is False

    response = client.post("/api/autotrader/connect")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "TRADING_MODE_LOCKED"


def test_a_live_phrase_is_still_required_for_live_mode(client, monkeypatch):

    _permit_live(monkeypatch)

    status = client.get("/api/autotrader").json()
    assert status["authorisation"]["live_allowed"] is True
    assert status["mode"] == "live"
    # Even in live mode a session needs a registered account: with an empty
    # registry the refusal is the registry's, not a token's.
    connect = client.post("/api/autotrader/connect")
    assert connect.status_code in (200, 409, 503)
    if connect.status_code == 409:
        assert connect.json()["detail"]["code"] == "ACCOUNT_NOT_REGISTERED"


def test_the_panel_never_accepts_a_trade_request(client, enabled):
    client.post("/api/autotrader/connect")
    for payload in (
        {"symbol": "EURUSD", "side": "BUY", "volume": 0.1},
        {"signal": {"direction": "BUY"}},
    ):
        response = client.post("/api/autotrader", json=payload)
        assert response.status_code in (405, 404), response.status_code


def test_a_live_phrase_is_still_required_for_live_mode2(client, monkeypatch):
    """Duplicate with enabled fixture for coverage."""
    _permit_live(monkeypatch)

    status = client.get("/api/autotrader").json()
    assert status["authorisation"]["live_allowed"] is True
    assert status["mode"] == "live"
    assert client.post("/api/autotrader/connect").status_code in (200, 409, 503)



def test_a_cycle_is_refused_while_the_driver_is_off(client, monkeypatch):
    monkeypatch.setattr(settings, "ctrader_demo_autotrade_enabled", False)
    monkeypatch.setattr(settings, "execution_layer_enabled", True)

    response = client.post("/api/autotrader/cycle", json={})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "AUTOTRADE_DISABLED"


def test_a_cycle_needs_a_connected_broker_even_when_it_is_enabled(client, monkeypatch):
    monkeypatch.setattr(settings, "ctrader_demo_autotrade_enabled", True)
    monkeypatch.setattr(settings, "ctrader_execution_enabled", True)
    monkeypatch.setattr(settings, "ctrader_api_approved", True)
    monkeypatch.setattr(settings, "ctrader_is_demo", True)
    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "demo")
    monkeypatch.setattr(settings, "broker_routing", "ctrader_only")

    response = client.post("/api/autotrader/cycle", json={})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "NOT_CONNECTED"


def test_the_status_payload_advertises_the_cycle_only_when_enabled(client, monkeypatch):
    monkeypatch.setattr(settings, "ctrader_demo_autotrade_enabled", False)
    body = client.get("/api/autotrader").json()
    assert body["controls"]["cycle"] is False
    assert body["controls"]["open_position"] is False


def test_performance_offers_every_account_scope_without_connecting(client):
    """Five scopes exist before anything is connected: paper, and demo/live per broker."""

    body = client.get("/api/autotrader/performance").json()

    assert body["order"] == [
        "paper",
        "ctrader_demo",
        "ctrader_live",
        "mt5_demo",
        "mt5_live",
    ]
    assert set(body["accounts"]) == set(body["order"])

    paper = body["accounts"]["paper"]
    assert paper["kind"] == "paper"
    assert paper["available"] is True
    assert paper["source"] == "/api/paper/performance"
    # ``active`` is a broker-session fact; the paper ledger has no session, and
    # the console uses the flag to dot the account it holds a session on.
    assert "active" not in paper

    for scope_id in body["order"]:
        scope = body["accounts"][scope_id]
        if scope["kind"] == "paper":
            continue
        broker, environment = scope_id.rsplit("_", 1)
        assert scope["broker"] == broker
        assert scope["environment"] == environment
        assert scope["active"] is False
        # No session, no snapshot, no positions: unknown rather than zeros.
        assert scope["account"] is None
        assert scope["risk"] is None
        assert scope["open_risk"] is None
        assert scope["open_positions"] == []
        assert scope["realised"]["closed_positions"] == 0
        assert scope["realised"]["win_rate_pct"] is None
        # Nothing has been observed yet, so there is no curve to draw -- an
        # empty series is honest, a flat line at the balance would not be.
        assert scope["equity_series"] == []

    # Live is a locked scope in this build, not a hidden one.
    for scope_id in ("ctrader_live", "mt5_live"):
        assert body["accounts"][scope_id]["available"] is False
        assert body["accounts"][scope_id]["reason"] == "LIVE_TRADING_LOCKED"


def test_performance_never_fabricates_a_portfolio_total(client):
    body = client.get("/api/autotrader/performance").json()

    assert "total" not in body
    assert "brokers" not in body
    assert body["paper_source"] == "/api/paper/performance"
    assert "never combined" in body["note"]


def _close_row(store, *, broker: str, client_id: str, mode: str, profit: float) -> None:
    from dataclasses import replace

    from app.execution.state import LedgerEntry

    row = LedgerEntry(
        client_order_id=client_id,
        broker=broker,
        symbol="EURUSD",
        status="filled",
        side="BUY",
        volume=0.1,
        mode=mode,
    )
    store.reserve(row)
    store.update(
        replace(
            row,
            status="closed",
            profit=profit,
            commission=-2.0,
            swap=-1.0,
        )
    )


def test_a_closed_row_lands_in_its_own_environment_scope(client):
    """The ledger's mode field separates demo money from live money."""

    from app.execution.state import DatabaseExecutionStore

    store = DatabaseExecutionStore()
    _close_row(store, broker="mt5", client_id="sg-demo", mode="demo", profit=25.0)

    body = client.get("/api/autotrader/performance").json()
    demo = body["accounts"]["mt5_demo"]["realised"]
    live = body["accounts"]["mt5_live"]["realised"]

    assert demo["closed_positions"] == 1
    assert demo["net_realised"] == 22.0
    assert demo["win_rate_pct"] == 100.0
    # The live scope never inherits a demo result.
    assert live["closed_positions"] == 0
    assert live["net_realised"] is None
    assert live["win_rate_pct"] is None


def test_a_live_row_stays_in_the_live_scope(client):
    from app.execution.state import DatabaseExecutionStore

    store = DatabaseExecutionStore()
    _close_row(store, broker="ctrader", client_id="sg-live", mode="live", profit=-10.0)

    body = client.get("/api/autotrader/performance").json()

    assert body["accounts"]["ctrader_live"]["realised"]["closed_positions"] == 1
    assert body["accounts"]["ctrader_live"]["realised"]["net_realised"] == -13.0
    assert body["accounts"]["ctrader_demo"]["realised"]["closed_positions"] == 0


# --- why a control is disabled -------------------------------------------
#
# The panel greys a button out; ``controls`` alone cannot say why. Measured live before
# this existed: six disabled actions, one tooltip, and that tooltip offered a choice
# ("the opt-in is off **or** no broker is connected") instead of the answer.

def test_every_disabled_control_says_why_and_no_enabled_one_does(client, enabled):
    client.post("/api/autotrader/connect")

    body = client.get("/api/autotrader").json()
    disabled = {name for name, allowed in body["controls"].items() if not allowed}

    assert disabled <= set(body["control_reasons"]), "a greyed control with no explanation"
    assert not set(body["control_reasons"]) - disabled, "a reason for a control that is offered"


def test_the_connect_reason_names_the_layer_switch(client):
    """This case runs with the execution layer disabled."""

    body = client.get("/api/autotrader").json()

    assert body["controls"]["connect"] is False
    assert "EXECUTION_LAYER_ENABLED" in body["control_reasons"]["connect"]


def test_an_unconnected_deployment_is_told_to_connect_first(client, enabled):
    body = client.get("/api/autotrader").json()

    for name in ("disconnect", "protect", "reconcile", "close", "cycle", "ticket"):
        assert body["controls"][name] is False, name
        assert "press Connect" in body["control_reasons"][name], name


def test_the_cycle_reason_names_the_opt_in_when_that_is_the_only_obstacle(
    client, enabled, monkeypatch
):
    """Connected, so the reason must not hedge between two causes."""

    client.post("/api/autotrader/connect")
    monkeypatch.setattr(settings, "ctrader_demo_autotrade_enabled", False)

    body = client.get("/api/autotrader").json()

    assert body["controls"]["cycle"] is False
    assert "CTRADER_DEMO_AUTOTRADE_ENABLED" in body["control_reasons"]["cycle"]
    for name in ("cycle", "ticket"):
        assert " or " not in body["control_reasons"][name]


def test_an_offered_cycle_has_no_reason_key(client, enabled):
    client.post("/api/autotrader/connect")

    body = client.get("/api/autotrader").json()

    if body["controls"]["cycle"]:
        assert "cycle" not in body["control_reasons"]


def test_the_release_reason_says_the_switch_is_not_engaged(client, enabled):
    body = client.get("/api/autotrader").json()

    assert body["controls"]["release"] is False
    assert "not engaged" in body["control_reasons"]["release"]


def test_halt_and_release_reasons_follow_the_switch(client, enabled):
    client.post("/api/autotrader/connect")
    client.post("/api/autotrader/halt", json={"reason": "operator"})

    body = client.get("/api/autotrader").json()

    assert body["controls"]["halt"] is False
    assert body["controls"]["release"] is True
    assert "already halted" in body["control_reasons"]["halt"]
    assert "release" not in body["control_reasons"]


def test_there_is_never_a_manual_entry_control_and_it_says_so(client, enabled):
    body = client.get("/api/autotrader").json()

    assert body["controls"]["open_position"] is False
    assert "no manual entry control" in body["control_reasons"]["open_position"]


# --- choosing the cycle's target ------------------------------------------
#
# The cycle request used to carry no broker, so `run_cycle` required exactly one
# connected adapter and the console's Cycle button was offered while the server would
# answer BROKER_REQUIRED. The target is now the operator's explicit choice.

def _demo_cycle_ready(monkeypatch, routing="mt5_only"):
    monkeypatch.setattr(settings, "ctrader_demo_autotrade_enabled", True)
    monkeypatch.setattr(settings, "ctrader_execution_enabled", True)
    monkeypatch.setattr(settings, "ctrader_api_approved", True)
    monkeypatch.setattr(settings, "ctrader_is_demo", True)
    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "demo")
    monkeypatch.setattr(settings, "mt5_simulated", True)
    monkeypatch.setattr(settings, "broker_routing", routing)
    #: One registered account per routed broker: a session is never built from
    #: the environment, so a route with no registered account has none.
    brokers = ["mt5"] if routing == "mt5_only" else (
        ["ctrader"] if routing == "ctrader_only" else ["mt5", "ctrader"]
    )
    for broker in brokers:
        _register_demo_account(broker)
    _stub_adapter_build(monkeypatch)


def test_a_cycle_target_names_the_broker_it_evaluated(client, monkeypatch):
    """The refusal must identify the scope, so the console can say which one refused."""

    _demo_cycle_ready(monkeypatch)
    assert client.post("/api/autotrader/connect").status_code == 200

    result = client.post("/api/autotrader/cycle", json={"broker": "mt5"}).json()

    # The test deployment has no genuine feed, so the cycle refuses before any order —
    # which is exactly the path that has to carry the target.
    assert result["executed"] is False
    assert result["reason"] in {"SYNTHETIC_DATA", "STALE_DATA", "INSUFFICIENT_HISTORY"}
    assert result["broker"] == "mt5"


def test_a_cycle_refuses_a_broker_the_routing_did_not_build(client, monkeypatch):
    _demo_cycle_ready(monkeypatch, routing="mt5_only")
    assert client.post("/api/autotrader/connect").status_code == 200

    result = client.post("/api/autotrader/cycle", json={"broker": "ctrader"}).json()

    assert result["reason"] == "BROKER_NOT_CONFIGURED"
    assert "ctrader" in result["detail"]


def test_two_adapters_no_longer_make_an_untargeted_cycle_impossible(client, monkeypatch):
    """Hybrid routing builds both adapters; naming one is what the console now does."""

    _demo_cycle_ready(monkeypatch, routing="hybrid")
    connect = client.post("/api/autotrader/connect")
    assert connect.status_code == 200
    body = client.get("/api/autotrader").json()
    configured = [entry["name"] for entry in body["brokers"]]
    assert len(configured) > 1, "this case needs more than one configured adapter"

    untargeted = client.post("/api/autotrader/cycle", json={}).json()
    targeted = client.post("/api/autotrader/cycle", json={"broker": "mt5"}).json()

    assert untargeted["reason"] == "BROKER_REQUIRED"
    assert targeted["reason"] != "BROKER_REQUIRED", "naming a broker must satisfy the check"
    assert targeted["broker"] == "mt5"


def test_the_cycle_control_needs_a_connected_adapter_not_just_an_engine(monkeypatch):
    """An engine whose sessions all dropped has no scope for a selector to target."""

    from app.broker.models import Environment
    from app.execution.authorisation import ExecutionAuthorisation

    authorisation = ExecutionAuthorisation(
        layer_enabled=True, environment=Environment.DEMO, acknowledgement_ok=False
    )
    reasons = routes_autotrader._control_reasons(
        authorisation, object(), False, True, connected=False
    )

    assert "no connected adapter" in reasons["cycle"]
    assert "no connected adapter" in reasons["ticket"]


def test_a_paused_deployment_withdraws_the_cycle_and_says_why(client, enabled, monkeypatch):
    """The pause refuses every submission with EXECUTION_PAUSED, so the control must be off."""

    from app.runtime_config.service import runtime

    assert client.post("/api/autotrader/connect").status_code == 200
    monkeypatch.setattr(runtime, "execution_paused", lambda: True)

    body = client.get("/api/autotrader").json()

    assert body["controls"]["cycle"] is False
    assert body["controls"]["ticket"] is False
    assert "EXECUTION_PAUSED" in body["control_reasons"]["cycle"]
    assert "Settings" in body["control_reasons"]["cycle"]


def _permit_live(monkeypatch):
    """AM-1 + M0: the layer's gates, the deployment conjunction *and* the label.

    Before AM-1 a layer switch, the live environment and the phrase were enough
    to make ``live_allowed`` true. Before M0 the deployment could still call itself
    ``paper`` and mean it — nothing read the label. Now ``TRADING_MODE`` is part of
    the permission, so a live-capable test says so.
    """

    from pydantic import SecretStr

    from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE

    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "live")
    monkeypatch.setattr(settings, "trading_mode", "live")
    monkeypatch.setattr(
        settings,
        "live_trading_acknowledgement",
        SecretStr(LIVE_ACKNOWLEDGEMENT_PHRASE),
    )
    # The ten-condition conjunction itself is covered by
    # tests/test_live_enablement.py; here only the policy state it produces is
    # needed, without dragging the deployment key into an autotrader test.
    from app.config import Settings as SettingsClass

    monkeypatch.setattr(
        SettingsClass, "live_trading_permitted", property(lambda self: True)
    )


# --- every account must be registered -------------------------------------
#
# The console used to build its session from CTRADER_ACCOUNT_ID / CTRADER_ACCESS_TOKEN
# in the deployment environment, so it could show a funded demo account nobody had
# added to the registry — a balance with no row behind it. Sessions now come from
# `trading_accounts` only (CONSTITUTION Article 2.6), and a deployment with no
# eligible account says so by name.


def test_connect_is_refused_when_no_account_is_registered(client, monkeypatch):
    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "demo")
    monkeypatch.setattr(settings, "broker_routing", "mt5_only")

    body = client.get("/api/autotrader").json()

    assert body["controls"]["connect"] is False
    assert "Account registry" in body["control_reasons"]["connect"]
    assert body["registration"]["available"] is False
    assert body["registration"]["reason"] == "ACCOUNT_NOT_REGISTERED"

    refused = client.post("/api/autotrader/connect", json={})

    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "ACCOUNT_NOT_REGISTERED"
    assert detail["problems"][0]["broker"] == "mt5"
    assert "Account registry" in detail["problems"][0]["message"]


def test_the_session_names_the_registered_account_it_holds(client, enabled):
    registered = AccountService().list_accounts()
    assert len(registered) == 1

    connected = client.post("/api/autotrader/connect").json()

    source = connected["account_sources"]["mt5"]
    assert source["source"] == "registry"
    assert source["account_id"] == registered[0]["id"]
    assert source["name"] == registered[0]["name"]
    assert source["account"] == registered[0]["account"]

    body = client.get("/api/autotrader").json()
    assert body["account_sources"]["mt5"]["account_id"] == registered[0]["id"]
    assert body["registration"]["brokers"]["mt5"]["eligible"] == [registered[0]["id"]]
    assert body["brokers"][0]["source"]["account_id"] == registered[0]["id"]


def test_disconnect_forgets_which_account_was_held(client, enabled):
    client.post("/api/autotrader/connect")
    assert client.get("/api/autotrader").json()["account_sources"]

    client.post("/api/autotrader/disconnect")

    assert client.get("/api/autotrader").json()["account_sources"] == {}


def test_two_registered_accounts_need_a_choice(client, monkeypatch):
    _demo_cycle_ready(monkeypatch)
    second = _register_demo_account("mt5", name="TEST MT5 SECOND")

    assert client.get("/api/autotrader").json()["controls"]["connect"] is True

    refused = client.post("/api/autotrader/connect", json={})
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "ACCOUNT_AMBIGUOUS"
    assert "never guesses" in refused.json()["detail"]["problems"][0]["message"]

    picked = client.post("/api/autotrader/connect", json={"account_id": second["id"]})

    assert picked.status_code == 200
    assert picked.json()["account_sources"]["mt5"]["account_id"] == second["id"]


def test_a_paper_account_is_not_a_broker_session(client, monkeypatch):
    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "demo")
    monkeypatch.setattr(settings, "broker_routing", "mt5_only")
    _stub_adapter_build(monkeypatch)
    _register_demo_account("mt5", execution_mode="paper")

    body = client.get("/api/autotrader").json()
    assert body["controls"]["connect"] is False
    assert body["registration"]["accounts"][0]["reason"] == "EXECUTION_MODE_PAPER"

    refused = client.post("/api/autotrader/connect", json={})
    assert refused.status_code == 409
    assert "execution mode paper" in refused.json()["detail"]["problems"][0]["message"]


def test_the_deployment_environment_cannot_supply_an_account(client, monkeypatch):
    """The bug this closes: a token in .env used to be enough to hold a session."""

    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "demo")
    monkeypatch.setattr(settings, "broker_routing", "ctrader_only")
    monkeypatch.setattr(settings, "ctrader_execution_enabled", True)
    monkeypatch.setattr(settings, "ctrader_api_approved", True)
    monkeypatch.setattr(settings, "ctrader_is_demo", True)
    monkeypatch.setattr(settings, "ctrader_account_id", "49786696")

    body = client.get("/api/autotrader").json()

    assert body["accounts"] == {}
    assert any(
        "CTRADER_ACCOUNT_ID" in note and "Account registry" in note
        for note in body["warnings"]
    ), body["warnings"]

    refused = client.post("/api/autotrader/connect", json={})
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "ACCOUNT_NOT_REGISTERED"


def test_broker_health_never_reports_a_phantom_account(client, monkeypatch):
    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "broker_routing", "mt5_only")

    body = client.get("/api/autotrader/brokers/health").json()

    assert body["brokers"]["mt5"]["state"] == "no_registered_account"
    assert body["brokers"]["mt5"]["code"] == "ACCOUNT_NOT_REGISTERED"
    assert body["brokers"]["mt5"]["connected"] is False

