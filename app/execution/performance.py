"""Realised performance for a broker account, from the execution ledger.

A broker account's equity curve is **not** reconstructable from this process:
deposits, withdrawals, deals placed in the terminal by hand and broker-side
corporate actions all move the balance without leaving a row here. So this
module does not draw one. It sums what the broker reported for positions this
application actually closed, and says so.

Two rules follow the rest of the codebase:

* ``None`` means "the broker did not report it" and is never rendered as zero;
* a ratio over an empty sample is ``None``, not ``0.0`` — ``0.00%`` win rate
  reads as a measured result when nothing was measured.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from app.execution.state import LedgerEntry

__all__ = ["REALISED_NOTE", "summarise_realised"]

#: Shown next to the numbers, not buried in documentation.
REALISED_NOTE = (
    "Summed from positions this application closed, using the money the broker "
    "reported. Deposits, withdrawals, manually placed deals and still-open "
    "positions are not included, so this is not an account equity curve."
)


def _net(entry: LedgerEntry) -> float | None:
    """Realised money for one closed position, or ``None`` if not reported.

    Commission and swap are only added when the profit itself is known: a
    commission sum without its profit describes a trade whose result is unknown.
    """

    if entry.profit is None:
        return None
    total = float(entry.profit)
    total += float(entry.commission or 0.0)
    total += float(entry.swap or 0.0)
    return round(total, 2)


def _ordered(entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
    return sorted(entries, key=lambda entry: entry.updated_at or datetime.min)


def summarise_realised(
    entries: Sequence[LedgerEntry],
    *,
    currency: str | None = None,
    opening_balance: float | None = None,
) -> dict[str, Any]:
    """Summarise closed reservations for one account.

    ``opening_balance`` is the day's opening balance when it is known; it is
    only used to express the realised drawdown as a percentage, because that
    percentage needs a denominator this module would otherwise have to invent.
    """

    ordered = _ordered(entries)
    reported: list[tuple[LedgerEntry, float]] = []
    incomplete = 0
    for entry in ordered:
        net = _net(entry)
        if net is None:
            continue
        if entry.commission is None or entry.swap is None:
            incomplete += 1
        reported.append((entry, net))

    values = [net for _, net in reported]
    wins = [net for net in values if net > 0]
    losses = [net for net in values if net < 0]
    gross_profit = round(sum(wins), 2) if wins else None
    gross_loss = round(abs(sum(losses)), 2) if losses else None

    curve: list[dict[str, Any]] = []
    running = 0.0
    peak = 0.0
    worst_gap = 0.0
    for entry, net in reported:
        running = round(running + net, 2)
        peak = max(peak, running)
        worst_gap = max(worst_gap, peak - running)
        curve.append(
            {
                "label": _label(entry.updated_at),
                "value": running,
                "at": entry.updated_at.isoformat() if entry.updated_at else None,
                "client_order_id": entry.client_order_id,
                "symbol": entry.symbol,
            }
        )

    buckets: dict[str, float] = defaultdict(float)
    for entry, net in reported:
        buckets[_day(entry.updated_at)] += net
    daily = [
        {"label": day[5:], "value": round(value, 2), "date": day}
        for day, value in sorted(buckets.items())
    ][-8:]

    denominator = float(opening_balance) if opening_balance else 0.0
    return {
        "currency": currency,
        "closed_positions": len(ordered),
        "reported_positions": len(reported),
        "unreported_positions": len(ordered) - len(reported),
        "costs_incomplete": incomplete,
        "net_realised": round(sum(values), 2) if values else None,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        # A profit factor needs a loss to divide by; with none, it is undefined
        # rather than infinite, and the console renders an em dash.
        "profit_factor": (
            round(gross_profit / gross_loss, 3)
            if gross_profit is not None and gross_loss
            else None
        ),
        "win_rate_pct": (
            round(100.0 * len(wins) / len(values), 2) if values else None
        ),
        "average_win": round(sum(wins) / len(wins), 2) if wins else None,
        "average_loss": round(sum(losses) / len(losses), 2) if losses else None,
        "best": round(max(values), 2) if values else None,
        "worst": round(min(values), 2) if values else None,
        "max_drawdown": round(worst_gap, 2) if reported else None,
        "max_drawdown_pct": (
            round(worst_gap / denominator * 100.0, 2)
            if reported and denominator > 0
            else None
        ),
        "curve": curve,
        "daily": daily,
        "note": REALISED_NOTE,
    }


def _label(value: datetime | None) -> str:
    return value.strftime("%m-%d") if value else "—"


def _day(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d") if value else "unknown"
