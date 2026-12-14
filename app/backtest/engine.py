"""Event-driven historical backtester.

Rules that keep results honest:

* a signal is generated on a **closed** bar and filled at the **next** bar's
  open, so no future bar can influence the decision;
* spread is paid on entry and exit;
* when a bar touches both stop and target, the stop is assumed to fill first
  (conservative assumption);
* gaps through the stop fill at the gap price, not the stop price;
* the same risk gate used by paper trading is applied to every entry.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime

import pandas as pd

from app.backtest.metrics import compute_metrics
from app.config import Settings, settings
from app.market_data.instruments import get_instrument, normalise_symbol, normalise_timeframe
from app.risk.gate import RiskContext, evaluate_signal
from app.risk.sizing import quote_to_account_rate
from app.strategies.base import Strategy, TradeSignal


class BacktestError(ValueError):
    """Raised when a backtest cannot be run with the supplied data."""


@dataclass(frozen=True)
class BacktestTrade:
    direction: str
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    stop_price: float
    target_price: float
    lots: float
    pnl: float
    r_multiple: float
    fees: float
    exit_reason: str
    label: str = "PAPER_BACKTEST"

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["entry_time"] = self.entry_time.isoformat()
        payload["exit_time"] = self.exit_time.isoformat()
        for key in ("entry_price", "exit_price", "stop_price", "target_price", "pnl", "r_multiple", "fees"):
            payload[key] = round(float(payload[key]), 6)
        return payload


@dataclass
class BacktestResult:
    symbol: str
    timeframe: str
    strategy: str
    data_source: str
    bars: int
    starting_balance: float
    final_balance: float
    metrics: dict
    trades: list[BacktestTrade]
    equity_curve: list[dict]
    params: dict
    starting_balance_source: str = "config"

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "strategy": self.strategy,
            "data_source": self.data_source,
            "bars": self.bars,
            "starting_balance": round(self.starting_balance, 2),
            "starting_balance_source": self.starting_balance_source,
            "final_balance": round(self.final_balance, 2),
            "metrics": self.metrics,
            "trades": [trade.to_dict() for trade in self.trades],
            "equity_curve": self.equity_curve,
            "params": self.params,
            "paper_account_modified": False,
            "label": "PAPER_BACKTEST",
            "execution": "NONE (simulation only)",
        }


def _exit_for_bar(
    direction: str,
    stop: float,
    target: float,
    bar: pd.Series | Mapping[str, float],
    half_spread: float,
) -> tuple[float | None, str | None]:
    open_price = float(bar["open"])
    high = float(bar["high"])
    low = float(bar["low"])

    if direction == "BUY":
        if open_price <= stop:
            return open_price - half_spread, "STOP_LOSS_GAP"
        if low <= stop:
            return stop - half_spread, "STOP_LOSS"
        if open_price >= target:
            return open_price - half_spread, "TAKE_PROFIT_GAP"
        if high >= target:
            return target - half_spread, "TAKE_PROFIT"
    else:
        if open_price >= stop:
            return open_price + half_spread, "STOP_LOSS_GAP"
        if high >= stop:
            return stop + half_spread, "STOP_LOSS"
        if open_price <= target:
            return open_price + half_spread, "TAKE_PROFIT_GAP"
        if low <= target:
            return target + half_spread, "TAKE_PROFIT"
    return None, None


def run_backtest(
    frame: pd.DataFrame,
    strategy: Strategy,
    config: Settings | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
    starting_balance: float | None = None,
    spread_pips: float | None = None,
    commission_per_lot: float | None = None,
) -> BacktestResult:
    cfg = config or settings
    if frame is None or frame.empty:
        raise BacktestError("No candles supplied for the backtest")

    symbol = normalise_symbol(symbol or str(frame["symbol"].iloc[0]))
    timeframe = normalise_timeframe(timeframe or str(frame["timeframe"].iloc[0]))
    instrument = get_instrument(symbol)

    prepared = strategy.prepare(frame)
    if len(prepared) <= strategy.required_history + 1:
        raise BacktestError(
            f"Need more than {strategy.required_history + 1} bars for {strategy.name}; got {len(prepared)}"
        )

    spread_pips = cfg.backtest_spread_pips if spread_pips is None else float(spread_pips)
    commission = (
        cfg.backtest_commission_per_lot if commission_per_lot is None else float(commission_per_lot)
    )
    # One resolved value drives the arithmetic, the risk gate and the report, so
    # the displayed starting balance, the metrics and the final balance can
    # never drift apart.  A backtest never reads or writes the paper account.
    starting_balance_source = "request" if starting_balance is not None else "config"
    initial_balance = float(
        starting_balance if starting_balance is not None else cfg.resolved_backtest_starting_balance
    )
    balance = initial_balance
    if balance <= 0:
        raise BacktestError("starting_balance must be positive")

    half_spread = spread_pips * instrument.pip_size / 2.0
    conversion = quote_to_account_rate(symbol, cfg)
    data_source = str(frame["source"].iloc[0]) if "source" in frame.columns else "unknown"

    # Column-wise access keeps the bar loop cheap enough for parameter
    # sweeps: building a pandas Series per row costs milliseconds.
    timestamps = [pd.Timestamp(value).to_pydatetime() for value in prepared["timestamp"]]
    prices = {
        name: prepared[name].to_numpy(dtype=float)
        for name in ("open", "high", "low", "close")
    }

    trades: list[BacktestTrade] = []
    equity_curve: list[dict] = []
    position: dict | None = None
    pending: TradeSignal | None = None
    blocked = 0
    exposure_bars = 0
    planned_losses: list[float] = []
    planned_loss_ratios: list[float] = []

    current_day = None
    day_start_balance = balance
    day_trades = 0

    def close_position(exit_price: float, exit_time: datetime, reason: str) -> None:
        nonlocal balance, position
        assert position is not None
        sign = 1.0 if position["direction"] == "BUY" else -1.0
        fees = commission * position["lots"] * 2.0
        gross = (
            (exit_price - position["entry_price"])
            * sign
            * position["lots"]
            * cfg.contract_size
            * conversion
        )
        pnl = gross - fees
        balance += pnl
        planned_risk = position["planned_loss"] or position["risk_amount"]
        r_multiple = pnl / planned_risk if planned_risk > 0 else 0.0
        trades.append(
            BacktestTrade(
                direction=position["direction"],
                entry_time=position["entry_time"],
                exit_time=exit_time,
                entry_price=position["entry_price"],
                exit_price=exit_price,
                stop_price=position["stop_price"],
                target_price=position["target_price"],
                lots=position["lots"],
                pnl=pnl,
                r_multiple=r_multiple,
                fees=fees,
                exit_reason=reason,
            )
        )
        position = None

    total = len(prepared)
    for i in range(total):
        bar = {
            "open": prices["open"][i],
            "high": prices["high"][i],
            "low": prices["low"][i],
            "close": prices["close"][i],
        }
        timestamp = timestamps[i]
        day = timestamp.date()
        if day != current_day:
            current_day = day
            day_start_balance = balance
            day_trades = 0

        if position is None and pending is not None:
            sign = 1.0 if pending.direction == "BUY" else -1.0
            entry_price = float(bar["open"]) + sign * half_spread
            invalid = (
                pending.direction == "BUY" and entry_price <= pending.stop_price
            ) or (pending.direction == "SELL" and entry_price >= pending.stop_price)
            if invalid:
                blocked += 1
            else:
                context = RiskContext(
                    equity=balance,
                    starting_balance=initial_balance,
                    day_realized_pnl=balance - day_start_balance,
                    trades_today=day_trades,
                    spread_pips=spread_pips,
                )
                # Size against the price the trade is actually filled at: the
                # stop distance (and therefore the planned loss) is measured
                # from the fill, not from the signal bar's close.
                fill_signal = replace(pending, entry_price=entry_price)
                decision = evaluate_signal(fill_signal, context, cfg)
                if decision.approved and decision.sizing and decision.sizing.valid:
                    sizing = decision.sizing
                    position = {
                        "direction": pending.direction,
                        "entry_price": entry_price,
                        "stop_price": pending.stop_price,
                        "target_price": pending.target_price,
                        "lots": sizing.lots,
                        "risk_amount": sizing.risk_amount,
                        "planned_loss": sizing.planned_loss,
                        "entry_time": timestamp,
                        "entry_index": i,
                    }
                    planned_losses.append(float(sizing.planned_loss))
                    planned_loss_ratios.append(
                        sizing.planned_loss / sizing.risk_amount
                        if sizing.risk_amount > 0
                        else 0.0
                    )
                    day_trades += 1
                else:
                    blocked += 1
            pending = None

        if position is not None:
            exit_price, reason = _exit_for_bar(
                position["direction"],
                position["stop_price"],
                position["target_price"],
                bar,
                half_spread,
            )
            if exit_price is not None and reason is not None:
                close_position(exit_price, timestamp, reason)
            else:
                exposure_bars += 1

        if position is None and i >= strategy.required_history:
            candidate = strategy.evaluate(prepared, i)
            if candidate is not None:
                pending = candidate

        unrealised = 0.0
        if position is not None:
            mark = float(bar["close"])
            sign = 1.0 if position["direction"] == "BUY" else -1.0
            unrealised = (
                (mark - position["entry_price"])
                * sign
                * position["lots"]
                * cfg.contract_size
                * conversion
            )
        equity_curve.append(
            {"timestamp": timestamp.isoformat(), "equity": round(balance + unrealised, 2)}
        )

    if position is not None:
        sign = 1.0 if position["direction"] == "BUY" else -1.0
        exit_price = float(prices["close"][-1]) - sign * half_spread
        close_position(exit_price, timestamps[-1], "END_OF_DATA")
        if equity_curve:
            equity_curve[-1]["equity"] = round(balance, 2)

    metrics = compute_metrics(
        trades=trades,
        equity_curve=equity_curve,
        starting_balance=initial_balance,
        timeframe=timeframe,
        bars=total,
        exposure_bars=exposure_bars,
        blocked_entries=blocked,
        risk_budget=round(initial_balance * cfg.risk_per_trade_pct / 100.0, 2),
        planned_losses=planned_losses,
        planned_loss_ratios=planned_loss_ratios,
    )

    return BacktestResult(
        symbol=symbol,
        timeframe=timeframe,
        strategy=strategy.name,
        data_source=data_source,
        bars=total,
        starting_balance=initial_balance,
        final_balance=balance,
        metrics=metrics,
        trades=trades,
        equity_curve=equity_curve[-600:],
        params={
            **strategy.params(),
            "spread_pips": spread_pips,
            "commission_per_lot": commission,
            "starting_balance_source": starting_balance_source,
            "risk_per_trade_pct": cfg.risk_per_trade_pct,
        },
        starting_balance_source=starting_balance_source,
    )
