"""Shared test fixtures.

Environment variables are set before any application module is imported so
the settings singleton points at a throwaway database.
"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

_TEST_DIR = Path(tempfile.mkdtemp(prefix="mtaagrid-tests-"))
_TEST_DB = _TEST_DIR / "mtaagrid_test.db"

#: A deterministic, obviously-fake credential key for the suite.  A test needs a
#: real Fernet key to exercise encryption; this one is derived from a fixed
#: string so it is reproducible, and it is never used by a deployment (which
#: refuses to boot without its own key).
import base64 as _base64  # noqa: E402
import hashlib as _hashlib  # noqa: E402

_TEST_CREDENTIAL_KEY = _base64.urlsafe_b64encode(
    _hashlib.sha256(b"mtaagrid-tests-not-a-secret").digest()
).decode("ascii")

os.environ.update(
    {
        "APP_ENV": "test",
        "LOG_JSON": "false",
        "LOG_LEVEL": "WARNING",
        "DATABASE_URL": f"sqlite:///{_TEST_DB}",
        "TRADING_MODE": "paper",
        "LIVE_TRADING_ENABLED": "false",
        "EXECUTION_ENABLED": "false",
        "MARKET_DATA_PROVIDER": "synthetic",
        "ACCOUNT_CURRENCY": "USD",
        "ACCOUNT_BALANCE": "10000",
        "RISK_PER_TRADE_PCT": "0.5",
        "DAILY_LOSS_LIMIT_PCT": "1.0",
        "MAX_DAILY_TRADES": "10",
        "MAX_OPEN_POSITIONS": "3",
        "CTRADER_API_APPROVED": "false",
        # The execution-layer gates are pinned here so a developer's local .env
        # (for example one that enables the demo layer) can never change what the
        # suite asserts. Tests that need the layer enabled override it with
        # monkeypatch, which still wins because it patches the settings object.
        "EXECUTION_LAYER_ENABLED": "false",
        "EXECUTION_ENVIRONMENT": "demo",
        #: M7: a local `.env` that turns supervised cycles on must not change what the
        #: suite asserts. The factory tests that need a supervisor build one explicitly.
        "SUPERVISED_CYCLES_ENABLED": "false",
        "CYCLE_STAGE_TIMEOUT_SECONDS": "5",

        "LIVE_TRADING_ACKNOWLEDGEMENT": "",
        "BROKER_ROUTING": "mt5_only",
        "HYBRID_DUAL_EXECUTION": "false",
        "MT5_SIMULATED": "true",
        "CTRADER_EXECUTION_ENABLED": "false",
        "CTRADER_EXECUTION_SIMULATED": "true",
        # The manual/cycle demo order opt-in is pinned off for the same reason:
        # a local .env that enables demo order submission must not change what
        # the suite asserts.  Tests that need it turn it on explicitly.
        "CTRADER_DEMO_AUTOTRADE_ENABLED": "false",
        # The loop is pinned off for the same reason: enabling it in a local
        # .env must not start a background cycle during a test run, and the
        # settings validator refuses scheduler-on with the driver off.
        "AUTOTRADE_SCHEDULER_ENABLED": "false",
        "AUTOTRADE_INTERVAL_SECONDS": "60",
        "CTRADER_TRANSPORT_ENABLED": "false",
        # Authentication is exercised by dedicated tests that enable it with
        # monkeypatch; the general suite runs unauthenticated, as a local
        # development workstation does.  Rate limiting is off for the same
        # reason: a test run is a burst, not an attack.
        "API_AUTH_ENABLED": "false",
        # User accounts, self-registration and Telegram verification are pinned
        # off for the same reason: a developer's `.env` that enables them — and
        # holds a real bot token — must not change what the suite asserts. The
        # tests that exercise these features set them with monkeypatch.
        "AUTH_USERS_ENABLED": "false",
        "AUTH_JWT_SECRET": "",
        "AUTH_REGISTRATION_ENABLED": "false",
        "AUTH_REGISTRATION_ROLE": "viewer",
        "AUTH_TELEGRAM_VERIFICATION_ENABLED": "false",
        "AUTH_TELEGRAM_LOGIN_REQUIRED": "false",
        "AUTH_TELEGRAM_BOT_TOKEN": "",
        "TELEGRAM_BOT_TOKEN": "",
        "TELEGRAM_CHAT_ID": "",
        "RATE_LIMIT_ENABLED": "false",
        # The host allow-list is a deployed-environment requirement
        # (``app/security.py`` installs ``TrustedHostMiddleware`` when it is set).
        # A test client calls the app as ``testserver``, so a developer's
        # ``ALLOWED_HOSTS`` — required the moment ``APP_ENV`` is staging or
        # production — must not leak into the suite.  Pinned empty for the same
        # reason as authentication above; the tests that exercise it set it.
        "ALLOWED_HOSTS": "",
        # The MT5 connector's default posture the suite asserts: off, with an
        # unset environment and a simulated terminal. A workstation `.env` that
        # switches the connector on (needed to reach a real Windows gateway) must
        # not rewrite what `test_mt5_config.py` proves about a missing value.
        "MT5_ENABLED": "false",
        "MT5_ENVIRONMENT": "unset",
        "MT5_SIMULATED": "true",
        "MT5_BRIDGE_URL": "",
        "MT5_BRIDGE_TOKEN": "",
        "MT5_LIVE_TRADING_ENABLED": "false",
        "CREDENTIAL_ENCRYPTION_KEY": _TEST_CREDENTIAL_KEY,
        "OWNER_SCOPE": "default",
    }
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_process_local_broker_state():
    """Feed verification and the account snapshot are process-local caches."""

    from app.broker.ctrader import FEED_STATE
    from app.broker.ctrader_account import reset_account_monitor

    FEED_STATE.reset()
    reset_account_monitor()
    yield
    FEED_STATE.reset()
    reset_account_monitor()


@pytest.fixture(scope="session")
def app_client():
    from app.main import app

    with TestClient(app) as client:
        yield client


@pytest.fixture(autouse=True)
def _isolate_agent_runs():
    """The agent run store is process-wide; a test must not inherit another's runs."""

    from app.intelligence.review import AGENT_RUN_STORE

    AGENT_RUN_STORE.runs.clear()
    yield
    AGENT_RUN_STORE.runs.clear()


