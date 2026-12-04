"""Strategies: the contract, the registry, and the built-ins.

``get_strategy(name)`` is the historical entry point and still works; it now
resolves through the registry, so a name that is not registered is refused with a
``StrategyError`` instead of a bare ``ValueError``.
"""

from __future__ import annotations

from app.strategies.base import Strategy, TradeSignal
from app.strategies.builtins import register_builtins
from app.strategies.ema_cross import EmaCrossConfig, EmaCrossStrategy
from app.strategies.ema_trend import EmaTrendConfig, EmaTrendStrategy
from app.strategies.registry import (
    ParameterSpec,
    StrategyError,
    StrategyRegistry,
    StrategySpec,
    registry,
)

#: The default strategy an engine uses when its account names none.
DEFAULT_STRATEGY = EmaTrendStrategy.name

#: Kept for callers that imported the old mapping directly.
STRATEGIES: dict[str, type[Strategy]] = {
    EmaTrendStrategy.name: EmaTrendStrategy,
    EmaCrossStrategy.name: EmaCrossStrategy,
}


def get_strategy(name: str | None = None) -> Strategy:
    """Build the named strategy with its registered defaults."""

    spec = registry.get(name or DEFAULT_STRATEGY)
    return spec.build()


__all__ = [
    "DEFAULT_STRATEGY",
    "STRATEGIES",
    "EmaCrossConfig",
    "EmaCrossStrategy",
    "EmaTrendConfig",
    "EmaTrendStrategy",
    "ParameterSpec",
    "Strategy",
    "StrategyError",
    "StrategyRegistry",
    "StrategySpec",
    "TradeSignal",
    "get_strategy",
    "register_builtins",
    "registry",
]
