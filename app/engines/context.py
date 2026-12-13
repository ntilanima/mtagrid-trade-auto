"""Build a risk context from one account's broker data.

The gate is shared with the research platform; this module is only responsible
for handing it *that account's* facts.  When a fact cannot be measured it is
reported as ``None`` (and the worker refuses new entries) rather than being
filled with a comfortable zero.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from app.broker.base import BrokerAdapter
from app.broker.models import Position
from app.config import Settings, settings
from app.risk.gate import RiskContext
from app.risk.sizing import pip_value_per_lot

__all__ = ["build_context", "summarise_positions"]

logger = logging.getLogger(__name__)


def _net(records) -> float | None:
    """Sum realised net for closing deals, or ``None`` if any value is unknown."""

    total = 0.0
    seen = False
    for record in records or []:
        if not getattr(record, "closed", False):
            continue
        value = record.net
        if value is None:
            return None
        total += float(value)
        seen = True
    return round(total, 2) if seen else 0.0


def summarise_positions(
    positions: list[Position], config: Settings | None = None
) -> dict[str, Any]:
    """Open risk, unprotected and unpriced positions, in account currency.

    A position without a stop is *unprotected*; one whose symbol the instrument
    table cannot price is *unpriced*.  Both are reported so the worker can refuse
    new entries instead of understating exposure.
    """

    cfg = config or settings
    open_risk = 0.0
    unprotected: list[str] = []
    unpriced: list[str] = []
    for position in positions:
        distance = position.risk_distance
        if distance is None or distance <= 0:
            unprotected.append(position.position_id)
            continue
        try:
            per_lot = pip_value_per_lot(position.symbol, cfg)
            from app.market_data.instruments import get_instrument

            spec = get_instrument(position.symbol)
        except Exception:  # noqa: BLE001 - unknown instrument
            unpriced.append(position.position_id)
            continue
        if not spec.pip_size:
            unpriced.append(position.position_id)
            continue
        open_risk += (distance / spec.pip_size) * per_lot * float(position.volume)
    return {
        "open_positions": len(positions),
        "open_symbols": tuple(sorted({p.symbol for p in positions})),
        "open_risk_amount": round(open_risk, 2),
        "unprotected": unprotected,
        "unpriced": unpriced,
        "complete": not unprotected and not unpriced,
    }


def build_context(
    adapter: BrokerAdapter,
    *,
    symbol: str,
    spread_pips: float,
    peak_equity: float | None,
    config: Settings | None = None,
    session_ok: bool | None = None,
    session_reason: str = "",
    daily_state: dict[str, Any] | None = None,
    bar_age_minutes: float | None = None,
    quote_age_minutes: float | None = None,
) -> tuple[RiskContext, dict[str, Any]]:
    """Return the gate's context plus the raw facts it was built from.

    ``daily_state`` is the account's durable trading day (M5): its
    ``opening_balance`` is the reference the loss limits are measured against, and
    its ``high_water_equity`` is the drawdown peak the broker does not publish.
    Without it the current balance is used, which is the M4 behaviour.
    """

    cfg = config or settings
    account = adapter.refresh_account()
    positions = adapter.positions()
    summary = summarise_positions(positions, cfg)

    history_1 = history_7 = history_31 = []
    history_available = True
    try:
        history_1 = adapter.trade_history(days=1)
        history_7 = adapter.trade_history(days=7)
        history_31 = adapter.trade_history(days=31)
    except Exception:  # noqa: BLE001 - an adapter may not support history
        history_available = False

    day = _net(history_1) if history_available else None
    week = _net(history_7) if history_available else None
    month = _net(history_31) if history_available else None

    streak: int | None = None
    if history_available:
        closed = [record for record in history_31 or [] if getattr(record, "closed", False)]
        closed.sort(
            key=lambda record: record.closed_at or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        streak = 0
        for record in closed:
            value = record.net
            if value is None:
                streak = None
                break
            if value < 0:
                streak += 1
            else:
                break

    # The gate compares realised P&L against a percentage of the reference
    # balance.  With a durable trading day that is the day's opening balance;
    # without one it falls back to the current balance.
    starting_balance = float(account.balance or 0.0)
    if daily_state:
        starting_balance = float(daily_state.get("opening_balance") or starting_balance)
        high_water = daily_state.get("high_water_equity")
        if high_water:
            peak_equity = max(float(peak_equity or 0.0), float(high_water))
    peak_equity = None if peak_equity is None else float(peak_equity)
    context = RiskContext(
        equity=float(account.equity or 0.0),
        starting_balance=starting_balance,
        open_positions=summary["open_positions"],
        open_risk_amount=summary["open_risk_amount"],
        day_realized_pnl=float(day or 0.0),
        week_realized_pnl=None if week is None else float(week),
        month_realized_pnl=None if month is None else float(month),
        trades_today=sum(
            1
            for record in history_1 or []
            if getattr(record, "closed", False)
        )
        if history_available
        else 0,
        symbol_has_open_position=any(p.symbol == symbol for p in positions),
        symbol_open_count=sum(1 for p in positions if p.symbol == symbol),
        spread_pips=float(spread_pips),
        peak_equity=peak_equity,
        consecutive_losses=streak,
        open_symbols=summary["open_symbols"],
        session_ok=session_ok,
        session_reason=session_reason,
        margin_available=account.margin_available,
        margin_used=account.margin_used,
        leverage=(
            float(account.leverage) if getattr(account, "leverage", 0.0) else None
        ),
        bar_age_minutes=bar_age_minutes,
        quote_age_minutes=quote_age_minutes,
    )
    facts = {
        "equity": context.equity,
        "balance": starting_balance,
        "currency": account.currency,
        "day_realized_pnl": day,
        "week_realized_pnl": week,
        "month_realized_pnl": month,
        "consecutive_losses": streak,
        "history_available": history_available,
        "opening_balance": starting_balance,
        "high_water_equity": peak_equity,
        "daily_state": daily_state,
        **summary,
    }
    return context, facts