@pytest.fixture()
def clean_db():
    from app.db.database import Base, engine

    #: Import every model before create_all.  Without this, a test module that
    #: imported only one model (test_execution imports ExecutionRecord) created a
    #: schema missing unrelated tables such as ``audit_chain``, and the suite
    #: passed only because an earlier module had happened to create them.
    import app.db.models  # noqa: F401 - registers every table on Base.metadata

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


@pytest.fixture()
def durable_audit_db():
    """Create just the ``audit_chain`` table and empty it around the test."""

    from app.db.database import Base, engine
    from app.db.models import AuditChainRecord

    table = AuditChainRecord.__table__
    Base.metadata.create_all(bind=engine, tables=[table])
    with engine.begin() as connection:
        connection.execute(table.delete())
    try:
        yield table
    finally:
        Base.metadata.drop_all(bind=engine, tables=[table])


@pytest.fixture()
def durable_agent_db():
    """Create just the ``agent_runs`` table, and drop it afterwards.

    Scoped narrow on purpose: the rest of the suite must keep running on a schema
    without the table, so a missing migration stays a covered state.
    """

    from app.db.database import Base, engine
    from app.db.models import AgentRunRecord

    table = AgentRunRecord.__table__
    Base.metadata.create_all(bind=engine, tables=[table])
    with engine.begin() as connection:
        connection.execute(table.delete())
    try:
        yield table
    finally:
        Base.metadata.drop_all(bind=engine, tables=[table])


@pytest.fixture()
def client(app_client, clean_db):
    return app_client


@pytest.fixture()
def session():
    from app.db.database import SessionLocal

    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def candles():
    from app.market_data.synthetic import generate_synthetic_candles

    return generate_synthetic_candles(
        "EURUSD", "H1", limit=1200, end=datetime(2025, 6, 1, tzinfo=timezone.utc)
    )


@pytest.fixture()
def first_signal_frame(candles):
    """Synthetic candles truncated at the first qualifying strategy signal."""

    from app.strategies import EmaTrendStrategy

    strategy = EmaTrendStrategy()
    prepared = strategy.prepare(candles)
    for index in range(len(prepared)):
        if strategy.evaluate(prepared, index) is not None:
            return candles.iloc[: index + 1].reset_index(drop=True)
    raise AssertionError("Synthetic fixture produced no strategy signals")
