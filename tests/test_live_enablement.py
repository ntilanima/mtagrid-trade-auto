"""AM-1: live trading, MT5 live and cTrader live are *conditioned*, not absent.

The constitution (Article 1.1, AM-1) replaced "live is unrepresentable" with a
ten-condition conjunction implemented once in ``Settings.live_trading_permitted``.
These tests assert four things, per broker where it applies:

1. every single condition is load-bearing — remove one and the deployment
   refuses to boot or the adapter refuses the session;
2. a development/test process can never trade live, at any configuration;
3. the per-account authorisation is a second, independent key;
4. the permanently-absent list still holds (no order route, no funding).
"""

from __future__ import annotations

import base64
import hashlib

import pytest
from pydantic import ValidationError

from app.broker.ctrader_account import parse_trader
from app.broker.ctrader_account_execution import (
    AccountExecutionRefused,
    overlay_for_account,
)
from app.broker.ctrader_protocol import CTraderNotAuthorised
from app.broker.ctrader_session import CTraderAccountSession
from app.broker.errors import LiveTradingRefused
from app.broker.mt5_account import MT5AccountAdapter, mt5_execution_readiness
from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE, LIVE_ENVIRONMENTS, Settings
from app.execution.authorisation import ExecutionAuthorisation
from app.safety import SafetyViolation, safety_status, validate_safety

ACCOUNT_ID = "11111111-2222-3333-4444-555555555555"
MT5_CREDS = {
    "login": "1234567",
    "password": "demo-password-value",
    "server": "EGM Securities-Live",
}


def _key() -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(b"am-1-test").digest()).decode()


#: Everything a staging/production deployment must already satisfy.
PRODUCTION_BASE = dict(
    _env_file=None,
    app_env="production",
    api_auth_enabled=True,
    api_key="k" * 32,
    rate_limit_enabled=True,
    security_headers_enabled=True,
    allowed_hosts="console.example.com",
    database_url="postgresql+psycopg://user:pass@localhost/mtaagrid",
    credential_encryption_key=_key(),
    cors_allowed_origins="https://console.example.com",
)

LIVE_CONDITIONS = dict(
    live_trading_enabled=True,
    execution_layer_enabled=True,
    execution_environment="live",
    live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE,
)


def production(**overrides) -> Settings:
    values = dict(PRODUCTION_BASE)
    values.update(overrides)
    return Settings(**values)


def permitted(**overrides) -> Settings:
    """A deployment that satisfies the conjunction — including the label.

    M0 added the second half: ``TRADING_MODE`` must name live for a live order to be
    possible. Without it, this helper would describe a deployment that is authorised
    for real money while calling itself paper — the audit's P0-1/P0-2 finding, which
    now refuses to boot (``paper_live_conflict_reasons``).
    """

    values = dict(PRODUCTION_BASE)
    values.update(LIVE_CONDITIONS)
    values["trading_mode"] = "live"
    values.update(overrides)
    return Settings(**values)



def mt5_account(**overrides) -> dict:
    values = {
        "id": ACCOUNT_ID,
        "name": "MT5 live",
        "broker": "mt5",
        "environment": "live",
        "execution_mode": "live",
        "symbols": ["EURUSD"],
        "live_trading_authorised": True,
    }
    values.update(overrides)
    return values


class FakeClient:
    """A gateway client that reports whatever environment the test asks for."""

    base_url = "http://gateway.local:8765"

    def __init__(self, *, environment: str = "live", is_demo: bool | None = None) -> None:
        self.environment = environment
        self.is_demo = is_demo
        self.calls: list[tuple[str, dict]] = []

    def start_session(self, account_id, **kwargs):
        self.calls.append(("start_session", {"account_id": account_id, **kwargs}))
        return {"account_id": account_id, "state": "RUNNING"}

    def stop_session(self, account_id):
        self.calls.append(("stop_session", {"account_id": account_id}))
        return {"stopped": True}

    def account(self, account_id):
        row = {
            "login": 1234567,
            "balance": 5000.0,
            "equity": 5010.0,
            "margin": 100.0,
            "margin_free": 4910.0,
            "leverage": 100.0,
            "currency": "USD",
            "server": "EGM Securities-Live",
            "environment": self.environment,
        }
        if self.is_demo is not None:
            row["is_demo"] = self.is_demo
        return row

    def symbols(self, account_id):  # pragma: no cover - not used here
        return []


# ---------------------------------------------------------------------------
# 1. The conjunction itself
# ---------------------------------------------------------------------------


