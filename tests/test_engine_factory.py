"""(AM-3) The engine factory wires a broker adapter for demo **and** live.

**The defect this file exists to prevent.** ``build_worker`` carried
``if mode == "demo"`` while :attr:`EngineWorker.submits_to_broker` and the
readiness reports both assumed ``demo`` *and* ``live``. A live account could
satisfy all ten Article 1 conditions, report ``ready: true``, start an engine and
record its signals — because no adapter had been built. Verified before the fix:

    MODE live worker.mode live adapter None execution None submits False

These tests assert four things:

1. a live account's engine is given a broker adapter and would submit;
2. a demo account's engine still is (no regression while fixing live);
3. ``paper``/``disabled`` are never wired, and the refusal for a live account
   without the conjunction or without its own authorisation is **raised** by the
   factory rather than skipped;
4. the readiness report and the factory agree, so a report can no longer say
   ``ready`` for an account whose engine would not submit.
"""

from __future__ import annotations

import base64
import hashlib

import pytest

from app.broker.errors import LiveTradingRefused
from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE, Settings
from app.engines import factory
from app.engines.wiring import BROKER_MODES, engine_wiring

ACCOUNT_ID = "11111111-1111-1111-1111-111111111111"
STRATEGY = "ema_trend_rsi_adx"
CREDS = {
    "login": "1234567",
    "password": "demo-password-value",
    "server": "EGM Securities-Demo",
}


def _key() -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(b"am-3-test").digest()).decode()


def permitted(**overrides) -> Settings:
    """The full Article 1 conjunction, as a staging/production deployment has it."""

    values = dict(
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
        live_trading_enabled=True,
        execution_layer_enabled=True,
        execution_environment="live",
        live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE,
        mt5_bridge_url="http://gateway.local:8765",
        mt5_bridge_token="token-value-1234567890",
    )
    values.update(overrides)
    return Settings(**values)


def engine() -> dict:
    return {
        "id": "engine-1",
        "strategy_key": STRATEGY,
        "symbols": ["EURUSD"],
        "timeframes": ["M5"],
        "interval_seconds": 60,
    }


def account(**overrides) -> dict:
    values = {
        "id": ACCOUNT_ID,
        "name": "EGM demo",
        "broker": "mt5",
        "environment": "demo",
        "execution_mode": "demo",
        "strategy_key": STRATEGY,
        "symbols": ["EURUSD"],
        "timeframes": ["M5"],
        "live_trading_authorised": False,
        "credentials": {"present": True},
    }
    values.update(overrides)
    return values


class FakeAdapter:
    """Stands in for a broker adapter; nothing here touches a network."""


class FakeExecution:
    def __init__(self, adapter, account_id, *, config, strategy, mode="demo"):
        self.adapter = adapter
        self.account_id = account_id
        self.config = config
        self.strategy = strategy
        #: The account's own mode, so a fill is labelled paper or demo rather
        #: than the literal "demo" every row used to carry.
        self.mode = mode


class FakeAccounts:
    def __init__(self, config=None):
        self.config = config

    def get_account(self, account_id):
        return account()

    def get_credentials(self, account_id):
        return dict(CREDS)


class FakeSessions:
    def __init__(self, config=None):
        self.config = config


def _stub_collaborators(
    monkeypatch, config: Settings, *, real_adapter: bool = False
) -> list[str]:
    """Replace every collaborator that could touch a database or a broker.

    ``real_adapter=True`` keeps ``_execution_adapter`` — the gate under test in
    the refusal cases — while still substituting the registry and the sessions.
    """

    import app.accounts
    import app.accounts.session_service
    import app.execution.account_engine

    monkeypatch.setattr(app.accounts, "AccountService", FakeAccounts)
    monkeypatch.setattr(
        app.accounts.session_service, "AccountSessionService", FakeSessions
    )
    monkeypatch.setattr(
        app.execution.account_engine, "AccountExecutionEngine", FakeExecution
    )
    monkeypatch.setattr(factory, "_strategy", lambda resolved, key=None: object())
    monkeypatch.setattr(
        factory,
        "scoped_settings",
        lambda account_id, _config=None: (config, {}),
    )
    built: list[str] = []

    def fake_adapter(account_row, credentials, settings):
        built.append(str(account_row.get("execution_mode")))
        return FakeAdapter()

    if not real_adapter:
        monkeypatch.setattr(factory, "_execution_adapter", fake_adapter)
    return built


# ---------------------------------------------------------------------------
# 1-3. The factory hands a live and a demo engine an adapter, and refuses live
#      accounts at the gate rather than skipping it.
# ---------------------------------------------------------------------------


def test_a_live_engine_is_wired_to_a_broker_adapter(monkeypatch):
    built = _stub_collaborators(monkeypatch, permitted())

    worker = factory.build_worker(
        engine(),
        account(
            environment="live", execution_mode="live", live_trading_authorised=True
        ),
        object(),
    )

    assert built == ["live"]
    assert worker.mode == "live"
    assert worker.adapter is not None
    assert worker.execution is not None
    assert worker.submits_to_broker is True


def test_a_demo_engine_is_still_wired(monkeypatch):
    built = _stub_collaborators(monkeypatch, permitted())

    worker = factory.build_worker(engine(), account(), object())

    assert built == ["demo"]
    assert worker.adapter is not None
    assert worker.execution is not None
    assert worker.submits_to_broker is True


