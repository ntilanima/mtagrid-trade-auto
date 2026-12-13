"""Signal provenance and durable signal history.

A signal is only usable if it can be traced: which account it belongs to, which
plan it is, and when it stops being valid.  The strategy layer stays free of
those concerns (a strategy does not know about accounts), so the enrichment
happens here, once, before the signal is reviewed, persisted or submitted.

``persist_signal`` writes the "what was seen" record.  It deliberately does not
commit: the caller owns its transaction and decides whether a persistence
failure may affect the trade.  It never should — the ledger and broker response
are the authoritative record of what happened.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.strategies.base import TradeSignal

__all__ = ["TIMEFRAME_MINUTES", "enrich_signal", "expiry_for", "persist_signal"]

#: One bar's duration per supported timeframe.  A signal is valid for exactly
#: the bar that produced it and the next bar: acting on it after the following
#: bar opens is acting on a plan the market has already moved past.  The signal
#: bar's timestamp is its *open* time, so the close is ``bar_time + 1 bar`` and
#: the validity window ends ``bar_time + 2 bars``.
TIMEFRAME_MINUTES: dict[str, int] = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1_440,
}


def expiry_for(bar_time: datetime, timeframe: str) -> datetime | None:
    """When a signal for ``timeframe`` stops being current.

    The strategy sees a closed bar, so the earliest it can act is that bar's
    close (``bar_time + one bar``).  Giving it the next full bar is the smallest
    window that is not already expired when the engine evaluates the close.
    """

    minutes = TIMEFRAME_MINUTES.get((timeframe or "").strip().upper())
    if minutes is None:
        return None
    return bar_time + timedelta(minutes=2 * minutes)


def enrich_signal(
    signal: TradeSignal,
    *,
    account_id: str = "",
    timeframe: str | None = None,
) -> TradeSignal:
    """Fill the provenance fields the strategy cannot know.

    Existing values are preserved: a strategy that publishes its own id,
    confidence or expiry is not overwritten here.
    """

    frame = (timeframe or signal.timeframe or "").strip().upper()
    identifier = signal.signal_id or (
        f"{signal.strategy}:{signal.symbol}:{frame}:{signal.bar_time.isoformat()}"
    )
    expires = signal.expires_at
    if expires is None:
        expires = expiry_for(signal.bar_time, frame)
    return replace(
        signal,
        signal_id=identifier,
        account_id=signal.account_id or (account_id or ""),
        expires_at=expires,
    )


def persist_signal(
    session: Session,
    *,
    signal: TradeSignal,
    config: Settings,
    source: str,
    approved: bool = False,
    gate_codes: list[str] | None = None,
    risk_lots: float = 0.0,
    risk_amount: float = 0.0,
    execution: str = "AUTOTRADE",
) -> bool:
    """Record one signal for one bar.  Returns ``True`` when a row was added.

    The unique ``(strategy, symbol, timeframe, bar_time)`` constraint is the
    duplicate guard: the same closed bar is evaluated on every tick and must be
    one history row, not one per tick.
    """

    from app.db.models import SignalRecord

    existing = session.execute(
        select(SignalRecord).where(
            SignalRecord.strategy == signal.strategy,
            SignalRecord.symbol == signal.symbol,
            SignalRecord.timeframe == signal.timeframe,
            SignalRecord.bar_time == signal.bar_time,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return False

    version = ""
    try:
        from app.strategies.registry import registry

        if registry.has(signal.strategy):
            version = registry.get(signal.strategy).version
    except Exception:  # noqa: BLE001 - provenance must not block signal history
        version = ""

    session.add(
        SignalRecord(
            strategy=signal.strategy,
            strategy_version=version,
            symbol=signal.symbol,
            timeframe=signal.timeframe,
            direction=signal.direction,
            bar_time=signal.bar_time,
            entry_price=float(signal.entry_price),
            stop_price=float(signal.stop_price),
            target_price=float(signal.target_price),
            reward_risk=float(signal.reward_risk),
            atr=float(signal.atr),
            rsi=float(signal.rsi),
            adx=float(signal.adx),
            reasons=list(signal.reasons),
            approved=bool(approved),
            gate_codes=list(gate_codes or []),
            risk_lots=float(risk_lots or 0.0),
            risk_amount=float(risk_amount or 0.0),
            mode=config.trading_mode,
            execution=execution,
            data_source=source,
        )
    )
    return True