def test_the_full_conjunction_permits_live_trading():
    config = permitted()
    assert config.live_trading_permitted is True
    assert config.live_blocking_reasons == []
    assert config.is_safe is True


def test_the_default_configuration_permits_nothing_and_names_every_gap():
    config = Settings(_env_file=None)
    assert config.live_trading_permitted is False
    assert config.live_blocking_reasons
    assert "APP_ENV" in " ".join(config.live_blocking_reasons)


@pytest.mark.parametrize(
    "dropped",
    [
        {"app_env": "development"},
        {"app_env": "test"},
        {"execution_layer_enabled": False},
        {"execution_environment": "demo"},
        {"live_trading_acknowledgement": ""},
        {"live_trading_acknowledgement": "i accept the risk"},
        {"api_auth_enabled": False},
    ],
)
def test_removing_any_one_condition_refuses_to_boot(dropped):
    """A half-enabled live deployment must not start (AM-1 1.1)."""

    with pytest.raises(ValidationError):
        production(**{**LIVE_CONDITIONS, **dropped})


def test_a_development_process_cannot_trade_live_even_with_every_flag():
    """The production gate outranks every other setting (AM-1 1.4)."""

    for environment in LIVE_ENVIRONMENTS:
        assert permitted(app_env=environment).live_trading_permitted is True
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="development",
            api_auth_enabled=True,
            api_key="k" * 32,
            **LIVE_CONDITIONS,
        )


def test_the_retired_research_flag_is_still_refused():
    with pytest.raises(ValidationError):
        permitted(execution_enabled=True)


def test_safety_validation_and_status_report_the_conjunction():
    status = validate_safety(permitted())
    assert status["live_trading_permitted"] is True
    assert status["live_blocking_reasons"] == []
    assert status["real_money_authorised"] is True

    incomplete = production().model_copy(update={"live_trading_enabled": True})
    with pytest.raises(SafetyViolation):
        validate_safety(incomplete)
    assert safety_status(production())["live_trading_permitted"] is False


def test_the_authorisation_layer_consumes_the_conjunction():
    allowed = ExecutionAuthorisation.from_settings(permitted())
    assert allowed.live_permitted is True
    assert allowed.live_allowed is True
    assert allowed.broker_order_capable is True

    denied = ExecutionAuthorisation.from_settings(production())
    assert denied.live_permitted is False
    assert denied.live_allowed is False


# ---------------------------------------------------------------------------
# 2. MT5 live
# ---------------------------------------------------------------------------


def test_mt5_live_needs_its_own_switch_and_a_real_terminal():
    with pytest.raises(ValidationError):
        permitted(mt5_environment="live", mt5_live_trading_enabled=True)
    with pytest.raises(ValidationError):
        permitted(
            mt5_environment="demo",
            mt5_simulated=False,
            mt5_live_trading_enabled=True,
        )
    config = permitted(
        mt5_enabled=True,
        mt5_environment="live",
        mt5_live_trading_enabled=True,
        mt5_simulated=False,
    )
    assert config.mt5_connector_ready is True


def test_mt5_live_adapter_is_refused_without_the_conjunction():
    with pytest.raises(LiveTradingRefused) as error:
        MT5AccountAdapter(
            mt5_account(), MT5_CREDS, config=production(), client=FakeClient()
        )
    assert error.value.code == "LIVE_ACCOUNT_LOCKED"


def test_mt5_live_adapter_is_refused_without_the_account_authorisation():
    with pytest.raises(LiveTradingRefused) as error:
        MT5AccountAdapter(
            mt5_account(live_trading_authorised=False),
            MT5_CREDS,
            config=permitted(),
            client=FakeClient(),
        )
    assert error.value.code == "LIVE_ACCOUNT_NOT_AUTHORISED"


def test_mt5_live_adapter_connects_when_both_keys_are_present():
    client = FakeClient(environment="live")
    adapter = MT5AccountAdapter(
        mt5_account(), MT5_CREDS, config=permitted(), client=client
    )
    info = adapter.connect()
    assert info.is_demo is False
    assert adapter.environment.value == "live"
    assert client.calls[0][1]["environment"] == "live"


def test_mt5_refuses_a_demo_payload_on_a_live_declaration():
    adapter = MT5AccountAdapter(
        mt5_account(),
        MT5_CREDS,
        config=permitted(),
        client=FakeClient(environment="demo"),
    )
    with pytest.raises(LiveTradingRefused):
        adapter.connect()


