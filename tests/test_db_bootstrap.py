from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from app.db.bootstrap import prepare_database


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
