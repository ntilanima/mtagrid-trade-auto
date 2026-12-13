"""Candle persistence.

Storage protects a critical invariant: a stored series never mixes synthetic
data with real data.  Incremental syncs upsert by ``(symbol, timeframe,
timestamp)`` and keep every existing bar untouched unless the provider sends
a newer revision of it.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import CandleRecord
from app.market_data.base import DataSourceConflict
from app.market_data.instruments import normalise_symbol, normalise_timeframe


def is_synthetic_source(source: str) -> bool:
    lowered = (source or "").lower()
    return "synthetic" in lowered or "mock" in lowered or "test" in lowered


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def series_source(session: Session, symbol: str, timeframe: str) -> str | None:
    return session.execute(
        select(CandleRecord.source)
        .where(CandleRecord.symbol == symbol, CandleRecord.timeframe == timeframe)
        .limit(1)
    ).scalar_one_or_none()


def upsert_candles(
    session: Session,
    frame: pd.DataFrame,
    symbol: str,
    timeframe: str,
    source: str,
) -> dict:
    """Insert new bars and update revised ones. Returns insert/update counts."""

    symbol = normalise_symbol(symbol)
    timeframe = normalise_timeframe(timeframe)
    if frame is None or frame.empty:
        return {"inserted": 0, "updated": 0}

    existing_source = series_source(session, symbol, timeframe)
    if existing_source is not None and existing_source != source:
        if is_synthetic_source(existing_source) != is_synthetic_source(source):
            raise DataSourceConflict(
                f"{symbol} {timeframe} already stores {existing_source!r} data. "
                f"Refusing to mix it with {source!r}. Purge the series or use a separate database."
            )
        raise DataSourceConflict(
            f"{symbol} {timeframe} already stores source {existing_source!r}, not {source!r}."
        )

    start = _as_utc(pd.Timestamp(frame["timestamp"].min()).to_pydatetime())
    end = _as_utc(pd.Timestamp(frame["timestamp"].max()).to_pydatetime())
    rows = session.execute(
        select(CandleRecord).where(
            CandleRecord.symbol == symbol,
            CandleRecord.timeframe == timeframe,
            CandleRecord.timestamp >= start,
            CandleRecord.timestamp <= end,
        )
    ).scalars().all()
    existing = {_as_utc(row.timestamp): row for row in rows}

    synthetic = is_synthetic_source(source)
    updated = 0
    pending: list[dict] = []
    for record in frame.itertuples(index=False):
        timestamp = _as_utc(pd.Timestamp(record.timestamp).to_pydatetime())
        payload = {
            "open": float(record.open),
            "high": float(record.high),
            "low": float(record.low),
            "close": float(record.close),
            "volume": float(getattr(record, "volume", 0.0) or 0.0),
        }
        row = existing.get(timestamp)
        if row is None:
            pending.append(
                {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "timestamp": timestamp,
                    "source": source,
                    "is_synthetic": synthetic,
                    "ingested_at": datetime.now(timezone.utc),
                    **payload,
                }
            )
        else:
            changed = any(abs(getattr(row, key) - value) > 1e-12 for key, value in payload.items())
            if changed:
                for key, value in payload.items():
                    setattr(row, key, value)
                updated += 1

    _insert_ignoring_conflicts(session, pending)
    session.flush()
    stored = session.execute(
        select(func.count(CandleRecord.id)).where(
            CandleRecord.symbol == symbol,
            CandleRecord.timeframe == timeframe,
            CandleRecord.timestamp >= start,
            CandleRecord.timestamp <= end,
        )
    ).scalar_one()
    inserted = max(0, int(stored) - len(existing))
    return {"inserted": inserted, "updated": updated}


def _insert_ignoring_conflicts(session: Session, rows: list[dict]) -> None:
    """Insert rows, tolerating a concurrent writer that got there first.

    Two requests can sync the same symbol at the same time (the dashboard does
    exactly that).  Both read "these bars are missing", both try to insert, and
    the second one violates ``uq_candle_bar``.  A plain ``session.add`` would
    surface that race as a 500; the dialect's ``ON CONFLICT DO NOTHING`` makes
    the second writer a no-op instead, which is the correct outcome: the bar is
    stored once, unchanged.

    """

    if not rows:
        return 0
    table = CandleRecord.__table__
    dialect = getattr(getattr(session, "bind", None), "dialect", None)
    name = getattr(dialect, "name", "sqlite")
    statement = None
    if name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert

        statement = dialect_insert(table)
    elif name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert

        statement = dialect_insert(table)
    if statement is None:  # pragma: no cover - other dialects keep the simple path
        for row in rows:
            session.add(CandleRecord(**row))
        return
    statement = statement.on_conflict_do_nothing(
        index_elements=["symbol", "timeframe", "timestamp"]
    )
    session.execute(statement, rows)


def load_candles(
    session: Session,
    symbol: str,
    timeframe: str,
    limit: int | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> pd.DataFrame:
    """Load stored candles oldest-first, with source metadata per row."""

    symbol = normalise_symbol(symbol)
    timeframe = normalise_timeframe(timeframe)
    stmt = select(CandleRecord).where(
        CandleRecord.symbol == symbol, CandleRecord.timeframe == timeframe
    )
    if start is not None:
        stmt = stmt.where(CandleRecord.timestamp >= _as_utc(start))
    if end is not None:
        stmt = stmt.where(CandleRecord.timestamp <= _as_utc(end))

    if limit is not None:
        stmt = stmt.order_by(CandleRecord.timestamp.desc()).limit(limit)
        rows = list(reversed(session.execute(stmt).scalars().all()))
    else:
        rows = list(session.execute(stmt.order_by(CandleRecord.timestamp.asc())).scalars().all())

    if not rows:
        return pd.DataFrame(
            columns=[
                "timestamp",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "symbol",
                "timeframe",
                "source",
                "ingested_at",
                "is_synthetic",
            ]
        )

    return pd.DataFrame(
        {
            "timestamp": pd.to_datetime([row.timestamp for row in rows], utc=True),
            "open": [row.open for row in rows],
            "high": [row.high for row in rows],
            "low": [row.low for row in rows],
            "close": [row.close for row in rows],
            "volume": [row.volume for row in rows],
            "symbol": [row.symbol for row in rows],
            "timeframe": [row.timeframe for row in rows],
            "source": [row.source for row in rows],
            "ingested_at": pd.to_datetime(
                [row.ingested_at for row in rows], utc=True
            ),
            "is_synthetic": [bool(row.is_synthetic) for row in rows],
        }
    )


def latest_candle_time(session: Session, symbol: str, timeframe: str) -> datetime | None:
    value = session.execute(
        select(CandleRecord.timestamp)
        .where(CandleRecord.symbol == symbol, CandleRecord.timeframe == timeframe)
        .order_by(CandleRecord.timestamp.desc())
        .limit(1)
    ).scalar_one_or_none()
    return _as_utc(value) if value is not None else None


def count_candles(session: Session, symbol: str, timeframe: str) -> int:
    return int(
        session.execute(
            select(CandleRecord.id).where(
                CandleRecord.symbol == symbol, CandleRecord.timeframe == timeframe
            )
        ).all().__len__()
    )


def delete_series(session: Session, symbol: str, timeframe: str) -> int:
    result = session.execute(
        delete(CandleRecord).where(
            CandleRecord.symbol == symbol, CandleRecord.timeframe == timeframe
        )
    )
    session.flush()
    return int(result.rowcount or 0)
