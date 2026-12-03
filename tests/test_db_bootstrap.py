from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from app.db.bootstrap import prepare_database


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
