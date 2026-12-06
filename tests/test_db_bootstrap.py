from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from app.db.bootstrap import prepare_database

_ROOT = Path(__file__).resolve().parent.parent


def test_a_new_nullable_column_is_added_without_quarantining(tmp_path):
    """An additive migration must not move real audit rows out of the way."""

    engine = create_engine(f"sqlite:///{tmp_path / 'additive.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE execution_records ("
                "id INTEGER PRIMARY KEY, client_order_id VARCHAR(64), "
                "broker VARCHAR(16), signal_id VARCHAR(64), symbol VARCHAR(16), "
                "side VARCHAR(8), order_type VARCHAR(8), volume FLOAT, "
                "stop_price FLOAT, target_price FLOAT, status VARCHAR(16), "
                "broker_order_id VARCHAR(32), filled_volume FLOAT, "
                "average_price FLOAT, code VARCHAR(32), message TEXT, "
                "mode VARCHAR(8), request JSON, created_at DATETIME, updated_at DATETIME)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO execution_records (client_order_id, broker, symbol, status) "
                "VALUES ('sg-1', 'mt5', 'EURUSD', 'filled')"
            )
        )

    quarantined = prepare_database(engine)
    assert quarantined == []
    assert "execution_records_legacy_v0" not in inspect(engine).get_table_names()

    columns = {c["name"] for c in inspect(engine).get_columns("execution_records")}
    assert {"commission", "swap", "profit"} <= columns

    # The row survived, and the new cost columns are NULL, not 0.0.
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT client_order_id, status, commission, swap, profit FROM execution_records")
        ).one()
    assert row[0] == "sg-1"
    assert row[1] == "filled"
    assert row[2] is None and row[3] is None and row[4] is None

    # A second boot has nothing left to do.
    assert prepare_database(engine) == []


def test_legacy_tables_are_quarantined_without_name_collisions(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE candles ("
                "id INTEGER PRIMARY KEY, symbol VARCHAR(16), timeframe VARCHAR(8), "
                "timestamp DATETIME, open FLOAT, high FLOAT, low FLOAT, close FLOAT, volume FLOAT)"
            )
        )
        connection.execute(text("CREATE INDEX ix_candles_timestamp ON candles (timestamp)"))
        connection.execute(text("CREATE INDEX ix_candles_symbol ON candles (symbol)"))
        connection.execute(
            text(
                "CREATE TABLE signals ("
                "id INTEGER PRIMARY KEY, symbol VARCHAR(16), direction VARCHAR(8))"
            )
        )
        connection.execute(text("CREATE INDEX ix_signals_symbol ON signals (symbol)"))
        connection.execute(
            text("INSERT INTO candles (symbol, timeframe, timestamp) VALUES ('EURUSD','H1','2024-01-01')")
        )

    quarantined = prepare_database(engine)
    assert set(quarantined) == {"candles", "signals"}

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert {"candles", "signals", "candles_legacy_v0", "signals_legacy_v0"} <= tables
    assert {"backtest_runs", "paper_positions", "paper_trades"} <= tables

    # The legacy row is preserved in the quarantined table.
    with engine.connect() as connection:
        count = connection.execute(text("SELECT COUNT(*) FROM candles_legacy_v0")).scalar_one()
    assert count == 1

    # A second boot is idempotent.
    assert prepare_database(engine) == []


def test_the_m2_snapshot_columns_are_added_in_place_without_quarantine(tmp_path, monkeypatch):
    """A database created before M2 must keep its accounts on next boot.

    The development bootstrap adds missing columns itself (Alembic is the path
    for a controlled deployment).  A non-nullable addition cannot be applied to
    a populated table, so this asserts the M2 columns are nullable and that the
    rows survive.
    """

    from alembic import command
    from alembic.config import Config

    from app.config import settings

    database = tmp_path / "pre_m2.db"
    url = f"sqlite:///{database}"
    monkeypatch.setattr(settings, "database_url", url)
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "0010")

    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO broker_connections (id, name, broker, environment, status, "
                "server, gateway_url, settings, created_at, updated_at) VALUES "
                "('c1', 'ctrader-demo', 'ctrader', 'demo', 'configured', '', '', '{}', "
                "'2026-01-01', '2026-01-01')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO trading_accounts (id, broker_connection_id, owner_scope, name, "
                "broker, environment, account_number, currency, leverage, status, is_enabled, "
                "is_deleted, execution_mode, live_authorisation_state, live_trading_authorised, "
                "live_authorised_by, strategy_key, risk_profile, symbols, timeframes, settings, "
                "verification_detail, created_at, updated_at) VALUES "
                "('a1', 'c1', 'default', 'Kept account', 'ctrader', 'demo', '', 'USD', 0, "
                "'registered', 1, 0, 'paper', 'not_requested', 0, '', 'ema_trend', "
                "'default', '[]', '[]', '{}', '', '2026-01-01', '2026-01-01')"
            )
        )

    quarantined = prepare_database(engine)
    assert quarantined == []
    tables = inspect(engine).get_table_names()
    assert "trading_accounts_legacy_v0" not in tables

    columns = {c["name"] for c in inspect(engine).get_columns("trading_accounts")}
    assert {
        "last_balance",
        "last_equity",
        "last_margin_used",
        "last_snapshot_at",
        "last_snapshot_note",
    } <= columns

    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT name, last_balance, last_snapshot_note FROM trading_accounts")
        ).one()
    assert row[0] == "Kept account"
    assert row[1] is None and row[2] is None

    # A second boot has nothing left to do.
    assert prepare_database(engine) == []


