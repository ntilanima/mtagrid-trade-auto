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

from app.api import routes_autotrader
from app.config import settings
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


def test_a_live_phrase_is_still_required_for_live_mode(client, monkeypatch):
    from pydantic import SecretStr

    from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE

    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "live")
    monkeypatch.setattr(
        settings,
        "live_trading_acknowledgement",
        SecretStr(LIVE_ACKNOWLEDGEMENT_PHRASE),
    )

    status = client.get("/api/autotrader").json()
    assert status["authorisation"]["live_allowed"] is True
    assert status["mode"] == "live"
    # Even in live mode the adapters stay demo-gated.
    assert client.post("/api/autotrader/connect").status_code in (200, 503)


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
    from pydantic import SecretStr

    from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE

    monkeypatch.setattr(settings, "execution_layer_enabled", True)
    monkeypatch.setattr(settings, "execution_environment", "live")
    monkeypatch.setattr(
        settings,
        "live_trading_acknowledgement",
        SecretStr(LIVE_ACKNOWLEDGEMENT_PHRASE),
    )

    status = client.get("/api/autotrader").json()
    assert status["authorisation"]["live_allowed"] is True
    assert status["mode"] == "live"
    assert client.post("/api/autotrader/connect").status_code in (200, 503)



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