def test_a_paper_engine_is_wired_to_its_ledger_not_a_broker(monkeypatch):
    """A paper account behaves like a demo account — without a broker.

    It gets an adapter and an execution engine, so a signal fills; the adapter
    is the ledger, so `reaches_broker` stays false and no broker builder ran.
    """

    from app.paper.adapter import PaperExecutionAdapter

    built = _stub_collaborators(monkeypatch, permitted())

    worker = factory.build_worker(engine(), account(execution_mode="paper"), object())

    assert built == []  # no broker adapter was constructed
    assert isinstance(worker.adapter, PaperExecutionAdapter)
    assert worker.execution is not None
    assert worker.submits_to_broker is True
    assert worker.reaches_broker is False


def test_a_disabled_engine_is_wired_to_nothing(monkeypatch):
    built = _stub_collaborators(monkeypatch, permitted())

    worker = factory.build_worker(engine(), account(execution_mode="disabled"), object())

    assert built == []
    assert worker.adapter is None
    assert worker.execution is None
    assert worker.submits_to_broker is False


def test_a_live_engine_in_a_test_process_is_refused_not_downgraded(monkeypatch):
    """Article 1.1: the factory must reach the gate, not skip the question."""

    _stub_collaborators(
        monkeypatch, Settings(_env_file=None, app_env="test"), real_adapter=True
    )

    with pytest.raises(LiveTradingRefused) as excinfo:
        factory.build_worker(
            engine(),
            account(
                environment="live",
                execution_mode="live",
                live_trading_authorised=True,
            ),
            object(),
        )
    assert excinfo.value.code == "LIVE_ACCOUNT_LOCKED"


def test_a_live_engine_without_the_account_authorisation_is_refused(monkeypatch):
    _stub_collaborators(monkeypatch, permitted(), real_adapter=True)

    with pytest.raises(LiveTradingRefused) as excinfo:
        factory.build_worker(
            engine(),
            account(
                environment="live",
                execution_mode="live",
                live_trading_authorised=False,
            ),
            object(),
        )
    assert excinfo.value.code == "LIVE_ACCOUNT_NOT_AUTHORISED"


# ---------------------------------------------------------------------------
# 4. One list, three readers: the factory, the worker and the readiness report.
# ---------------------------------------------------------------------------


def test_wiring_is_the_single_list_three_callers_read():
    assert BROKER_MODES == ("demo", "live")
    assert engine_wiring(account(execution_mode="live"))["wires_adapter"] is True
    assert engine_wiring(account(execution_mode="DEMO"))["wires_adapter"] is True
    #: paper is wired (to the ledger) and is *not* a broker mode: two different
    #: questions, two fields, so a readiness report cannot confuse them.
    assert engine_wiring(account(execution_mode="paper"))["wires_adapter"] is True
    assert engine_wiring(account(execution_mode="paper"))["reaches_broker"] is False
    assert engine_wiring(account(execution_mode="disabled"))["wires_adapter"] is False
    assert engine_wiring({})["execution_mode"] == "disabled"


def test_paper_readiness_answers_the_ledger_question_not_the_broker_one():
    """A paper account is executable; the broker reports are the wrong question."""

    from app.paper.readiness import paper_readiness

    report = paper_readiness(account(execution_mode="paper"))
    gates = {row["gate"]: row["ok"] for row in report["gates"]}

    assert report["ready"] is True
    assert report["simulated"] is True
    assert report["reaches_broker"] is False
    assert gates["engine_wiring"] is True
    # Not "missing": a paper fill needs no broker session at all.
    assert gates["broker"] is True
    assert "no broker order" in report["note"]


def test_mt5_readiness_reports_the_wiring_gate_it_cannot_skip():
    from app.broker.mt5_account import mt5_execution_readiness

    cfg = Settings(
        _env_file=None,
        mt5_bridge_url="http://gateway.local:8765",
        mt5_bridge_token="token-value-1234567890",
        execution_layer_enabled=True,
    )
    for mode, expected in (
        ("demo", True),
        ("live", True),
        ("paper", False),
        ("disabled", False),
    ):
        report = mt5_execution_readiness(
            account(execution_mode=mode), CREDS, config=cfg
        )
        gate = next(row for row in report["gates"] if row["gate"] == "engine_wiring")
        assert gate["ok"] is expected, gate
        if not expected:
            assert report["ready"] is False


def test_ctrader_readiness_cannot_say_ready_for_a_paper_account():
    """A paper account with every broker gate open is still not trading."""

    from app.broker.ctrader_account_execution import execution_readiness

    cfg = Settings(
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
    creds = {
        "client_id": "account-client-id",
        "client_secret": "account-client-secret",
        "access_token": "account-access-token",
        "account_id": "987654",
    }
    report = execution_readiness(
        account(broker="ctrader", execution_mode="paper"),
        creds,
        config=cfg,
        symbols={"EURUSD": 1},
    )

    assert report["ready"] is False
    gate = next(row for row in report["gates"] if row["gate"] == "engine_wiring")
    assert gate["ok"] is False
    assert "paper" in gate["detail"]
