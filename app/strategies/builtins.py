"""Register the built-in strategies.

Registration is explicit and happens once, at import. No entry-point scanning, no
naming conventions to get wrong: if a strategy is in this file it exists, and if
it is not, asking for it is a refusal rather than a fallback.
"""

from __future__ import annotations

from app.strategies.breakout import BreakoutConfig, BreakoutStrategy
from app.strategies.ema_cross import EmaCrossConfig, EmaCrossStrategy
from app.strategies.ema_trend import EmaTrendConfig, EmaTrendStrategy
from app.strategies.hybrid_regime import HybridRegimeConfig, HybridRegimeStrategy
from app.strategies.macd_momentum import MacdMomentumConfig, MacdMomentumStrategy
from app.strategies.multi_confirmation import MultiConfirmationConfig, MultiConfirmationStrategy
from app.strategies.registry import ParameterSpec, StrategySpec, registry
from app.strategies.rsi_reversal import RsiReversalConfig, RsiReversalStrategy

__all__ = [
    "BREAKOUT",
    "EMA_CROSS",
    "EMA_TREND",
    "HYBRID_REGIME",
    "MACD_MOMENTUM",
    "MULTI_CONFIRMATION",
    "RSI_REVERSAL",
    "register_builtins",
]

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
    category="trend",
    required_indicators=("ema", "rsi", "adx", "atr"),
    entry_conditions=(
        "fast EMA above slow EMA",
        "close reclaims the fast EMA after a pullback",
        "RSI inside the buy band",
        "ADX at or above the strength floor",
    ),
    exit_conditions=("protective stop hit", "target hit", "EMA stack flips"),
    stop_logic="stop = entry -/+ atr_stop_mult x ATR(14)",
    take_profit_logic="target = entry +/- reward_risk_target x risk",
    invalidations=("fast EMA crosses back below slow EMA", "ADX falls below the floor"),
    suitable_regimes=("trending",),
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
    category="trend",
    required_indicators=("ema", "atr"),
    entry_conditions=(
        "fast EMA crosses above/below slow EMA",
        "close confirms on the same side of the slow EMA",
    ),
    exit_conditions=("protective stop hit", "target hit", "an opposite cross forms"),
    stop_logic="stop = entry -/+ atr_stop_mult x ATR(14)",
    take_profit_logic="target = entry +/- reward_risk_target x risk",
    invalidations=("the cross reverses",),
    suitable_regimes=("trending", "momentum"),
)


RSI_REVERSAL = StrategySpec(
    key=RsiReversalStrategy.name,
    name="RSI reversal in a range",
    version="1.0.0",
    description=(
        "Mean reversion: RSI crosses back through an extreme while ADX is below a "
        "ceiling, so the market is ranging and the extreme is exhaustion rather than "
        "continuation. Stop 1.5 x ATR, target 2R."
    ),
    factory=lambda **values: RsiReversalStrategy(RsiReversalConfig(**values)),
    parameters=(
        ParameterSpec("rsi_period", "int", 14, "RSI period", "", 2, 100, 1),
        ParameterSpec("atr_period", "int", 14, "ATR period", "", 2, 100, 1),
        ParameterSpec("rsi_oversold", "float", 30.0, "Oversold level", "Buy reclaim level", 0, 100, 0.5),
        ParameterSpec("rsi_overbought", "float", 70.0, "Overbought level", "Sell reclaim level", 0, 100, 0.5),
        ParameterSpec("adx_max", "float", 20.0, "ADX ceiling", "Above this the rule stands down", 0, 60, 0.5),
        ParameterSpec("atr_stop_mult", "float", 1.5, "ATR stop multiple", "", 0.1, 10, 0.1),
        ParameterSpec("reward_risk_target", "float", 2.0, "Reward:risk target", "", 0.1, 10, 0.1),
    ),
    supported_timeframes=("M15", "M30", "H1", "H4", "D1"),
    min_history=220,
    tags=("mean-reversion", "range"),
    category="mean_reversion",
    required_indicators=("rsi", "adx", "atr"),
    entry_conditions=(
        "RSI crosses back up through oversold (buy) or down through overbought (sell)",
        "ADX below the ceiling, so the market is ranging",
    ),
    exit_conditions=("protective stop hit", "target hit", "ADX surges (trend begins)"),
    stop_logic="stop = entry -/+ atr_stop_mult x ATR(14)",
    take_profit_logic="target = entry +/- reward_risk_target x risk",
    invalidations=("ADX rises above the ceiling", "the extreme continues without reclaim"),
    suitable_regimes=("ranging", "low_vol"),
)

