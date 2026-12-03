"""Build the strategy from the effective runtime configuration.

Strategy parameters are persisted settings, not source constants, so the paper
engine and the analysis endpoints must construct the strategy through this
factory. Backtests that sweep parameters pass an explicit config instead.
"""

from __future__ import annotations

from app.strategies.base import Strategy
from app.strategies.ema_trend import EmaTrendConfig, EmaTrendStrategy


def build_strategy(config: EmaTrendConfig | None = None) -> Strategy:
    """Return a strategy honouring the configured parameters.

    Falls back to the documented defaults if the runtime document cannot be
    read, so a settings outage cannot stop paper trading.
    """

    if config is None:
        try:
            from app.runtime_config.service import runtime

            config = runtime.strategy_config()
        except Exception:  # pragma: no cover - settings store unavailable
            config = EmaTrendConfig()
    return EmaTrendStrategy(config)
