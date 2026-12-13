"""Settings centre: persistence, validation, audit, masking and enforcement.

Every test restores the runtime document and the global settings object, so a
change made here cannot leak into another module's expectations.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import SecretStr

from app.broker.mt5 import MT5Adapter
from app.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import AppSetting, SettingsAudit
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.control import InMemoryExecutionControl
from app.execution.engine import ExecutionEngine
from app.execution.state import InMemoryExecutionStore
from app.risk.gate import RiskContext, evaluate_signal
from app.runtime_config.service import RuntimeConfig, runtime
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)
SECRET_TOKEN = "tg-secret-token-value-123"
SECRET_PASSWORD = "mt5-super-secret-password"


def _clear_settings_rows() -> None:
    session = SessionLocal()
    try:
        session.query(AppSetting).delete()
        session.commit()
    finally:
        session.close()


@pytest.fixture(autouse=True)
def isolated_runtime(clean_db):
    """Start every test from defaults and leave the process that way."""

    _clear_settings_rows()
    runtime.pending_restart.clear()
    runtime.pending_reconnect.clear()
    runtime.load()
    yield
    _clear_settings_rows()
    session = SessionLocal()
    try:
        session.query(SettingsAudit).delete()
        session.commit()
    finally:
        session.close()
    runtime.pending_restart.clear()
    runtime.pending_reconnect.clear()
    runtime.load()


def make_signal() -> TradeSignal:
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME,
        entry_price=1.1,
        stop_price=1.0955,
        target_price=1.109,
        atr=0.003,
        rsi=55.0,
        adx=28.0,
        reasons=("settings-test",),
    )


# --- read ---------------------------------------------------------------
def test_an_unset_market_data_section_follows_the_deployment_configuration():
    """A runtime default must not silently reset MARKET_DATA_PROVIDER."""

    _clear_settings_rows()
    cfg = Settings(
        _env_file=None,
        market_data_provider="ctrader",
        ctrader_api_approved=True,
        ctrader_transport_enabled=True,
    )
    local = RuntimeConfig(config=cfg)
    document = local.load()

    assert document.market_data.provider == "ctrader"
    assert cfg.market_data_provider == "ctrader"


def test_settings_document_is_typed_and_complete(client):
    body = client.get("/api/settings").json()

    assert set(body["sections"]) == {
        "general",
        "risk",
        "strategy",
        "market_data",
        "market_universe",
        "sessions",
        "strategy_intelligence",
        "routing",
        "notifications",
        "restrictions",
    }
    risk_fields = body["sections"]["risk"]["fields"]
    # 15 money limits up to M4, plus the three exposure caps M5 added.
    assert len(risk_fields) == 18
    keys = {row["name"] for row in risk_fields}
    assert {
        "max_gross_exposure_pct",
        "max_symbol_exposure_pct",
        "max_currency_exposure_pct",
    } <= keys
    field = next(row for row in risk_fields if row["name"] == "risk_per_trade_pct")
    assert field["value"] == 0.25
    assert field["default"] == 0.25
    assert field["min"] == 0.01 and field["max"] == 5.0
    assert field["label"] and field["help"]
    for section in body["sections"].values():
        for row in section["fields"]:
            assert row["key"] == f"{section['key']}.{row['name']}"
            assert "requires_restart" in row and "requires_reconnect" in row


def test_execution_locked_values_are_reported(client):
    locked = client.get("/api/settings").json()["locked"]
    assert locked["trading_mode"] == "paper"
    assert locked["live_trading_enabled"] is False
    assert locked["execution_enabled"] is False
    assert locked["live_allowed"] is False
    assert locked["hybrid_dual_execution"] is False


# --- write + persistence ------------------------------------------------
def test_an_update_is_persisted_and_reloaded(client):
    response = client.put("/api/settings/risk", json={"risk_per_trade_pct": 0.3})
    assert response.status_code == 200
    assert response.json()["values"]["risk_per_trade_pct"] == 0.3

    # Stored in the database ...
    session = SessionLocal()
    try:
        row = session.get(AppSetting, "risk")
        assert row is not None and row.value["risk_per_trade_pct"] == 0.3
    finally:
        session.close()

    # ... and a brand-new resolver (a restart) sees it.
    fresh = RuntimeConfig()
    fresh.load()
    assert fresh.risk().risk_per_trade_pct == 0.3
    # ... while the running process already applied it.
    assert settings.risk_per_trade_pct == 0.3

    assert client.get("/api/settings").json()["version"] >= 1


def test_reset_restores_the_documented_defaults(client):
    client.put("/api/settings/risk", json={"risk_per_trade_pct": 0.4, "max_daily_trades": 9})
    response = client.post("/api/settings/risk/reset")
    assert response.status_code == 200
    assert response.json()["values"]["risk_per_trade_pct"] == 0.25
    assert settings.risk_per_trade_pct == 0.25
    assert settings.max_daily_trades == 6


def test_a_partial_update_keeps_the_other_fields(client):
    client.put("/api/settings/risk", json={"max_daily_trades": 4})
    values = client.get("/api/settings/effective").json()["values"]["risk"]
    assert values["max_daily_trades"] == 4
    assert values["risk_per_trade_pct"] == 0.25


# --- validation ---------------------------------------------------------
def test_out_of_range_values_are_rejected_with_a_field_error(client):
    response = client.put("/api/settings/risk", json={"risk_per_trade_pct": 99})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "SETTINGS_INVALID"
    assert detail["errors"][0]["field"] == "risk.risk_per_trade_pct"
    # The stored/running value is untouched.
    assert settings.risk_per_trade_pct == 0.25


def test_cross_section_rules_are_enforced(client):
    # daily <= weekly <= monthly
    response = client.put(
        "/api/settings/risk", json={"daily_loss_limit_pct": 5.0, "weekly_loss_limit_pct": 2.0}
    )
    assert response.status_code == 422
    assert any(row["field"] == "risk.weekly_loss_limit_pct" for row in response.json()["detail"]["errors"])

    # per-trade risk cannot exceed total open risk
    response = client.put(
        "/api/settings/risk", json={"risk_per_trade_pct": 2.0, "max_open_risk_pct": 1.0}
    )
    assert response.status_code == 422

    # min R:R cannot exceed the strategy target
    response = client.put("/api/settings/risk", json={"min_reward_risk": 4.0})
    assert response.status_code == 422


def test_safety_controls_are_not_part_of_the_schema(client):
    for payload in (
        {"live_trading_enabled": True},
        {"execution_enabled": True},
        {"execution_layer_enabled": True},
        {"trading_mode": "live"},
        {"hybrid_dual_execution": True},
        {"api_key": "x"},
        {"mt5_password": "x"},
    ):
        response = client.put("/api/settings/risk", json=payload)
        assert response.status_code == 422, payload
        assert response.json()["detail"]["code"] == "UNKNOWN_SETTING"
    assert settings.live_trading_enabled is False
    assert settings.execution_enabled is False


def test_strategy_parameters_are_validated_together(client):
    response = client.put("/api/settings/strategy", json={"ema_fast": 150, "ema_slow": 100})
    assert response.status_code == 422
    assert any("slow EMA" in row["message"] for row in response.json()["detail"]["errors"])

    response = client.put("/api/settings/strategy", json={"rsi_buy_min": 80, "rsi_buy_max": 70})
    assert response.status_code == 422


def test_general_settings_require_a_consistent_watchlist(client):
    response = client.put(
        "/api/settings/general",
        json={"default_symbol": "EURUSD", "watchlist": ["GBPUSD", "USDJPY"]},
    )
    assert response.status_code == 422
    assert any(row["field"] == "general.default_symbol" for row in response.json()["detail"]["errors"])

    ok = client.put(
        "/api/settings/general",
        json={"default_symbol": "GBPUSD", "watchlist": ["GBPUSD", "USDJPY"]},
    )
    assert ok.status_code == 200
    assert settings.default_symbol == "GBPUSD"
    assert settings.symbols == "GBPUSD,USDJPY"


def test_an_unknown_section_is_a_404(client):
    assert client.put("/api/settings/nope", json={}).status_code == 404
    assert client.post("/api/settings/nope/reset").status_code == 404


# --- routing ------------------------------------------------------------
def test_routing_cannot_select_an_unauthorised_broker(client):
    response = client.put("/api/settings/routing", json={"mode": "ctrader_only"})
    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["field"] == "routing.mode"

    for mode in ("research_only", "mt5_only", "hybrid_mt5_primary"):
        assert client.put("/api/settings/routing", json={"mode": mode}).status_code == 200, mode

    assert "routing" in client.get("/api/settings").json()["pending"]["reconnect"]


def test_market_data_cannot_claim_a_provider_it_cannot_reach(client):
    response = client.put("/api/settings/market_data", json={"provider": "ctrader"})
    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["field"] == "market_data.provider"


# --- security -----------------------------------------------------------
def test_settings_require_the_api_key_when_auth_is_enabled(client, monkeypatch):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr("settings-test-key-0123456789"))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    assert client.get("/api/settings").status_code == 401
    assert client.put("/api/settings/risk", json={"risk_per_trade_pct": 0.3}).status_code == 401
    assert (
        client.get("/api/settings", headers={"X-API-Key": "settings-test-key-0123456789"}).status_code
        == 200
    )


def test_secrets_never_appear_in_a_settings_response(client, monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr(SECRET_TOKEN))
    monkeypatch.setattr(settings, "telegram_chat_id", "42")
    monkeypatch.setattr(settings, "mt5_password", SecretStr(SECRET_PASSWORD))
    monkeypatch.setattr(settings, "mt5_login", "88412")
    monkeypatch.setattr(settings, "mt5_server", "EGM-Demo")

    body = client.get("/api/settings").text
    assert SECRET_TOKEN not in body
    assert SECRET_PASSWORD not in body
    assert "88412" not in body  # masked

    brokers = client.get("/api/settings").json()["brokers"]
    assert brokers["mt5"]["credentials_present"] is True
    assert brokers["mt5"]["login_masked"].startswith("****")
    assert "password" not in brokers["mt5"]
    assert "access_token" not in brokers["ctrader"]


def test_audit_records_accepts_and_rejections(client):
    client.put("/api/settings/risk", json={"risk_per_trade_pct": 0.3})
    client.put("/api/settings/risk", json={"risk_per_trade_pct": 99})

    entries = client.get("/api/settings/audit").json()["entries"]
    assert len(entries) >= 2
    assert any(row["validation"] == "ok" and row["new_value"]["risk_per_trade_pct"] == 0.3 for row in entries)
    assert any(row["validation"] == "rejected" for row in entries)
    assert all("actor" in row and "source" in row and "created_at" in row for row in entries)


def test_notification_test_endpoint_never_trades(client):
    body = client.post("/api/settings/notifications/test").json()
    assert body["delivered"] is False  # no token configured in tests
    assert "No trading action" in body["note"]


def test_a_connectivity_test_is_not_recorded_as_a_critical_exception(client):
    """A test message used to reuse ``system_exception``, which is classified critical.

    The Notifications page showed five CRITICAL entries whose message was "settings test
    message: notifications are configured correctly" — a false alarm written by the "check
    notifications work" button, and one that would page somebody once a channel is enabled.
    """

    client.post("/api/settings/notifications/test")

    events = client.get("/api/notifications/events?limit=1").json()["events"]
    newest = events[0]

    assert newest["event"] == "notification_test"
    assert newest["severity"] == "info"
    assert newest["category"] == "system"
    assert "configured correctly" in newest["message"]


def test_a_broker_test_needs_a_registered_account(client):
    """A connection test is still a session, and sessions come from the registry.

    The test used to build an adapter from the deployment environment, so this
    endpoint could report a funded account nobody had registered (AM-4).
    """

    body = client.post("/api/settings/brokers/mt5/test").json()

    assert body["connected"] is False
    assert body["code"] == "ACCOUNT_NOT_REGISTERED"
    assert body["orders_sent"] == 0


def test_broker_test_connects_without_sending_an_order(client):
    body = client.post("/api/settings/brokers/mt5/test").json()
    assert body["orders_sent"] == 0
    if body["connected"]:
        assert body["environment"] == "demo"
        assert body["account"].startswith("****")
    assert client.post("/api/settings/brokers/oanda/test").status_code == 404


# --- enforcement --------------------------------------------------------
def test_runtime_risk_limits_change_what_the_gate_accepts(client):
    assert client.put("/api/settings/risk", json={"max_open_positions": 1}).status_code == 200

    decision = evaluate_signal(
        make_signal(),
        RiskContext(equity=10_000, starting_balance=10_000, open_positions=1),
        settings,
    )
    assert decision.approved is False
    assert "MAX_OPEN_POSITIONS" in decision.codes


def test_monthly_limit_and_per_symbol_cap_are_enforced(client):
    # monthly loss limit (8% default of 10k = 800)
    monthly = evaluate_signal(
        make_signal(),
        RiskContext(equity=10_000, starting_balance=10_000, month_realized_pnl=-900),
        settings,
    )
    assert monthly.approved is False
    assert "MONTHLY_LOSS_LIMIT" in monthly.codes

    # one position per symbol by default, expressed as a configurable count
    per_symbol = evaluate_signal(
        make_signal(),
        RiskContext(equity=10_000, starting_balance=10_000, symbol_open_count=1),
        settings,
    )
    assert per_symbol.approved is False
    assert "MAX_POSITIONS_PER_SYMBOL" in per_symbol.codes

    assert client.put("/api/settings/risk", json={"max_positions_per_symbol": 2}).status_code == 200
    allowed = evaluate_signal(
        make_signal(),
        RiskContext(equity=10_000, starting_balance=10_000, symbol_open_count=1),
        settings,
    )
    assert allowed.approved is True, allowed.reasons


def test_session_filter_is_off_by_default_and_real_when_enabled(client):
    weekday = datetime(2025, 6, 2, 10, 0, tzinfo=timezone.utc)  # Monday 10:00 UTC
    assert runtime.session_ok(weekday)[0] is True

    assert client.put(
        "/api/settings/sessions",
        json={
            "enforce": True,
            "trading_days": [0, 1, 2, 3, 4],
            "window_start_utc": "00:00",
            "window_end_utc": "09:00",
        },
    ).status_code == 200
    assert runtime.session_ok(weekday)[0] is False

    decision = evaluate_signal(
        make_signal(),
        RiskContext(equity=10_000, starting_balance=10_000, session_ok=False, session_reason="test"),
        settings,
    )
    assert decision.approved is False
    assert "TRADING_SESSION" in decision.codes


def test_missing_candle_policy_can_block(client):
    allowed = evaluate_signal(
        make_signal(),
        RiskContext(equity=10_000, starting_balance=10_000, data_gap_count=3, block_on_data_gaps=False),
        settings,
    )
    assert allowed.approved is True
    blocked = evaluate_signal(
        make_signal(),
        RiskContext(equity=10_000, starting_balance=10_000, data_gap_count=3, block_on_data_gaps=True),
        settings,
    )
    assert blocked.approved is False
    assert "DATA_GAPS" in blocked.codes


def test_pause_switch_stops_the_engine_but_cannot_enable_it(client):
    config = settings.model_copy(deep=True)
    config.execution_layer_enabled = True
    config.execution_environment = "demo"
    config.broker_routing = "mt5_only"
    config.mt5_simulated = True

    adapter = MT5Adapter(config)
    adapter.connect()
    engine = ExecutionEngine(
        {"mt5": adapter},
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=InMemoryExecutionControl(),
    )

    assert client.put("/api/settings/restrictions", json={"paused": True}).status_code == 200
    paused = engine.submit(make_signal())
    assert paused.accepted is False
    assert paused.rejections[0].code == "EXECUTION_PAUSED"

    assert client.put("/api/settings/restrictions", json={"paused": False}).status_code == 200
    resumed = engine.submit(make_signal())
    assert resumed.accepted is True


def test_research_only_routing_refuses_broker_orders(client):
    config = settings.model_copy(deep=True)
    config.execution_layer_enabled = True
    config.broker_routing = "mt5_only"
    adapter = MT5Adapter(config)
    adapter.connect()
    engine = ExecutionEngine(
        {"mt5": adapter},
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=InMemoryExecutionControl(),
    )
    assert client.put("/api/settings/routing", json={"mode": "research_only"}).status_code == 200
    report = engine.submit(make_signal())
    assert report.accepted is False
    assert report.rejections[0].code == "RESEARCH_ONLY"


def test_strategy_settings_change_what_the_engine_builds(client):
    from app.strategies.factory import build_strategy

    assert client.put("/api/settings/strategy", json={"ema_fast": 21, "ema_slow": 144}).status_code == 200
    strategy = build_strategy()
    assert strategy.config.ema_fast == 21
    assert strategy.config.ema_slow == 144
    assert strategy.required_history >= 144


def test_accounts_stay_separate_and_are_not_editable_through_settings(client):
    paper = client.get("/api/paper/account").json()
    assert paper["label"] == "PAPER"
    assert paper["simulated"] is True

    document = client.get("/api/settings").json()
    editable = {
        field["name"]
        for section in document["sections"].values()
        for field in section["fields"]
    }
    for forbidden in ("account_balance", "paper_balance", "account_currency"):
        assert forbidden not in editable, forbidden

    accounts = client.get("/api/autotrader").json()["accounts"]
    assert accounts == {}  # nothing connected, so nothing is invented


def test_live_trading_remains_impossible_after_every_settings_change(client):
    for section, payload in (
        ("general", {"default_timeframe": "H4"}),
        ("risk", {"risk_per_trade_pct": 0.2}),
        ("strategy", {"adx_min": 22}),
        ("market_data", {"history_bars": 600}),
        ("sessions", {"enforce": False}),
        ("routing", {"mode": "mt5_only"}),
        ("notifications", {"enabled": True}),
        ("restrictions", {"paused": False}),
    ):
        assert client.put(f"/api/settings/{section}", json=payload).status_code == 200, section

    assert settings.trading_mode == "paper"
    assert settings.live_trading_enabled is False
    assert settings.execution_enabled is False
    authorisation = ExecutionAuthorisation.from_settings(settings)
    assert authorisation.live_allowed is False
    locked = client.get("/api/settings").json()["locked"]
    assert locked["live_allowed"] is False