MACD_MOMENTUM = StrategySpec(
    key=MacdMomentumStrategy.name,
    name="MACD momentum",
    version="1.0.0",
    description=(
        "Impulse entry: the MACD histogram crosses zero in the direction of the slow EMA. "
        "The histogram can flip while both averages keep their order, which is the case "
        "a crossover rule misses. Stop 1.5 x ATR, target 2R."
    ),
    factory=lambda **values: MacdMomentumStrategy(MacdMomentumConfig(**values)),
    parameters=(
        ParameterSpec("ema_slow", "int", 200, "Trend EMA", "Direction filter", 3, 400, 1),
        ParameterSpec("macd_fast", "int", 12, "MACD fast EMA", "", 2, 50, 1),
        ParameterSpec("macd_slow", "int", 26, "MACD slow EMA", "", 3, 100, 1),
        ParameterSpec("macd_signal", "int", 9, "MACD signal EMA", "", 2, 50, 1),
        ParameterSpec("atr_period", "int", 14, "ATR period", "", 2, 100, 1),
        ParameterSpec("atr_stop_mult", "float", 1.5, "ATR stop multiple", "", 0.1, 10, 0.1),
        ParameterSpec("reward_risk_target", "float", 2.0, "Reward:risk target", "", 0.1, 10, 0.1),
    ),
    supported_timeframes=("M15", "M30", "H1", "H4", "D1"),
    min_history=240,
    tags=("momentum", "macd"),
    category="momentum",
    required_indicators=("macd", "ema", "atr"),
    entry_conditions=(
        "MACD histogram crosses zero",
        "the direction agrees with the slow EMA",
    ),
    exit_conditions=("protective stop hit", "target hit", "the histogram flips"),
    stop_logic="stop = entry -/+ atr_stop_mult x ATR(14)",
    take_profit_logic="target = entry +/- reward_risk_target x risk",
    invalidations=("the histogram flips against the position",),
    suitable_regimes=("trending", "momentum"),
)


BREAKOUT = StrategySpec(
    key=BreakoutStrategy.name,
    name="Squeeze breakout",
    version="1.0.0",
    description=(
        "Volatility expansion after compression: bandwidth in the tightest quantile of "
        "its recent distribution, then a close beyond the prior N-bar high or low. A "
        "breakout without the squeeze is just noise. Stop 1.5 x ATR, target 2R."
    ),
    factory=lambda **values: BreakoutStrategy(BreakoutConfig(**values)),
    parameters=(
        ParameterSpec("breakout_lookback", "int", 20, "Breakout lookback", "Bars defining the level", 2, 100, 1),
        ParameterSpec("squeeze_lookback", "int", 50, "Squeeze lookback", "Bars of bandwidth history", 5, 200, 1),
        ParameterSpec("squeeze_quantile", "float", 0.30, "Squeeze quantile", "Tightest fraction of bandwidth", 0.05, 0.95, 0.05),
        ParameterSpec("atr_period", "int", 14, "ATR period", "", 2, 100, 1),
        ParameterSpec("atr_stop_mult", "float", 1.5, "ATR stop multiple", "", 0.1, 10, 0.1),
        ParameterSpec("reward_risk_target", "float", 2.0, "Reward:risk target", "", 0.1, 10, 0.1),
    ),
    supported_timeframes=("M15", "M30", "H1", "H4", "D1"),
    min_history=260,
    tags=("volatility", "breakout"),
    category="breakout",
    required_indicators=("bollinger", "atr"),
    entry_conditions=(
        "recent bandwidth in the tightest quantile (a squeeze)",
        "close breaks the prior N-bar high (buy) or low (sell)",
    ),
    exit_conditions=("protective stop hit", "target hit", "the breakout fails back inside the range"),
    stop_logic="stop = entry -/+ atr_stop_mult x ATR(14)",
    take_profit_logic="target = entry +/- reward_risk_target x risk",
    invalidations=("close returns inside the prior range", "the squeeze resolves without a break"),
    suitable_regimes=("breakout", "high_vol", "low_vol"),
)

