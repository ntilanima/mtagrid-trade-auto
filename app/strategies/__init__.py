"""Strategy registry."""

from __future__ import annotations

from app.strategies.base import Strategy, TradeSignal
from app.strategies.ema_trend import EmaTrendConfig, EmaTrendStrategy

STRATEGIES: dict[str, type[Strategy]] = {
    EmaTrendStrategy.name: EmaTrendStrategy,
}
DEFAULT_STRATEGY = EmaTrendStrategy.name


def get_strategy(name: str | None = None) -> Strategy:
    key = (name or DEFAULT_STRATEGY).strip().lower()
    strategy_cls = STRATEGIES.get(key)
    if strategy_cls is None:
        raise ValueError(
            f"Unknown strategy {name!r}. Available: {', '.join(sorted(STRATEGIES))}"
        )
    return strategy_cls()


__all__ = [
    "STRATEGIES",
    "DEFAULT_STRATEGY",
    "Strategy",
    "TradeSignal",
    "EmaTrendConfig",
    "EmaTrendStrategy",
    "get_strategy",
]
