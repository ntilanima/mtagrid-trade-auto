"""HTTP contract for the read-only cTrader connection endpoints.

No socket is opened: the monitor and the market-data provider are injected.
The tests assert the dashboard fields, the absence of credentials and the
separate demo-execution readiness report.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.api import routes_ctrader
from app.broker.ctrader_account import CTraderAccountMonitor
from app.broker.errors import BrokerNotConfigured
from app.config import Settings, settings
from app.market_data.synthetic import generate_synthetic_candles

SECRET = "api-secret-value-never-returned"
TOKEN = "api-token-value-never-returned"
ACCOUNT_ID = "7654321"


def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_client_id="client-id",
        ctrader_client_secret=SECRET,
        ctrader_access_token=TOKEN,
        ctrader_account_id=ACCOUNT_ID,
        ctrader_transport_enabled=True,
        ctrader_host="demo.ctraderapi.com",
    )
    values.update(overrides)
    return Settings(**values)


ACCOUNT_RESULT = {
    "broker": "Acme FX",
    "account": "****4321",
    "account_type": "HEDGED",
    "environment": "demo",
    "is_demo": True,
    "currency": "USD",
    "balance": 12345.67,
    "equity": None,
    "used_margin": None,
    "free_margin": None,
    "leverage": 100.0,
    "money_digits": 2,
    "unavailable_fields": ["equity", "used_margin", "free_margin"],
    "warnings": ["equity is not published by ProtoOATrader; shown as unavailable"],
    "authentication": {"application": True, "account": True},
    "transport": "websocket",
    "requests_sent": 4,
}


class StubTransport:
    def __init__(self, result: dict | None = None, error: Exception | None = None) -> None:
        self.result = result or dict(ACCOUNT_RESULT)
        self.error = error
        self.calls = 0
        self.closed = False

    def fetch_account(self) -> dict:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.result)

    def close(self) -> None:
        self.closed = True


def monitor(cfg: Settings | None = None, *, error: Exception | None = None) -> CTraderAccountMonitor:
    stub = StubTransport(error=error)
    return CTraderAccountMonitor(
        cfg or config(), transport_factory=lambda _cfg: stub
    )


class FakeProvider:
    name = "ctrader"
    is_synthetic = False

    def __init__(self, frame=None, error: Exception | None = None) -> None:
        self.frame = frame
        self.error = error
        self.closed = False

    def fetch_candles(self, symbol, timeframe, limit=300, end=None):
        if self.error is not None:
            raise self.error
        return self.frame.tail(limit).reset_index(drop=True)

    def close(self) -> None:
        self.closed = True


def genuine_frame(rows: int = 5):
    frame = generate_synthetic_candles("EURUSD", "H1", rows)
    frame["source"] = "ctrader"
    return frame
def test_the_account_get_never_opens_a_connection(client, monkeypatch):
    stub_monitor = monitor()
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: stub_monitor)

    body = client.get("/api/ctrader/account").json()

    assert body["verified"] is False
    assert body["connected"] is False
    assert body["balance"] is None
    assert body["configuration"]["transport_enabled"] is True


def test_the_account_sync_returns_verified_masked_data(client, monkeypatch):
    stub_monitor = monitor()
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: stub_monitor)

    response = client.post("/api/ctrader/account/sync")
    assert response.status_code == 200
    body = response.json()

    assert body["verified"] is True
    assert body["connected"] is True
    assert body["broker"] == "Acme FX"
    assert body["account"] == "****4321"
    assert body["balance"] == pytest.approx(12345.67)
    assert body["currency"] == "USD"
    assert body["equity"] is None

    text = json.dumps(body)
    assert SECRET not in text
    assert TOKEN not in text
    assert ACCOUNT_ID not in text


def test_a_failed_sync_is_reported_without_credentials(client, monkeypatch):
    stub_monitor = monitor(error=RuntimeError(f"bad token {TOKEN} secret {SECRET}"))
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: stub_monitor)

    body = client.post("/api/ctrader/account/sync").json()
    assert body["verified"] is False
    assert body["error"]["message"]
    assert TOKEN not in json.dumps(body)
    assert SECRET not in json.dumps(body)


def test_verify_returns_genuine_candles_and_closes_the_provider(client, monkeypatch):
    stub_monitor = monitor()
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: stub_monitor)
    provider = FakeProvider(frame=genuine_frame(5))
    monkeypatch.setattr(routes_ctrader, "CTraderReadOnlyProvider", lambda _cfg: provider)
    monkeypatch.setattr(settings, "market_data_provider", "ctrader")

    body = client.post(
        "/api/ctrader/verify", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 5}
    ).json()

    assert body["account"]["verified"] is True
    market = body["market_data"]
    assert market["ok"] is True
    assert market["source"] == "ctrader"
    assert market["is_synthetic"] is False
    assert market["rows"] == 5
    assert market["last_candle_at"] is not None
    assert market["closed_candles_only"] is True
    assert body["orders_submitted"] == 0
    assert provider.closed is True


def test_verify_never_falls_back_to_synthetic_data(client, monkeypatch):
    stub_monitor = monitor()
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: stub_monitor)
    provider = FakeProvider(error=RuntimeError("proxy unreachable"))
    monkeypatch.setattr(routes_ctrader, "CTraderReadOnlyProvider", lambda _cfg: provider)
    monkeypatch.setattr(settings, "market_data_provider", "ctrader")

    body = client.post("/api/ctrader/verify", json={"symbol": "EURUSD", "timeframe": "H1"}).json()

    assert body["market_data"]["ok"] is False
    assert "candles" not in body["market_data"]
    assert provider.closed is True


def test_readiness_reports_every_gate_and_stays_blocked(client, monkeypatch):
    stub_monitor = monitor()
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: stub_monitor)
    monkeypatch.setattr(routes_ctrader, "_ORDERS_PROBE", None)

    body = client.get("/api/ctrader/readiness").json()

    assert body["ready"] is False
    assert body["gates"]["account_verified"] is False  # no sync yet
    assert body["gates"]["equity_verified"] is False
    assert body["gates"]["risk_limits_conservative"] is True
    assert "orders_scope_approved" in body["blocking"]
    assert "equity_verified" in body["blocking"]
    # A configuration check is not a connection check, and the signal-to-order
    # driver is its own opt-in: both must block a fresh process.
    assert body["gates"]["orders_session_verified"] is False
    assert "orders_session_verified" in body["blocking"]
    assert body["gates"]["autotrade_enabled"] is False
    assert "autotrade_enabled" in body["blocking"]
    assert body["orders_session"] is None
    assert "not authorised" in body["notice"]
    assert "handshake" in body["notice"]


def test_readiness_reports_routing_that_cannot_reach_ctrader(client, monkeypatch):
    stub_monitor = monitor()
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: stub_monitor)
    monkeypatch.setattr(routes_ctrader.settings, "broker_routing", "mt5_only")

    body = client.get("/api/ctrader/readiness").json()

    assert body["gates"]["routing_includes_ctrader"] is False
    assert "routing_includes_ctrader" in body["blocking"]


def test_a_handshake_that_cannot_run_is_reported_not_hidden(client, monkeypatch):
    stub_monitor = monitor()
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: stub_monitor)
    monkeypatch.setattr(routes_ctrader, "_ORDERS_PROBE", None)

    def refusing():
        raise BrokerNotConfigured("orders scope needs its own approval")

    #: The probe resolves a *registered* account (Article 2.6); the seam is what
    #: a test replaces, not the adapter class.
    monkeypatch.setattr(
        routes_ctrader, "_build_registered_handshake_adapter", refusing
    )

    body = client.post("/api/ctrader/handshake").json()

    assert body["ok"] is False
    assert body["orders_submitted"] == 0
    assert "code" in body
    readiness = client.get("/api/ctrader/readiness").json()
    assert readiness["gates"]["orders_session_verified"] is False


def test_the_status_endpoint_contains_no_credentials(client, monkeypatch):
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: monitor())

    body = client.get("/api/ctrader").json()
    text = json.dumps(body)

    assert "account" in body and "market_data" in body and "execution" in body
    assert SECRET not in text
    assert TOKEN not in text
    assert ACCOUNT_ID not in text


def test_ctrader_endpoints_require_the_api_key_when_auth_is_on(client, monkeypatch):
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr("ctrader-test-key-0123456789"))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    assert client.get("/api/ctrader/account").status_code == 401
    assert client.post("/api/ctrader/account/sync").status_code == 401


def test_the_handshake_needs_a_registered_account(client, monkeypatch):
    """The orders probe authenticates as a registered account, not as `.env`."""

    monkeypatch.setattr(routes_ctrader, "_ORDERS_PROBE", None)
    monkeypatch.setattr(routes_ctrader.settings, "execution_layer_enabled", True)
    monkeypatch.setattr(routes_ctrader.settings, "execution_environment", "demo")
    monkeypatch.setattr(routes_ctrader.settings, "ctrader_execution_enabled", True)
    monkeypatch.setattr(routes_ctrader.settings, "ctrader_api_approved", True)
    monkeypatch.setattr(routes_ctrader.settings, "ctrader_is_demo", True)
    monkeypatch.setattr(routes_ctrader.settings, "broker_routing", "ctrader_only")

    body = client.post("/api/ctrader/handshake").json()

    assert body["ok"] is False
    assert body["code"] == "ACCOUNT_NOT_REGISTERED"
    assert body["orders_submitted"] == 0


def test_a_successful_handshake_verifies_the_account_gates(client, monkeypatch):
    from app.broker.models import AccountInfo, Environment

    class StubAdapter:
        def __init__(self, *_args, **_kwargs):
            pass

        def connect(self):
            return AccountInfo(
                broker="ctrader",
                account_id="1234567",
                currency="USD",
                balance=1000.0,
                equity=1000.0,
                leverage=30.0,
                environment=Environment.DEMO,
                is_demo=True,
                equity_source="balance (no open positions)",
            )

        def positions(self):
            return []

        def pending_orders(self):
            return []

        def instruments(self):
            return {"EURUSD": object(), "GBPUSD": object()}

        def disconnect(self):
            pass

    class StubAuthorisation:
        @classmethod
        def from_settings(cls, _settings):
            return cls()

        def permits_broker(self, _broker):
            return True

        def deny_reason(self, _broker):
            return "PERMITTED"

    monkeypatch.setattr(routes_ctrader, "_ORDERS_PROBE", None)
    monkeypatch.setattr(
        routes_ctrader,
        "_build_registered_handshake_adapter",
        lambda: (
            StubAdapter(),
            {
                "source": "registry",
                "account_id": "a1",
                "name": "Demo account",
                "account": "****6696",
                "broker": "ctrader",
                "environment": "demo",
                "execution_mode": "demo",
                "status": "verified",
            },
        ),
    )
    monkeypatch.setattr(routes_ctrader, "ExecutionAuthorisation", StubAuthorisation)
    monkeypatch.setattr(routes_ctrader, "get_account_monitor", lambda: monitor())
    monkeypatch.setattr(
        routes_ctrader.settings, "ctrader_demo_autotrade_enabled", False
    )
    # Every other gate must be green for the driver opt-in to be the only
    # remaining blocker.
    monkeypatch.setattr(routes_ctrader.settings, "ctrader_execution_enabled", True)
    monkeypatch.setattr(routes_ctrader.settings, "ctrader_api_approved", True)
    monkeypatch.setattr(routes_ctrader.settings, "ctrader_is_demo", True)
    monkeypatch.setattr(routes_ctrader.settings, "execution_layer_enabled", True)
    monkeypatch.setattr(routes_ctrader.settings, "execution_environment", "demo")
    monkeypatch.setattr(routes_ctrader.settings, "ctrader_execution_simulated", False)
    monkeypatch.setattr(routes_ctrader.settings, "broker_routing", "ctrader_only")

    body = client.post("/api/ctrader/handshake").json()
    assert body["ok"] is True
    assert body["orders_submitted"] == 0
    assert body["positions"] == 0
    assert body["account"]["account"].startswith("****")
    assert body["registered_account"]["account_id"] == "a1"

    readiness = client.get("/api/ctrader/readiness").json()
    assert readiness["gates"]["orders_session_verified"] is True
    assert readiness["gates"]["account_verified"] is True
    assert readiness["gates"]["balance_verified"] is True
    assert readiness["gates"]["currency_verified"] is True
    assert readiness["gates"]["equity_verified"] is True
    assert readiness["account_source"] == "orders-session"
    # The separate driver opt-in is still the only blocker.
    assert readiness["blocking"] == ["autotrade_enabled"]
    assert readiness["ready"] is False
