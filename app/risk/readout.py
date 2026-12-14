"""Daily loss and drawdown readouts for the autotrader panel.

The risk gate remains the only authority on whether a trade may be sent; this
module explains how close each account is to the daily loss limit and how far
equity sits below its high-water mark. Nothing here can approve or block an
order, and nothing is invented: without a reconciled baseline the readout says
"unknown" instead of reporting zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["broker_risk", "panel_risk"]


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def broker_risk(
    broker: str,
    *,
    account: Mapping[str, Any] | None = None,
    daily: Mapping[str, Any] | None = None,
    limit_pct: float = 1.0,
) -> dict[str, Any]:
    """Daily loss and drawdown for one broker account.

    ``daily`` is what reconciliation recorded: the day's opening balance, the
    realised figure derived from the broker's balance, and the peak equity.
    """

    equity = _number((account or {}).get("equity"))
    opening = _number((daily or {}).get("opening_balance"))
    realised = _number((daily or {}).get("realised_pnl"))
    peak = _number((daily or {}).get("peak_equity"))
    trades = int((daily or {}).get("trades_today") or 0)

    known = opening is not None and opening > 0 and realised is not None
    limit = round(opening * limit_pct / 100.0, 2) if known else None
    # Only a loss consumes the limit; a profitable day cannot bank a buffer.
    used = round(max(0.0, -realised), 2) if known else None
    remaining = round(limit - used, 2) if known and limit is not None else None
    used_pct = round(used / limit * 100.0, 2) if known and limit else None

    if not known:
        status = "unknown"
    elif limit is not None and used is not None and used >= limit - 1e-9:
        # Mirrors the gate: it blocks when realised P&L reaches -limit.
        status = "breached"
    else:
        status = "ok"

    if equity is not None and peak is not None and peak > 0:
        drawdown_amount = round(max(0.0, peak - equity), 2)
        drawdown_pct = round(drawdown_amount / peak * 100.0, 2)
        drawdown_known = True
    else:
        drawdown_amount = None
        drawdown_pct = None
        drawdown_known = False

    return {
        "broker": broker,
        "limit_pct": round(float(limit_pct), 4),
        "trades_today": trades,
        "daily": {
            "known": known,
            "opening_balance": None if opening is None else round(opening, 2),
            "realised_pnl": None if realised is None else round(realised, 2),
            "limit": limit,
            "used": used,
            "remaining": remaining,
            "used_pct": used_pct,
            "status": status,
        },
        "drawdown": {
            "known": drawdown_known,
            "equity": None if equity is None else round(equity, 2),
            "peak_equity": None if peak is None else round(peak, 2),
            "amount": drawdown_amount,
            "pct": drawdown_pct,
        },
    }


def panel_risk(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One readout for the whole panel, from per-broker entries."""

    known = [entry for entry in entries if entry["daily"]["known"]]
    limits = [entry["daily"]["limit"] for entry in known if entry["daily"]["limit"]]
    used_values = [entry["daily"]["used"] for entry in known if entry["daily"]["used"] is not None]
    drawdowns = [
        entry for entry in entries if entry["drawdown"]["known"]
    ]

    limit = round(sum(limits), 2) if limits else None
    used = round(sum(used_values), 2) if known and used_values else (0.0 if known else None)
    used_pct = round(used / limit * 100.0, 2) if limit and used is not None else None
    breached = any(entry["daily"]["status"] == "breached" for entry in known)
    worst = max(
        drawdowns, key=lambda entry: entry["drawdown"]["pct"], default=None
    )

    return {
        "daily": {
            "known": bool(known),
            "limit": limit,
            "used": used,
            "remaining": (
                None if limit is None or used is None else round(limit - used, 2)
            ),
            "used_pct": used_pct,
            "status": (
                "breached" if breached else "ok" if known else "unknown"
            ),
            "brokers_measured": len(known),
        },
        "drawdown": {
            "known": bool(drawdowns),
            "amount": None if worst is None else worst["drawdown"]["amount"],
            "pct": None if worst is None else worst["drawdown"]["pct"],
            "broker": None if worst is None else worst["broker"],
        },
    }
