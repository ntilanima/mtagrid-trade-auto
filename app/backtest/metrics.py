"""Performance metrics for backtests and paper trading."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime

BARS_PER_YEAR = {
    "M5": 74_880,
    "M15": 24_960,
    "M30": 12_480,
    "H1": 6_240,
    "H4": 1_560,
    "D1": 260,
}


def _max_drawdown(equity_values: Sequence[float]) -> tuple[float, float]:
    peak = -math.inf
    max_dd = 0.0
    max_dd_pct = 0.0
    for value in equity_values:
        peak = max(peak, value)
        if peak <= 0:
            continue
        drawdown = peak - value
        if drawdown > max_dd:
            max_dd = drawdown
            max_dd_pct = 100.0 * drawdown / peak
    return max_dd, max_dd_pct


def _longest_losing_streak(trades: Sequence) -> int:
    longest = current = 0
    for trade in trades:
        if trade.pnl < 0:
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest


def _sharpe(equity_values: Sequence[float], periods_per_year: int) -> float | None:
    if len(equity_values) < 3:
        return None
    returns = []
    for previous, current in zip(equity_values, equity_values[1:], strict=False):
        if previous > 0:
            returns.append((current - previous) / previous)
    if len(returns) < 2:
        return None
    mean = sum(returns) / len(returns)
    variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
    std = math.sqrt(variance)
    if std == 0:
        return None
    return round(mean / std * math.sqrt(periods_per_year), 3)


def compute_metrics(
    trades: Sequence,
    equity_curve: Sequence[dict],
    starting_balance: float,
    timeframe: str,
    bars: int,
    exposure_bars: int = 0,
    blocked_entries: int = 0,
    risk_budget: float | None = None,
    planned_losses: Sequence[float] | None = None,
    planned_loss_ratios: Sequence[float] | None = None,
) -> dict:
    """Summarise a simulated run. All money values are in account currency.

    ``planned_losses``/``planned_loss_ratios`` are the per-trade worst cases the
    risk gate approved and that worst case as a fraction of the per-trade
    budget.  ``max_planned_loss_ratio`` therefore proves whether the configured
    risk budget was respected: it must never exceed 1.0.
    """

    equity_values = [float(point["equity"]) for point in equity_curve] or [starting_balance]
    final_balance = equity_values[-1]
    pnls = [float(trade.pnl) for trade in trades]
    r_values = [float(trade.r_multiple) for trade in trades]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    max_dd, max_dd_pct = _max_drawdown(equity_values)
    net_profit = final_balance - starting_balance

    first_ts = equity_curve[0]["timestamp"] if equity_curve else None
    last_ts = equity_curve[-1]["timestamp"] if equity_curve else None
    cagr = None
    if first_ts and last_ts:
        start = datetime.fromisoformat(first_ts)
        end = datetime.fromisoformat(last_ts)
        days = (end - start).total_seconds() / 86_400.0
        if days >= 1 and starting_balance > 0 and final_balance > 0:
            cagr = round(((final_balance / starting_balance) ** (365.0 / days) - 1) * 100.0, 2)

    profit_factor = round(gross_profit / gross_loss, 3) if gross_loss > 0 else None
    periods_per_year = BARS_PER_YEAR.get(timeframe, 6_240)

    planned = [float(value) for value in (planned_losses or [])]
    ratios = [float(value) for value in (planned_loss_ratios or [])]
    budget_breaches = sum(1 for ratio in ratios if ratio > 1.0 + 1e-9)

    return {
        "bars": bars,
        "total_trades": len(trades),
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate_pct": round(100.0 * len(wins) / len(trades), 2) if trades else 0.0,
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        "net_profit": round(net_profit, 2),
        "return_pct": round(100.0 * net_profit / starting_balance, 2) if starting_balance else 0.0,
        "profit_factor": profit_factor,
        "expectancy": round(sum(pnls) / len(pnls), 4) if pnls else 0.0,
        "expectancy_r": round(sum(r_values) / len(r_values), 4) if r_values else 0.0,
        "average_r": round(sum(r_values) / len(r_values), 4) if r_values else 0.0,
        "average_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "average_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "largest_win": round(max(wins), 2) if wins else 0.0,
        "largest_loss": round(min(losses), 2) if losses else 0.0,
        "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "recovery_factor": round(net_profit / max_dd, 3) if max_dd > 0 else None,
        "longest_losing_streak": _longest_losing_streak(trades),
        "sharpe_annualised": _sharpe(equity_values, periods_per_year)
        if timeframe in BARS_PER_YEAR
        else None,
        "exposure_pct": round(100.0 * exposure_bars / bars, 2) if bars else 0.0,
        "blocked_entries": blocked_entries,
        "risk_budget_per_trade": round(risk_budget, 2) if risk_budget is not None else None,
        "largest_planned_loss": round(max(planned), 2) if planned else None,
        "largest_realized_loss": round(min(losses), 2) if losses else 0.0,
        "max_planned_loss_ratio": round(max(ratios), 4) if ratios else None,
        "risk_budget_breaches": budget_breaches,
        "starting_balance": round(starting_balance, 2),
        "final_balance": round(final_balance, 2),
        "cagr_pct": cagr,
        "note": "Simulated results only. Past performance does not predict future returns.",
    }
