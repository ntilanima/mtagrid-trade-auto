"""Serialization helpers shared by API routers."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
from fastapi import HTTPException

from app.db.models import SignalRecord
from app.market_data.instruments import normalise_symbol, normalise_timeframe


def utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def iso(value: datetime | None) -> str | None:
    moment = utc(value)
    return moment.isoformat() if moment else None


def resolve_instrument(symbol: str, timeframe: str) -> tuple[str, str]:
    try:
        return normalise_symbol(symbol), normalise_timeframe(timeframe)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def frame_records(frame: pd.DataFrame) -> list[dict]:
    return [
        {
            "timestamp": row.timestamp.isoformat(),
            "open": float(row.open),
            "high": float(row.high),
            "low": float(row.low),
            "close": float(row.close),
            "volume": float(row.volume),
            "source": row.source,
        }
        for row in frame.itertuples(index=False)
    ]


def signal_payload(record: SignalRecord) -> dict:
    codes = list(record.gate_codes or [])
    return {
        "id": record.id,
        "strategy": record.strategy,
        "symbol": record.symbol,
        "timeframe": record.timeframe,
        "direction": record.direction,
        "bar_time": iso(record.bar_time),
        "entry_price": record.entry_price,
        "stop_price": record.stop_price,
        "target_price": record.target_price,
        "reward_risk": record.reward_risk,
        "atr": record.atr,
        "rsi": record.rsi,
        "adx": record.adx,
        "reasons": record.reasons,
        "approved": record.approved,
        # A persisted signal always exists, so it is APPROVED or BLOCKED; only a
        # live gate evaluation can return NO_SIGNAL.
        "status": "APPROVED" if record.approved else "BLOCKED",
        "display_code": "APPROVED" if record.approved else (codes[0] if codes else "BLOCKED"),
        "gate_codes": record.gate_codes,
        "risk_lots": record.risk_lots,
        "risk_amount": record.risk_amount,
        "mode": record.mode,
        "execution": record.execution,
        "data_source": record.data_source,
        "created_at": iso(record.created_at),
        "label": "PAPER" if record.mode == "paper" else "RESEARCH",
    }
