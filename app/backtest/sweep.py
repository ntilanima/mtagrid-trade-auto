"""Parameter sweeps and walk-forward evaluation.

Both reports answer a different question:

* a **parameter sweep** shows how sensitive results are to a grid of settings
  over one dataset;
* a **walk-forward** run repeatedly selects parameters on an in-sample window
  and evaluates them on the *next*, untouched window, which is the closer
  approximation of how a strategy would have been used in reality.

Anti-leakage rules: every window is a contiguous slice of the supplied bars,
the selection window ends exactly where the test window starts, and the test
window is only ever evaluated with parameters chosen from earlier bars.  Each
fold is replayed from the same starting balance and results are reported per
fold; pooled figures are trade-level aggregates, not a compounded account.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Any

import pandas as pd

from app.backtest.engine import BacktestError, BacktestResult, run_backtest
from app.config import Settings, settings
from app.market_data.instruments import normalise_symbol, normalise_timeframe
from app.strategies import DEFAULT_STRATEGY
from app.strategies.base import Strategy
from app.strategies.registry import StrategySpec, registry

logger = logging.getLogger(__name__)

#: Indicator periods are not sweepable here: the prepared frame carries period-14
#: RSI/ATR/ADX series, and changing them would need a different indicator pipeline
#: (and a separate, deliberate change).
UNSUPPORTED_GRID_PARAMS = frozenset({"rsi_period", "atr_period", "adx_period"})

#: Kept for the historical default grid (trend strategy) and for callers that
#: imported it.  Any other strategy gets its grid from its own declaration.
DEFAULT_GRID: dict[str, list[Any]] = {
    "ema_fast": [20, 50],
    "ema_slow": [100, 200],
    "adx_min": [20.0, 25.0],
    "atr_stop_mult": [1.2, 1.5],
    "reward_risk_target": [1.5, 2.0, 3.0],
}

#: How many parameters a generated grid varies.  Two values each, so the grid stays
#: at 2^width combinations.
DEFAULT_GRID_WIDTH = 3

_INT_FIELDS = frozenset({"ema_fast", "ema_slow", "pullback_lookback", "cross_lookback", "rsi_period", "atr_period", "adx_period"})


def supported_strategies() -> tuple[str, ...]:
    """Every registered strategy can be swept and walked forward.

    This used to be a one-element tuple naming the trend strategy, which meant a
    newly registered strategy could be traded but never validated — the worst of
    both worlds. The registry is the single source of truth now.
    """

    return tuple(registry.keys())


def sweepable_params(spec: StrategySpec) -> tuple[str, ...]:
    """Numeric parameters of ``spec`` a grid may vary."""

    return tuple(
        parameter.name
        for parameter in spec.parameters
        if parameter.kind in ("int", "float") and parameter.name not in UNSUPPORTED_GRID_PARAMS
    )


def default_grid(spec: StrategySpec) -> dict[str, list[Any]]:
    """A small, bounded grid derived from the strategy's own declaration.

    Two values per parameter — the default and one step in a direction that stays
    inside the declared bounds — so a grid exists for any strategy without
    hand-writing one.
    """

    if spec.key == DEFAULT_STRATEGY:
        return dict(DEFAULT_GRID)
    grid: dict[str, list[Any]] = {}
    # Three parameters, not all of them: a generated 2^N grid is a compute trap —
    # a walk-forward multiplies it by the number of folds and the bars per fold.
    # An operator who wants a wider grid passes one explicitly.
    for parameter in spec.parameters:
        if len(grid) >= DEFAULT_GRID_WIDTH:
            break
        if parameter.kind not in ("int", "float"):
            continue
        if parameter.name in UNSUPPORTED_GRID_PARAMS:
            continue
        step = parameter.step or (1 if parameter.kind == "int" else 0.5)
        candidate = parameter.default + step
        if parameter.maximum is not None and candidate > parameter.maximum:
            candidate = parameter.default - step
        if parameter.kind == "int":
            candidate = int(round(candidate))
            grid[parameter.name] = [int(parameter.default), candidate]
        else:
            grid[parameter.name] = [float(parameter.default), float(candidate)]
    return grid

#: Usable bars a candidate must have *after* its warm-up before a sweep result
#: means anything.  A frame that cannot supply them is rejected up front
#: instead of being backtested on a sliver of data.
MIN_EVALUATION_BARS = 60

#: Usable in-sample bars a walk-forward fold needs after its warm-up.  A
#: selection window thinner than this cannot support parameter selection, so
#: the configuration is refused instead of producing a meaningless report.
MIN_SELECTION_BARS = 150

#: Metrics copied into every report row (the full set stays on the trade run).
_SUMMARY_KEYS = (
    "total_trades",
    "winning_trades",
    "losing_trades",
    "win_rate_pct",
    "net_profit",
    "return_pct",
    "profit_factor",
    "max_drawdown",
    "max_drawdown_pct",
    "expectancy_r",
    "sharpe_annualised",
    "cagr_pct",
    "blocked_entries",
    "final_balance",
    "risk_budget_per_trade",
    "largest_planned_loss",
    "max_planned_loss_ratio",
    "risk_budget_breaches",
)


class SweepError(ValueError):
    """Raised when a sweep or walk-forward request is not runnable."""


# --- grid handling ------------------------------------------------------
def _coerce_value(name: str, value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SweepError(f"Grid value for {name!r} must be numeric, got {value!r}")
    if name in _INT_FIELDS:
        if float(value) != int(value):
            raise SweepError(f"Grid value for {name!r} must be a whole number, got {value!r}")
        return int(value)
    return float(value)


def expand_grid(
    grid: dict[str, Sequence[Any]] | None = None,
    *,
    strategy: str | None = None,
    max_combinations: int = 60,
) -> list[dict[str, Any]]:
    """Turn ``{param: [values]}`` into validated parameter mappings.

    Returns plain mappings rather than a dataclass so the same function serves
    every registered strategy: the spec validates each combination, which is the
    only place that knows a strategy's rules (``ema_slow > ema_fast``).
    """

    if max_combinations < 1:
        raise SweepError("max_combinations must be at least 1")
    spec = _spec(strategy)
    chosen = default_grid(spec) if grid is None else grid
    if not isinstance(chosen, dict) or not chosen:
        raise SweepError(
            "parameters must be a non-empty mapping of parameter -> list of values"
        )

    allowed = sweepable_params(spec)
    names = list(chosen)
    unknown = [name for name in names if name not in allowed]
    if unknown:
        raise SweepError(
            f"Unsupported sweep parameter(s) for {spec.key}: {', '.join(unknown)}. "
            f"Supported: {', '.join(allowed)}"
        )

    values_per_name: list[list[int | float]] = []
    for name in names:
        values = chosen[name]
        if (
            isinstance(values, (str, bytes))
            or not isinstance(values, (list, tuple))
            or not values
        ):
            raise SweepError(f"Grid values for {name!r} must be a non-empty list")
        values_per_name.append([_coerce_value(name, value) for value in values])

    total = 1
    for values in values_per_name:
        total *= len(values)
    if total > max_combinations:
        raise SweepError(
            f"Grid expands to {total} combinations; raise max_combinations "
            "(limit 200) or narrow the grid"
        )

    configs: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    rejected: list[str] = []
    for combination in itertools.product(*values_per_name):
        payload = dict(zip(names, combination, strict=False))
        try:
            resolved = spec.validate(payload)
            # Construct it too: the spec's bounds cannot express a cross-field rule
            # like ema_slow > ema_fast, and only the strategy knows that one.
            spec.build(resolved)
        except Exception as exc:  # noqa: BLE001 - the spec refuses what it refuses
            rejected.append(f"{payload}: {exc}")
            continue
        key = tuple(sorted(resolved.items()))
        if key in seen:
            continue
        seen.add(key)
        configs.append(resolved)

    if not configs:
        raise SweepError(
            "No valid configuration in the grid: "
            + (rejected[0] if rejected else "empty grid")
        )
    return configs


def required_warmup(
    configs: Iterable[dict[str, Any]], spec: StrategySpec | None = None
) -> int:
    """Bars needed before the first tradeable bar of any candidate."""

    resolved = spec or _spec(None)
    return max(
        (resolved.build(values).required_history for values in configs),
        default=resolved.min_history,
    )


def required_bars(values: dict[str, Any], spec: StrategySpec | None = None) -> int:
    """Bars a single candidate needs to warm up *and* still evaluate bars.

    The engine can technically replay a frame that only just clears the warm-up,
    but the resulting metrics would come from a handful of bars. A candidate is
    therefore only considered backtestable when it keeps ``MIN_EVALUATION_BARS``
    usable bars after its warm-up.
    """

    resolved = spec or _spec(None)
    return resolved.build(values).required_history + 1 + MIN_EVALUATION_BARS


def _data_sufficiency_error(
    total_bars: int, configs: Sequence[dict[str, Any]], spec: StrategySpec
) -> str | None:
    """Explain why ``configs`` cannot be backtested on ``total_bars`` bars.

    Returns ``None`` when every combination has usable data. Combinations are
    never silently dropped: the caller turns this into a ``SweepError``.
    """

    shortfalls = [
        (values, required_bars(values, spec))
        for values in configs
        if total_bars < required_bars(values, spec)
    ]
    if not shortfalls:
        return None

    values, needed = shortfalls[0]
    history = spec.build(values).required_history
    described = ", ".join(f"{key}={value}" for key, value in sorted(values.items())[:3])
    detail = (
        f"{spec.key} [{described}] needs at least {needed} bars "
        f"({history}-bar warm-up + {MIN_EVALUATION_BARS} usable bars); got {total_bars}"
    )
    if len(shortfalls) == len(configs):
        return f"No configuration could be backtested: {detail}"
    return (
        f"{len(shortfalls)} of {len(configs)} configurations cannot be backtested: "
        f"{detail}"
    )


#: The default strategy's sweepable parameters.  Kept as a module constant because
#: ``app.backtest`` exports it; use ``sweepable_params(spec)`` for any other
#: strategy.
SWEEPABLE_PARAMS: tuple[str, ...] = sweepable_params(registry.get(DEFAULT_STRATEGY))


# --- selection helpers --------------------------------------------------
class _WindowedStrategy(Strategy):
    """Blocks signals until ``start_index`` so warm-up bars cannot trade."""

    def __init__(self, inner: Strategy, start_index: int) -> None:
        self.inner = inner
        self.name = inner.name
        self.required_history = inner.required_history
        self.start_index = max(0, int(start_index))

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        return self.inner.prepare(frame)

    def evaluate(self, prepared: pd.DataFrame, index: int = -1):
        if index < 0:
            index = len(prepared) + index
        if index < self.start_index:
            return None
        return self.inner.evaluate(prepared, index)

    def params(self) -> dict:
        return {**self.inner.params(), "window_start_index": self.start_index}


def _score(metrics: dict, min_trades: int) -> list[float] | None:
    """Ranking key: profit factor, then expectancy in R, then net profit."""

    if int(metrics.get("total_trades", 0)) < min_trades:
        return None
    profit_factor = metrics.get("profit_factor")
    if profit_factor is None:
        profit_factor = 99.0 if float(metrics.get("net_profit") or 0.0) > 0 else 0.0
    return [
        round(float(profit_factor), 4),
        round(float(metrics.get("expectancy_r") or 0.0), 4),
        round(float(metrics.get("net_profit") or 0.0), 2),
    ]


def _summarise(metrics: dict) -> dict:
    return {key: metrics.get(key) for key in _SUMMARY_KEYS}


def _median(values: Sequence[float]) -> float | None:
    return round(float(median(values)), 4) if values else None


def _resolve_instrument(frame: pd.DataFrame, symbol: str | None, timeframe: str | None):
    if frame is None or frame.empty:
        raise SweepError("No candles supplied for the report")
    try:
        resolved_symbol = normalise_symbol(symbol or str(frame["symbol"].iloc[0]))
        resolved_timeframe = normalise_timeframe(timeframe or str(frame["timeframe"].iloc[0]))
    except (KeyError, IndexError) as exc:
        raise SweepError("Candle frame is missing symbol/timeframe metadata") from exc
    except ValueError as exc:
        raise SweepError(str(exc)) from exc
    return resolved_symbol, resolved_timeframe


def _spec(strategy_name: str | None) -> StrategySpec:
    """Resolve a strategy for a sweep, refusing anything unregistered."""

    try:
        return registry.get(strategy_name or DEFAULT_STRATEGY)
    except Exception as exc:  # noqa: BLE001 - translated to a sweep refusal
        raise SweepError(str(exc)) from exc


def _run(
    frame: pd.DataFrame,
    strategy: Strategy,
    config: Settings,
    symbol: str,
    timeframe: str,
    *,
    starting_balance: float | None,
    spread_pips: float | None,
    commission_per_lot: float | None,
) -> BacktestResult:
    return run_backtest(
        frame,
        strategy,
        config,
        symbol=symbol,
        timeframe=timeframe,
        starting_balance=starting_balance,
        spread_pips=spread_pips,
        commission_per_lot=commission_per_lot,
    )


# --- parameter sweep ----------------------------------------------------
def run_parameter_sweep(
    frame: pd.DataFrame,
    config: Settings | None = None,
    *,
    symbol: str | None = None,
    timeframe: str | None = None,
    grid: dict[str, Sequence[Any]] | None = None,
    max_combinations: int = 60,
    min_trades: int = 3,
    strategy_name: str | None = None,
    starting_balance: float | None = None,
    spread_pips: float | None = None,
    commission_per_lot: float | None = None,
) -> dict:
    """Backtest every configuration in ``grid`` over the supplied bars."""

    cfg = config or settings
    spec = _spec(strategy_name)
    symbol, timeframe = _resolve_instrument(frame, symbol, timeframe)
    chosen_grid = default_grid(spec) if grid is None else grid
    configs = expand_grid(chosen_grid, strategy=spec.key, max_combinations=max_combinations)

    # Every combination must have enough usable data.  Refusing beats silently
    # ranking a candidate that only saw a handful of evaluation bars.
    sufficiency_error = _data_sufficiency_error(len(frame), configs, spec)
    if sufficiency_error:
        raise SweepError(f"{sufficiency_error}. Supply more bars or a lighter grid.")

    results: list[dict] = []
    skipped: list[dict] = []
    for candidate in configs:
        try:
            outcome = _run(
                frame,
                spec.build(candidate),
                cfg,
                symbol,
                timeframe,
                starting_balance=starting_balance,
                spread_pips=spread_pips,
                commission_per_lot=commission_per_lot,
            )
        except BacktestError as exc:
            skipped.append({"params": dict(candidate), "reason": str(exc)})
            continue

        results.append(
            {
                "params": dict(candidate),
                "score": _score(outcome.metrics, min_trades),
                "metrics": _summarise(outcome.metrics),
                "bars": outcome.bars,
            }
        )

    if not results:
        first_reason = skipped[0]["reason"] if skipped else "no candidates"
        raise SweepError(
            f"No configuration could be backtested: {first_reason}. "
            "Supply more bars or a lighter grid."
        )

    ranked = sorted(
        (item for item in results if item["score"] is not None),
        key=lambda item: tuple(item["score"]),
        reverse=True,
    )
    for position, item in enumerate(ranked, start=1):
        item["rank"] = position
    unranked = [item for item in results if item["score"] is None]
    for item in unranked:
        item["rank"] = None

    net_profits = [float(item["metrics"]["net_profit"] or 0.0) for item in results]
    profit_factors = [
        float(item["metrics"]["profit_factor"])
        for item in results
        if item["metrics"]["profit_factor"] is not None
    ]
    best = ranked[0] if ranked else None
    data_source = (
        str(frame["source"].iloc[0]) if "source" in frame.columns else "unknown"
    )

    notes = [
        "Configurations are ranked in-sample by profit factor, then expectancy (R), "
        "then net profit.",
        f"Configurations with fewer than {min_trades} trades are listed but not ranked.",
        "A wide spread of similar results is more robust than one isolated best row; "
        "rank alone is not evidence of an edge.",
        "Simulated results only. Past performance does not predict future returns.",
    ]
    if best is None:
        notes.append("No configuration reached the minimum trade count.")
    if skipped:
        notes.append(
            f"{len(skipped)} configuration(s) could not be backtested and were not "
            "ranked: " + "; ".join(str(item["reason"]) for item in skipped[:3])
        )

    return {
        "report": "parameter_sweep",
        "symbol": symbol,
        "timeframe": timeframe,
        "strategy": spec.key,
        "bars": int(len(frame)),
        "data_source": data_source,
        "grid": {name: list(values) for name, values in chosen_grid.items()},
        "settings": {
            "min_trades": min_trades,
            "max_combinations": max_combinations,
            "starting_balance": float(
                starting_balance
                if starting_balance is not None
                else cfg.resolved_backtest_starting_balance
            ),
            "starting_balance_source": "request" if starting_balance is not None else "config",
            "spread_pips": float(
                spread_pips if spread_pips is not None else cfg.backtest_spread_pips
            ),
            "commission_per_lot": float(
                commission_per_lot
                if commission_per_lot is not None
                else cfg.backtest_commission_per_lot
            ),
        },
        "tested": len(results),
        "skipped": len(skipped),
        "skipped_details": skipped,
        "results": ranked + unranked,
        "best": best,
        "summary": {
            "ranked": len(ranked),
            "profitable": sum(1 for value in net_profits if value > 0),
            "median_net_profit": _median(net_profits),
            "best_net_profit": round(max(net_profits), 2) if net_profits else None,
            "worst_net_profit": round(min(net_profits), 2) if net_profits else None,
            "median_profit_factor": _median(profit_factors),
            "trade_counts": sorted({int(item["metrics"]["total_trades"]) for item in results}),
        },
        "notes": notes,
        "label": "PAPER_BACKTEST",
        "execution": "NONE (simulation only)",
        "persisted": False,
    }


# --- walk-forward -------------------------------------------------------
@dataclass(frozen=True)
class FoldWindow:
    """An in-sample window and the untouched window that follows it."""

    index: int
    train_start: int
    train_end: int
    test_start: int
    test_end: int

    @property
    def train_bars(self) -> int:
        return self.train_end - self.train_start

    @property
    def test_bars(self) -> int:
        return self.test_end - self.test_start


def plan_windows(
    total_bars: int,
    *,
    warmup: int,
    train_bars: int,
    test_bars: int,
    step_bars: int | None = None,
) -> list[FoldWindow]:
    """Plan consecutive in-sample/test window pairs that never overlap.

    The first fold starts after ``warmup`` bars so that every candidate has
    enough history to compute its indicators before the in-sample window, and
    those warm-up bars never count as usable in-sample bars.

    By default the schedule rolls forward one test window per fold
    (``step_bars=test_bars``): each training window starts ``test_bars`` later
    than the previous one, each test window still begins exactly where its own
    training window ends, and consecutive test windows are therefore adjacent
    and never overlap.  A test window never contains a bar that was used to
    select its own parameters, because selection always stops where the test
    window starts.

    Pass ``step_bars=train_bars + test_bars`` for the strictly chained
    schedule, where the next training window starts exactly where the previous
    test window ended, so bars that were out-of-sample once are never fed back
    into parameter selection.  Any ``step_bars >= test_bars`` is accepted.
    """

    if total_bars < 1:
        raise SweepError("No bars available for walk-forward evaluation")
    if warmup < 0:
        raise SweepError("warmup must not be negative")
    if train_bars - warmup < MIN_SELECTION_BARS:
        raise SweepError(
            f"train_bars must leave at least {MIN_SELECTION_BARS} usable bars after "
            f"the {warmup}-bar warm-up (needs at least "
            f"{warmup + MIN_SELECTION_BARS}); got {train_bars}"
        )
    if test_bars < 20:
        raise SweepError("test_bars must be at least 20")
    step = test_bars if step_bars is None else int(step_bars)
    if step < 1:
        raise SweepError("step_bars must be at least 1")
    if step < test_bars:
        raise SweepError(
            "step_bars must be at least test_bars so consecutive test windows "
            "never overlap"
        )
    if total_bars < warmup + train_bars + test_bars:
        needed = warmup + train_bars + test_bars
        raise SweepError(
            f"Walk-forward needs at least {needed} bars "
            f"(warm-up {warmup} + train {train_bars} + test {test_bars}); got {total_bars}"
        )

    windows: list[FoldWindow] = []
    start = warmup
    index = 1
    while start + train_bars + test_bars <= total_bars:
        windows.append(
            FoldWindow(
                index=index,
                train_start=start,
                train_end=start + train_bars,
                test_start=start + train_bars,
                test_end=start + train_bars + test_bars,
            )
        )
        index += 1
        start += step
    return windows


def _bar_time(frame: pd.DataFrame, position: int) -> str:
    return pd.Timestamp(frame["timestamp"].iloc[position]).isoformat()


def _fold_window_dates(frame: pd.DataFrame, window: FoldWindow) -> dict:
    return {
        "train": {
            "start": _bar_time(frame, window.train_start),
            "end": _bar_time(frame, window.train_end - 1),
            "bars": window.train_bars,
        },
        "test": {
            "start": _bar_time(frame, window.test_start),
            "end": _bar_time(frame, window.test_end - 1),
            "bars": window.test_bars,
        },
    }


def _trade_rows(result: BacktestResult) -> list[dict]:
    return [
        {
            "direction": trade.direction,
            "entry_time": trade.entry_time.isoformat(),
            "exit_time": trade.exit_time.isoformat(),
            "pnl": round(float(trade.pnl), 2),
            "r_multiple": round(float(trade.r_multiple), 3),
            "exit_reason": trade.exit_reason,
        }
        for trade in result.trades
    ]


def run_walk_forward(
    frame: pd.DataFrame,
    config: Settings | None = None,
    *,
    symbol: str | None = None,
    timeframe: str | None = None,
    grid: dict[str, Sequence[Any]] | None = None,
    max_combinations: int = 60,
    min_trades: int = 2,
    train_bars: int = 1200,
    test_bars: int = 400,
    step_bars: int | None = None,
    strategy_name: str | None = None,
    starting_balance: float | None = None,
    spread_pips: float | None = None,
    commission_per_lot: float | None = None,
) -> dict:
    """Select on in-sample windows, evaluate on the following out-of-sample bars."""

    cfg = config or settings
    spec = _spec(strategy_name)
    symbol, timeframe = _resolve_instrument(frame, symbol, timeframe)
    chosen_grid = default_grid(spec) if grid is None else grid
    configs = expand_grid(chosen_grid, strategy=spec.key, max_combinations=max_combinations)
    warmup = required_warmup(configs, spec)

    # The report walks forward one test window at a time: every fold
    # contributes a fresh, untouched block of out-of-sample bars, while its
    # selection window still ends exactly where that test window starts.
    resolved_step = int(test_bars) if step_bars is None else int(step_bars)

    windows = plan_windows(
        len(frame),
        warmup=warmup,
        train_bars=int(train_bars),
        test_bars=int(test_bars),
        step_bars=resolved_step,
    )

    folds: list[dict] = []
    oos_trades: list[dict] = []
    oos_pnls: list[float] = []
    oos_r_values: list[float] = []
    train_profit_factors: list[float] = []
    test_profit_factors: list[float] = []
    selected_params: list[dict] = []
    profitable_folds = 0
    skipped_folds = 0

    for window in windows:
        train_slice = frame.iloc[window.train_start - warmup : window.train_end].reset_index(
            drop=True
        )
        record: dict = {
            "fold": window.index,
            **_fold_window_dates(frame, window),
            "warmup_bars": warmup,
        }

        candidates: list[tuple[list[float], dict[str, Any], BacktestResult]] = []
        rejected = 0
        for candidate in configs:
            try:
                outcome = _run(
                    train_slice,
                    _WindowedStrategy(spec.build(candidate), warmup),
                    cfg,
                    symbol,
                    timeframe,
                    starting_balance=starting_balance,
                    spread_pips=spread_pips,
                    commission_per_lot=commission_per_lot,
                )
            except BacktestError:
                rejected += 1
                continue
            score = _score(outcome.metrics, min_trades)
            if score is not None:
                candidates.append((score, candidate, outcome))

        if not candidates:
            skipped_folds += 1
            record.update(
                {
                    "status": "no_candidate",
                    "detail": (
                        f"No in-sample configuration produced at least {min_trades} trades"
                    ),
                    "candidates_rejected": rejected,
                    "selected_params": None,
                    "train": {**record["train"], "metrics": None, "score": None},
                    "test": {**record["test"], "metrics": None, "trades": []},
                }
            )
            folds.append(record)
            continue

        candidates.sort(key=lambda item: tuple(item[0]), reverse=True)
        best_score, best_config, best_train = candidates[0]

        test_slice = frame.iloc[window.test_start - warmup : window.test_end].reset_index(
            drop=True
        )
        test_result = _run(
            test_slice,
            _WindowedStrategy(spec.build(best_config), warmup),
            cfg,
            symbol,
            timeframe,
            starting_balance=starting_balance,
            spread_pips=spread_pips,
            commission_per_lot=commission_per_lot,
        )

        trade_rows = _trade_rows(test_result)
        oos_trades.extend(trade_rows)
        oos_pnls.extend(float(trade.pnl) for trade in test_result.trades)
        oos_r_values.extend(float(trade.r_multiple) for trade in test_result.trades)
        if test_result.metrics["profit_factor"] is not None:
            test_profit_factors.append(float(test_result.metrics["profit_factor"]))
        if best_train.metrics["profit_factor"] is not None:
            train_profit_factors.append(float(best_train.metrics["profit_factor"]))
        if float(test_result.metrics["net_profit"]) > 0:
            profitable_folds += 1
        selected_params.append(dict(best_config))

        train_pf = best_train.metrics["profit_factor"]
        test_pf = test_result.metrics["profit_factor"]
        degradation = None
        if train_pf is not None and test_pf is not None:
            degradation = round(float(train_pf) - float(test_pf), 4)

        record.update(
            {
                "status": "evaluated",
                "candidates_rejected": rejected,
                "candidates_scored": len(candidates),
                "selected_params": dict(best_config),
                "selection_score": best_score,
                "train": {
                    **record["train"],
                    "metrics": _summarise(best_train.metrics),
                    "score": best_score,
                },
                "test": {
                    **record["test"],
                    "metrics": _summarise(test_result.metrics),
                    "trades": trade_rows,
                },
                "profit_factor_degradation": degradation,
            }
        )
        folds.append(record)

    evaluated = len(folds) - skipped_folds
    gross_profit = sum(value for value in oos_pnls if value > 0)
    gross_loss = abs(sum(value for value in oos_pnls if value < 0))
    pooled_profit_factor = round(gross_profit / gross_loss, 3) if gross_loss > 0 else None

    stability = {}
    for name in chosen_grid:
        counts: dict[str, int] = {}
        for params in selected_params:
            value = params.get(name)
            if isinstance(value, list):
                key = "/".join(str(item) for item in value)
            else:
                key = str(value)
            counts[key] = counts.get(key, 0) + 1
        stability[name] = counts

    data_source = str(frame["source"].iloc[0]) if "source" in frame.columns else "unknown"
    notes = [
        "Parameters are chosen on each in-sample window and applied unchanged to the "
        "immediately following out-of-sample window; the two windows never overlap.",
        "Each fold starts from the same balance, so pooled figures are trade-level "
        "aggregates rather than one compounded account.",
        f"Configurations need at least {min_trades} in-sample trades to be eligible.",
        "Consistency of out-of-sample results across folds matters more than a single "
        "strong fold.",
        "Simulated results only. Past performance does not predict future returns.",
    ]
    if skipped_folds:
        notes.append(f"{skipped_folds} fold(s) were skipped for lack of eligible candidates.")

    return {
        "report": "walk_forward",
        "symbol": symbol,
        "timeframe": timeframe,
        "strategy": spec.key,
        "bars": int(len(frame)),
        "data_source": data_source,
        "grid": {name: list(values) for name, values in chosen_grid.items()},
        "settings": {
            "train_bars": int(train_bars),
            "test_bars": int(test_bars),
            "step_bars": resolved_step,
            "warmup_bars": warmup,
            "min_trades": min_trades,
            "max_combinations": max_combinations,
            "combinations": len(configs),
            "starting_balance": float(
                starting_balance
                if starting_balance is not None
                else cfg.resolved_backtest_starting_balance
            ),
            "starting_balance_source": "request" if starting_balance is not None else "config",
            "spread_pips": float(
                spread_pips if spread_pips is not None else cfg.backtest_spread_pips
            ),
            "commission_per_lot": float(
                commission_per_lot
                if commission_per_lot is not None
                else cfg.backtest_commission_per_lot
            ),
        },
        "folds": folds,
        "aggregate": {
            "folds_planned": len(windows),
            "folds_evaluated": evaluated,
            "folds_skipped": skipped_folds,
            "profitable_folds": profitable_folds,
            "consistency_pct": round(100.0 * profitable_folds / evaluated, 2)
            if evaluated
            else None,
            "oos_trades": len(oos_trades),
            "oos_win_rate_pct": round(
                100.0 * sum(1 for value in oos_pnls if value > 0) / len(oos_pnls), 2
            )
            if oos_pnls
            else 0.0,
            "oos_profit_factor": pooled_profit_factor,
            "oos_expectancy_r": round(sum(oos_r_values) / len(oos_r_values), 4)
            if oos_r_values
            else 0.0,
            "oos_total_pnl": round(sum(oos_pnls), 2),
            "in_sample_profit_factor_median": _median(train_profit_factors),
            "out_of_sample_profit_factor_median": _median(test_profit_factors),
            "parameter_stability": stability,
        },
        "notes": notes,
        "label": "PAPER_BACKTEST",
        "execution": "NONE (simulation only)",
        "persisted": False,
    }
