"""Register the built-in strategies.

Registration is explicit and happens once, at import. No entry-point scanning, no
naming conventions to get wrong: if a strategy is in this file it exists, and if
it is not, asking for it is a refusal rather than a fallback.
"""

from __future__ import annotations

from app.strategies.ema_cross import EmaCrossConfig, EmaCrossStrategy
from app.strategies.ema_trend import EmaTrendConfig, EmaTrendStrategy
from app.strategies.registry import ParameterSpec, StrategySpec, registry

__all__ = ["EMA_CROSS", "EMA_TREND", "register_builtins"]

EMA_TREND = StrategySpec(
    key=EmaTrendStrategy.name,
    name="EMA trend with RSI and ADX confirmation",
    version="1.0.0",
    description=(
        "Trend-following pullback: EMA50 above EMA200, price reclaims EMA50, RSI "
        "in the configured band, ADX above the strength floor. Stop 1.5 x ATR, "
        "target 2R."
    ),
    factory=lambda **values: EmaTrendStrategy(EmaTrendConfig(**values)),
    parameters=(
        ParameterSpec("ema_fast", "int", 50, "Fast EMA", "Trend filter", 2, 400, 1),
        ParameterSpec("ema_slow", "int", 200, "Slow EMA", "Trend filter", 3, 400, 1),
        ParameterSpec("rsi_period", "int", 14, "RSI period", "", 2, 100, 1),
        ParameterSpec("atr_period", "int", 14, "ATR period", "", 2, 100, 1),
        ParameterSpec("adx_period", "int", 14, "ADX period", "", 2, 100, 1),
        ParameterSpec("adx_min", "float", 20.0, "Minimum ADX", "Trend strength floor", 0, 100, 0.5),
        ParameterSpec("rsi_buy_min", "float", 50.0, "RSI buy floor", "", 0, 100, 0.5),
        ParameterSpec("rsi_buy_max", "float", 68.0, "RSI buy ceiling", "", 0, 100, 0.5),
        ParameterSpec("rsi_sell_min", "float", 32.0, "RSI sell floor", "", 0, 100, 0.5),
        ParameterSpec("rsi_sell_max", "float", 50.0, "RSI sell ceiling", "", 0, 100, 0.5),
        ParameterSpec("atr_stop_mult", "float", 1.5, "ATR stop multiple", "", 0.1, 10, 0.1),
        ParameterSpec("reward_risk_target", "float", 2.0, "Reward:risk target", "", 0.1, 10, 0.1),
        ParameterSpec("pullback_lookback", "int", 8, "Pullback lookback", "", 1, 50, 1),
    ),
    supported_timeframes=("M15", "M30", "H1", "H4", "D1"),
    min_history=260,
    tags=("trend", "pullback"),
)

EMA_CROSS = StrategySpec(
    key=EmaCrossStrategy.name,
    name="EMA crossover",
    version="1.0.0",
    description=(
        "Fast/slow EMA crossover with an ATR stop and a reward:risk target. No "
        "RSI or ADX filter: a noisier system on purpose, which is why the risk "
        "gate and the session policy still apply."
    ),
    factory=lambda **values: EmaCrossStrategy(EmaCrossConfig(**values)),
    parameters=(
        ParameterSpec("ema_fast", "int", 20, "Fast EMA", "", 2, 400, 1),
        ParameterSpec("ema_slow", "int", 50, "Slow EMA", "", 3, 400, 1),
        ParameterSpec("atr_period", "int", 14, "ATR period", "", 2, 100, 1),
        ParameterSpec("atr_stop_mult", "float", 1.5, "ATR stop multiple", "", 0.1, 10, 0.1),
        ParameterSpec("reward_risk_target", "float", 2.0, "Reward:risk target", "", 0.1, 10, 0.1),
        ParameterSpec("cross_lookback", "int", 1, "Cross lookback", "1 = last closed bar", 1, 5, 1),
    ),
    supported_timeframes=("M5", "M15", "M30", "H1", "H4", "D1"),
    min_history=220,
    tags=("trend", "crossover"),
)


def register_builtins() -> None:
    """Idempotent: importing twice must not double-register."""

    for spec in (EMA_TREND, EMA_CROSS):
        if not registry.has(spec.key):
            registry.register(spec)


register_builtins()
