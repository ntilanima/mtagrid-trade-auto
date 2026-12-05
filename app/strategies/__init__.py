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


def strategy_classes() -> dict[str, type[Strategy]]:
    """Every registered strategy key mapped to its class.

    This used to be a literal with two entries, and callers that render a list — the
    research API's ``strategy_options`` did — showed two strategies while the registry could
    build five more. Deriving it means adding a strategy never leaves a list behind again.
    """

    register_builtins()
    return {spec.key: type(spec.build()) for spec in registry.specs()}


#: Kept for callers that imported the old mapping directly.
STRATEGIES: dict[str, type[Strategy]] = strategy_classes()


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
    "strategy_classes",
]