def _foreign_key_targets(engine, table: str) -> set[str]:
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(f'PRAGMA foreign_key_list("{table}")').all()
    return {row[2] for row in rows}


def test_a_quarantined_parent_does_not_leave_children_pointing_at_the_copy(tmp_path):
    """Renaming a parent rewrites its children's foreign keys; repair must undo it.

    This is the failure an upgraded database actually hits: SQLite follows the
    rename, so ``account_credentials`` ends up referencing
    ``trading_accounts_legacy_v0`` and every credential write fails with
    ``FOREIGN KEY constraint failed``.
    """

    from app.db.database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'dangling.db'}")
    Base.metadata.create_all(engine)

    # A credential row that must survive the repair, even though its parent is
    # about to move to the quarantine table.
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO broker_connections (id, name, broker, environment, status, "
                "server, gateway_url, settings, created_at, updated_at) VALUES "
                "('c1', 'ctrader-demo', 'ctrader', 'demo', 'configured', '', '', '{}', "
                "'2026-01-01', '2026-01-01')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO trading_accounts (id, broker_connection_id, owner_scope, name, "
                "broker, environment, account_number, currency, leverage, status, is_enabled, "
                "is_deleted, execution_mode, live_authorisation_state, live_trading_authorised, "
                "live_authorised_by, strategy_key, risk_profile, symbols, timeframes, settings, "
                "verification_detail, created_at, updated_at) VALUES "
                "('a1', 'c1', 'default', 'Kept account', 'ctrader', 'demo', '', 'USD', 0, "
                "'registered', 1, 0, 'paper', 'not_requested', 0, '', 'ema_trend', "
                "'default', '[]', '[]', '{}', '', '2026-01-01', '2026-01-01')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO account_credentials "
                "(account_id, ciphertext, key_version, fields, hint, updated_at, updated_by) "
                "VALUES ('a1', 'mgc1:kept', 1, '[\"access_token\"]', '****kept', "
                "'2026-01-01', 'test')"
            )
        )
        # Mimic what the quarantine path does: SQLite index names are global, so
        # they are dropped before the rename or the new table cannot create its
        # own.  Only the *foreign-key* rewrite is left to be repaired.
        for index in inspect(engine).get_indexes("trading_accounts"):
            if index.get("name") and not index["name"].startswith("sqlite_"):
                connection.execute(text(f'DROP INDEX IF EXISTS "{index["name"]}"'))
        connection.execute(
            text('ALTER TABLE "trading_accounts" RENAME TO "trading_accounts_legacy_v0"')
        )

    # Precondition: the rename dragged the children's foreign keys with it.
    assert "trading_accounts_legacy_v0" in _foreign_key_targets(
        engine, "account_credentials"
    )

    prepared = prepare_database(engine)

    assert prepared == []
    assert _foreign_key_targets(engine, "account_credentials") == {"trading_accounts"}
    assert _foreign_key_targets(engine, "trading_engine_records") == {"trading_accounts"}
    assert "account_credentials_repair_tmp" not in inspect(engine).get_table_names()

    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT account_id, hint, ciphertext FROM account_credentials")
        ).one()
    assert row[0] == "a1"
    assert row[1] == "****kept"
    assert row[2] == "mgc1:kept"

    # The table was rebuilt, so its indexes must have been recreated too.
    expected = {
        index.name for index in Base.metadata.tables["account_credentials"].indexes
    }
    actual = {
        index["name"] for index in inspect(engine).get_indexes("account_credentials")
    }
    assert expected <= actual

    # A second boot has nothing left to repair.
    assert prepare_database(engine) == []



def test_a_non_null_column_with_a_server_default_is_added_in_place(tmp_path):
    """A required column must not quarantine a populated ``users`` table.

    M1b adds ``is_verified`` with ``server_default=1`` precisely so an existing
    account is grandfathered instead of the whole table being moved aside. The
    bootstrap has to render that default into ``ALTER TABLE ADD COLUMN`` or
    SQLite refuses the statement.
    """

    engine = create_engine(f"sqlite:///{tmp_path / 'users_verified.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, "
                "owner_scope VARCHAR(64), email VARCHAR(190), "
                "display_name VARCHAR(80), role VARCHAR(16), password_hash TEXT, "
                "is_active BOOLEAN, failed_logins INTEGER, locked_until DATETIME, "
                "last_login_at DATETIME, created_at DATETIME, updated_at DATETIME)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO users (id, owner_scope, email, role, is_active) "
                "VALUES ('u1', 'default', 'ops@example.com', 'admin', 1)"
            )
        )

    quarantined = prepare_database(engine)
    assert quarantined == []
    tables = inspect(engine).get_table_names()
    assert "users_legacy_v0" not in tables
    assert "auth_verifications" in tables

    columns = {c["name"] for c in inspect(engine).get_columns("users")}
    assert {
        "telegram_chat_id",
        "telegram_username",
        "is_verified",
        "verified_at",
    } <= columns

    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT email, is_verified, telegram_chat_id FROM users")
        ).one()
    assert row[0] == "ops@example.com"
    assert row[1] in (1, True)  # grandfathered as verified
    assert row[2] in ("", None)

    # A second boot has nothing left to do.
    assert prepare_database(engine) == []
