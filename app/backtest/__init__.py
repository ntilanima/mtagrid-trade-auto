"""Backtesting package."""

from app.backtest.engine import BacktestError, BacktestResult, BacktestTrade, run_backtest
from app.backtest.metrics import compute_metrics
from app.backtest.sweep import (
    DEFAULT_GRID,
    SWEEPABLE_PARAMS,
    default_grid,
    sweepable_params,
    supported_strategies,
    FoldWindow,
    SweepError,
    expand_grid,
    plan_windows,
    run_parameter_sweep,
    run_walk_forward,
)

__all__ = [
    "BacktestError",
    "BacktestResult",
    "BacktestTrade",
    "run_backtest",
    "compute_metrics",
    "DEFAULT_GRID",
    "SWEEPABLE_PARAMS",
    "default_grid",
    "sweepable_params",
    "supported_strategies",
    "FoldWindow",
    "SweepError",
    "expand_grid",
    "plan_windows",
    "run_parameter_sweep",
    "run_walk_forward",
]