def test_mt5_readiness_explains_a_live_account():
    blocked = mt5_execution_readiness(mt5_account(), MT5_CREDS, config=production())
    environment_gate = next(g for g in blocked["gates"] if g["gate"] == "environment")
    assert environment_gate["ok"] is False
    assert "LIVE_TRADING_ENABLED" in environment_gate["detail"]

    allowed = mt5_execution_readiness(
        mt5_account(),
        MT5_CREDS,
        config=permitted(mt5_bridge_url="http://gw", mt5_bridge_token="t" * 20),
    )
    environment_gate = next(g for g in allowed["gates"] if g["gate"] == "environment")
    assert environment_gate["ok"] is True


# ---------------------------------------------------------------------------
# 3. cTrader live
# ---------------------------------------------------------------------------


def test_ctrader_live_needs_the_live_host_and_the_real_orders_session():
    with pytest.raises(ValidationError):
        permitted(ctrader_is_demo=False)  # no live host, still simulated
    config = permitted(
        ctrader_is_demo=False,
        ctrader_host="live.ctraderapi.com",
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_execution_simulated=False,
        ctrader_client_id="client",
        ctrader_client_secret="secret",
        ctrader_access_token="token",
    )
    assert config.ctrader_is_demo is False


def test_ctrader_live_session_is_refused_without_the_conjunction():
    with pytest.raises(LiveTradingRefused):
        CTraderAccountSession(
            {"access_token": "token", "account_id": "1234567"},
            environment="live",
            config=production(),
        )


def test_ctrader_live_execution_overlay_needs_the_account_authorisation():
    credentials = {
        "account_id": "1234567",
        "access_token": "token",
        "client_id": "client",
        "client_secret": "secret",
    }
    with pytest.raises(AccountExecutionRefused) as error:
        overlay_for_account(
            mt5_account(live_trading_authorised=False), credentials, config=permitted()
        )
    assert error.value.code == "LIVE_ACCOUNT_NOT_AUTHORISED"

    overlay = overlay_for_account(mt5_account(), credentials, config=permitted())
    assert overlay.ctrader_is_demo is False
    assert overlay.ctrader_host == "live.ctraderapi.com"


def test_ctrader_trader_payload_must_match_the_declared_environment():
    payload = {"trader": {"ctidTraderAccountId": 1234567, "isLive": True}}
    live = parse_trader(payload, {}, expected_account_id=1234567, environment="live")
    assert live["is_demo"] is False
    assert live["environment"] == "live"

    with pytest.raises(CTraderNotAuthorised):
        parse_trader(payload, {}, expected_account_id=1234567, environment="demo")
    demo_payload = {"trader": {"ctidTraderAccountId": 1234567, "isLive": False}}
    with pytest.raises(CTraderNotAuthorised):
        parse_trader(demo_payload, {}, expected_account_id=1234567, environment="live")


# ---------------------------------------------------------------------------
# 4. The engine worker treats live like a broker mode
# ---------------------------------------------------------------------------


def test_the_worker_acts_on_every_mode_with_an_execution_path():
    from app.engines.worker import EngineWorker

    def worker(mode: str, *, execution: bool = True, adapter: bool = True):
        instance = object.__new__(EngineWorker)
        instance.mode = mode
        instance.execution = object() if execution else None
        instance.adapter = object() if adapter else None
        return instance

    # A paper account behaves like a demo account, so it *acts* — on its own
    # ledger. `reaches_broker` is the question a readiness report must ask.
    assert worker("demo").submits_to_broker is True
    assert worker("demo").reaches_broker is True
    assert worker("live").submits_to_broker is True
    assert worker("live").reaches_broker is True
    assert worker("paper").submits_to_broker is True
    assert worker("paper").reaches_broker is False
    # `disabled` is never given an adapter or an engine, so it cannot act.
    assert worker("disabled", execution=False, adapter=False).submits_to_broker is False
    assert worker("disabled", execution=False, adapter=False).reaches_broker is False
    assert worker("live", execution=False).submits_to_broker is False


# ---------------------------------------------------------------------------
# 5. The permanently-absent list still holds (AM-1 1.9)
# ---------------------------------------------------------------------------


def test_no_http_order_or_funding_route_exists_even_with_live_enabled(client, monkeypatch):
    from app.config import settings as runtime_settings

    monkeypatch.setattr(runtime_settings, "live_trading_enabled", True, raising=False)
    monkeypatch.setattr(runtime_settings, "execution_environment", "live", raising=False)
    for path in ("/api/orders", "/api/execute", "/api/funding", "/api/withdraw"):
        response = client.post(path, json={})
        assert response.status_code == 403, path
        assert response.json()["code"] == "EXECUTION_UNAVAILABLE"