MULTI_CONFIRMATION = StrategySpec(
    key=MultiConfirmationStrategy.name,
    name="Multi-indicator confirmation",
    version="1.0.0",
    description=(
        "Trend, momentum and strength must agree in two independent readings each: EMA "
        "stack and close beyond it, RSI in band and the MACD histogram signed and "
        "expanding, ADX above the floor. Stop 1.5 x ATR, target 2R."
    ),
    factory=lambda **values: MultiConfirmationStrategy(MultiConfirmationConfig(**values)),
    parameters=(
        ParameterSpec("ema_fast", "int", 50, "Fast EMA", "", 2, 400, 1),
        ParameterSpec("ema_slow", "int", 200, "Slow EMA", "", 3, 400, 1),
        ParameterSpec("rsi_period", "int", 14, "RSI period", "", 2, 100, 1),
        ParameterSpec("rsi_buy_min", "float", 50.0, "RSI buy floor", "", 0, 100, 0.5),
        ParameterSpec("rsi_buy_max", "float", 70.0, "RSI buy ceiling", "", 0, 100, 0.5),
        ParameterSpec("rsi_sell_min", "float", 30.0, "RSI sell floor", "", 0, 100, 0.5),
        ParameterSpec("rsi_sell_max", "float", 50.0, "RSI sell ceiling", "", 0, 100, 0.5),
        ParameterSpec("adx_min", "float", 20.0, "ADX floor", "", 0, 60, 0.5),
        ParameterSpec("macd_fast", "int", 12, "MACD fast EMA", "", 2, 50, 1),
        ParameterSpec("macd_slow", "int", 26, "MACD slow EMA", "", 3, 100, 1),
        ParameterSpec("macd_signal", "int", 9, "MACD signal EMA", "", 2, 50, 1),
        ParameterSpec("atr_period", "int", 14, "ATR period", "", 2, 100, 1),
        ParameterSpec("atr_stop_mult", "float", 1.5, "ATR stop multiple", "", 0.1, 10, 0.1),
        ParameterSpec("reward_risk_target", "float", 2.0, "Reward:risk target", "", 0.1, 10, 0.1),
    ),
    supported_timeframes=("M15", "M30", "H1", "H4", "D1"),
    min_history=260,
    tags=("trend", "confirmation"),
    category="trend",
    required_indicators=("ema", "rsi", "macd", "adx", "atr"),
    entry_conditions=(
        "EMA stack and close agree",
        "RSI in band and MACD histogram signed and expanding",
        "ADX above the floor",
    ),
    exit_conditions=("protective stop hit", "target hit", "confirmation breaks down"),
    stop_logic="stop = entry -/+ atr_stop_mult x ATR(14)",
    take_profit_logic="target = entry +/- reward_risk_target x risk",
    invalidations=("the EMA stack or MACD sign flips",),
    suitable_regimes=("trending", "momentum"),
)

HYBRID_REGIME = StrategySpec(
    key=HybridRegimeStrategy.name,
    name="Hybrid regime switch",
    version="1.0.0",
    description=(
        "ADX chooses the rule, not whether to trade: trending follows the EMA stack, "
        "ranging fades an RSI extreme. Both branches exist, so a signal states which "
        "regime produced it. Stop 1.5 x ATR, target 2R."
    ),
    factory=lambda **values: HybridRegimeStrategy(HybridRegimeConfig(**values)),
    parameters=(
        ParameterSpec("adx_min", "float", 25.0, "ADX split", "At or above this is trending", 0, 60, 0.5),
        ParameterSpec("ema_fast", "int", 50, "Fast EMA", "", 2, 400, 1),
        ParameterSpec("ema_slow", "int", 200, "Slow EMA", "", 3, 400, 1),
        ParameterSpec("rsi_period", "int", 14, "RSI period", "", 2, 100, 1),
        ParameterSpec("rsi_buy_min", "float", 50.0, "RSI trend floor", "Used in the trending branch", 0, 100, 0.5),
        ParameterSpec("rsi_oversold", "float", 30.0, "Oversold level", "Used in the ranging branch", 0, 100, 0.5),
        ParameterSpec("rsi_overbought", "float", 70.0, "Overbought level", "Used in the ranging branch", 0, 100, 0.5),
        ParameterSpec("atr_period", "int", 14, "ATR period", "", 2, 100, 1),
        ParameterSpec("atr_stop_mult", "float", 1.5, "ATR stop multiple", "", 0.1, 10, 0.1),
        ParameterSpec("reward_risk_target", "float", 2.0, "Reward:risk target", "", 0.1, 10, 0.1),
    ),
    supported_timeframes=("M15", "M30", "H1", "H4", "D1"),
    min_history=240,
    tags=("hybrid", "regime"),
    category="hybrid",
    required_indicators=("adx", "ema", "rsi", "atr"),
    entry_conditions=(
        "ADX at or above the split: follow the EMA stack (trending branch)",
        "ADX below the split: fade an RSI extreme (ranging branch)",
    ),
    exit_conditions=("protective stop hit", "target hit", "the active branch invalidates"),
    stop_logic="stop = entry -/+ atr_stop_mult x ATR(14)",
    take_profit_logic="target = entry +/- reward_risk_target x risk",
    invalidations=("the regime flips against the position",),
    suitable_regimes=("trending", "ranging", "momentum"),
)


def register_builtins() -> None:
    """Idempotent: importing twice must not double-register."""

    for spec in (
        EMA_TREND,
        EMA_CROSS,
        RSI_REVERSAL,
        MACD_MOMENTUM,
        BREAKOUT,
        MULTI_CONFIRMATION,
        HYBRID_REGIME,
    ):
        if not registry.has(spec.key):
            registry.register(spec)


register_builtins()
