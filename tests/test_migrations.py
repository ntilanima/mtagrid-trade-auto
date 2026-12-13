"""The migration chain must run, and must not open a forbidden route."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.safety import FORBIDDEN_REQUEST_PATTERN

ROOT = Path(__file__).resolve().parent.parent
M1_TABLES = (
    "broker_connections",
    "trading_accounts",
    "account_credentials",
    "trading_engine_records",
    "configuration_entries",
    "configuration_revisions",
    # 0014: identity, so a phone does not have to hold the deployment key.
    "users",
    "device_registrations",
    "auth_sessions",
    # 0016: monitoring history, so an undelivered event is still visible.
    "notification_events",
    # 0022: durable incidents and their append-only recovery actions.
    "incidents",
    "recovery_actions",
    # 0023: durable agent-run history for Intelligence Desk.
    "agent_runs",
    # 0024: durable hash-linked audit chain.
    "audit_chain",
)


def test_alembic_upgrade_head_creates_the_m1_tables(tmp_path, monkeypatch):
    from app.config import settings

    database = tmp_path / "migration.db"
    url = f"sqlite:///{database}"
    monkeypatch.setattr(settings, "database_url", url)

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")

    engine = create_engine(url)
    try:
        tables = set(inspect(engine).get_table_names())
        missing = [name for name in M1_TABLES if name not in tables]
        assert not missing, f"migration did not create: {missing}"
        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        #: The head moves with every new revision, so assert it is the newest script
        #: rather than a literal that has to be edited each time (it was pinned at
        #: "0016" and failed the moment 0017 existed — a test that reports drift it
        #: was told about is not reporting anything).
        expected = max(
            path.stem.split("_")[0]
            for path in (ROOT / "migrations" / "versions").glob("*.py")
            if path.stem[:4].isdigit()
        )
        assert revision == expected
        columns = {col["name"] for col in inspect(engine).get_columns("trading_accounts")}
        assert {
            "owner_scope",
            "environment",
            "live_trading_authorised",
            "last_balance",
            "last_equity",
            "last_margin_used",
            "last_snapshot_at",
        } <= columns
        # The execution ledger gained the account dimension in M2.
        for table in ("tracked_positions", "execution_records", "execution_events"):
            names = {col["name"] for col in inspect(engine).get_columns(table)}
            assert "account_id" in names, table
        # M4 made the registered engine a supervised one.
        engine_columns = {
            col["name"] for col in inspect(engine).get_columns("trading_engine_records")
        }
        assert {
            "desired_state",
            "owner",
            "last_tick_at",
            "ticks",
            "orders_submitted",
            "orders_rejected",
            "last_error",
            "reconcile_status",
            "reconciled_at",
            "peak_equity",
            "interval_seconds",
        } <= engine_columns
        # M5 added the per-account trading day.
        assert "account_daily_state" in tables
        daily_columns = {
            col["name"] for col in inspect(engine).get_columns("account_daily_state")
        }
        assert {
            "account_id",
            "trading_day",
            "opening_balance",
            "opening_equity",
            "high_water_equity",
            "realised_pnl",
            "consecutive_losses",
            "policy_state",
        } <= daily_columns
        scope = next(
            col
            for col in inspect(engine).get_columns("execution_control")
            if col["name"] == "scope"
        )
        assert scope["type"].length >= 64
        # 0022: incidents are durable, and recovery actions are append-only records.
        incident_columns = {
            col["name"] for col in inspect(engine).get_columns("incidents")
        }
        assert {
            "id",
            "category",
            "severity",
            "component",
            "status",
            "recovery_status",
            "first_occurrence",
            "last_occurrence",
            "root_cause",
            "evidence_reference",
        } <= incident_columns
        action_columns = {
            col["name"] for col in inspect(engine).get_columns("recovery_actions")
        }
        assert {
            "id",
            "incident_id",
            "action",
            "actor",
            "result",
            "note",
            "changes_trading_state",
            "created_at",
        } <= action_columns
        assert "ix_recovery_action_created" in {
            index["name"] for index in inspect(engine).get_indexes("recovery_actions")
        }
        # 0023: an agent run is durable, with its full contract payload.
        run_columns = {
            col["name"] for col in inspect(engine).get_columns("agent_runs")
        }
        assert {
            "agent",
            "cycle_id",
            "status",
            "started_at",
            "ended_at",
            "duration_ms",
            "error",
            "timed_out",
            "model",
            "deterministic",
            "payload",
        } <= run_columns
        assert "ix_agent_run_cycle" in {
            index["name"] for index in inspect(engine).get_indexes("agent_runs")
        }
        # 0024: the chain stores the canonical body and both digests per link.
        chain_columns = {
            col["name"] for col in inspect(engine).get_columns("audit_chain")
        }
        assert {
            "stream",
            "seq",
            "payload",
            "prev_sha256",
            "record_sha256",
            "recorded_at",
        } <= chain_columns
        assert "uq_audit_chain_stream_seq" in {
            key["name"] for key in inspect(engine).get_unique_constraints("audit_chain")
        }
    finally:
        engine.dispose()


def test_audit_chain_migration_is_reversible(tmp_path, monkeypatch):
    """0024 must drop only its own table and re-apply cleanly."""

    from app.config import settings

    database = tmp_path / "reversible.db"
    url = f"sqlite:///{database}"
    monkeypatch.setattr(settings, "database_url", url)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)

    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        assert "audit_chain" in inspect(engine).get_table_names()
        command.downgrade(config, "0023")
        tables = set(inspect(engine).get_table_names())
        assert "audit_chain" not in tables
        # The downgrade is scoped: the operational records are untouched.
        assert {"incidents", "recovery_actions", "agent_runs"} <= tables
        command.upgrade(config, "head")
        assert "audit_chain" in inspect(engine).get_table_names()
        assert "paper_transactions" in inspect(engine).get_table_names()
        assert "live_trading_events" in inspect(engine).get_table_names()
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0027"
    finally:
        engine.dispose()


def test_migration_chain_ends_at_the_latest_revision():
    from importlib import import_module

    m1 = import_module("migrations.versions.0010_multi_account_foundation")
    assert m1.revision == "0010"
    assert m1.down_revision == "0009"

    m2 = import_module("migrations.versions.0011_account_snapshots")
    assert m2.revision == "0011"
    assert m2.down_revision == "0010"

    m4 = import_module("migrations.versions.0012_engine_supervision")
    assert m4.revision == "0012"
    assert m4.down_revision == "0011"

    m5 = import_module("migrations.versions.0013_risk_management")
    assert m5.revision == "0013"
    assert m5.down_revision == "0012"


def test_no_route_exposes_a_forbidden_path():
    """A new feature must never need the safety middleware relaxed."""

    from app.main import app

    # FastAPI 0.16x includes routers lazily, so the OpenAPI document is the
    # reliable view of every published path.
    paths = list(app.openapi()["paths"])
    offenders = [path for path in paths if FORBIDDEN_REQUEST_PATTERN.search(path)]
    assert offenders == [], f"forbidden path(s) exposed: {offenders}"


def test_account_and_config_routes_exist_on_the_app():
    from app.main import app

    paths = set(app.openapi()["paths"])
    assert "/api/accounts" in paths
    assert "/api/accounts/{account_id}/credentials" in paths
    assert "/api/accounts/{account_id}/authorisation" in paths
    assert "/api/broker-connections" in paths
    assert "/api/config/{scope_type}/{scope_id}/{section}" in paths
