"""RSI reversal: buy exhaustion in a range, sell it back.

The first strategy here that is *not* a trend follower. Its premise is the opposite of
the trend rules: a strong trend makes an RSI extreme a continuation signal, a quiet range
makes it a reversal signal — so the ADX ceiling is part of the entry, not a filter bolted
on afterwards.

BUY   RSI crosses back up through ``rsi_oversold`` while ADX is below ``adx_max``
SELL  RSI crosses back down through ``rsi_overbought`` while ADX is below ``adx_max``

"Crosses back through" matters: a level that is merely still below the threshold is an
ongoing oversold condition, not a fresh reversal, and entering on it would buy every bar
of a decline.

Stop: ``atr_stop_mult`` x ATR. Target: ``reward_risk_target`` R.

Everything read here is causal — RSI, ADX and ATR are computed from bars up to the one
being evaluated. The confirmed swing-pivot columns are deliberately not used: they are
only known some bars later, which is look-ahead in a backtest.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.indicators.technical import add_indicators
from app.strategies.base import Strategy, TradeSignal


@dataclass(frozen=True)
class RsiReversalConfig:
    rsi_period: int = 14
    atr_period: int = 14
    #: RSI level a decline has to come back up through to buy.
    rsi_oversold: float = 30.0
    #: RSI level a rally has to come back down through to sell.
    rsi_overbought: float = 70.0
    #: Above this ADX the rule stands down: extremes continue in trends.
    adx_max: float = 20.0
    atr_stop_mult: float = 1.5
    reward_risk_target: float = 2.0

    def __post_init__(self) -> None:
        if self.rsi_period < 2:
            raise ValueError("rsi_period must be at least 2")
        if self.atr_period < 2:
            raise ValueError("atr_period must be at least 2")
        if not 0 < self.rsi_oversold < self.rsi_overbought < 100:
            raise ValueError("oversold must be below overbought, both inside 0-100")
        if not 0 <= self.adx_max <= 60:
            raise ValueError("adx_max must be between 0 and 60")
        if not 0 < self.atr_stop_mult <= 10:
            raise ValueError("atr_stop_mult must be greater than 0 and at most 10")
        if not 0 < self.reward_risk_target <= 10:
            raise ValueError("reward_risk_target must be greater than 0 and at most 10")

    def to_dict(self) -> dict:
        return {
            "rsi_period": self.rsi_period,
            "atr_period": self.atr_period,
            "rsi_oversold": self.rsi_oversold,
            "rsi_overbought": self.rsi_overbought,
            "adx_max": self.adx_max,
            "atr_stop_mult": self.atr_stop_mult,
            "reward_risk_target": self.reward_risk_target,
        }

class RsiReversalStrategy(Strategy):
    name = "rsi_reversal"
    version = "1.0.0"
    required_history = 260

    def __init__(self, config: RsiReversalConfig | None = None) -> None:
        self.config = config or RsiReversalConfig()
        self.required_history = max(220, self.config.rsi_period + self.config.atr_period + 40)
        self._rsi_column = f"rsi{self.config.rsi_period}"
        self._atr_column = f"atr{self.config.atr_period}"

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        prepared = add_indicators(frame)
        if self._rsi_column not in prepared.columns:
            #: The shared set carries rsi14; a different period is computed here with the
            #: same helper, so the maths does not fork.
            from app.indicators.technical import rsi

            prepared[self._rsi_column] = rsi(
                prepared["close"].astype(float), self.config.rsi_period
            )
        return prepared

    @staticmethod
    def _value(prepared: pd.DataFrame, index: int, column: str) -> float | None:
        if column not in prepared.columns:
            return None
        try:
            value = float(prepared[column].iloc[index])
        except (IndexError, TypeError, ValueError):
            return None
        return None if value != value else value

    def evaluate(self, prepared: pd.DataFrame, index: int = -1) -> TradeSignal | None:
        if len(prepared) < 3:
            return None
        position = index if index >= 0 else len(prepared) + index
        if position < 2:
            return None

        close = self._value(prepared, position, "close")
        current_rsi = self._value(prepared, position, self._rsi_column)
        previous_rsi = self._value(prepared, position - 1, self._rsi_column)
        adx = self._value(prepared, position, "adx14")
        atr = self._value(prepared, position, self._atr_column) or self._value(
            prepared, position, "atr14"
        )
        if None in (close, current_rsi, previous_rsi, adx, atr) or atr <= 0:
            return None

        #: Stand down in a trend: an extreme there is continuation, not exhaustion.
        if adx >= self.config.adx_max:
            return None

        level = None
        direction = None
        if previous_rsi <= self.config.rsi_oversold < current_rsi:
            direction, level = "BUY", self.config.rsi_oversold
        elif previous_rsi >= self.config.rsi_overbought > current_rsi:
            direction, level = "SELL", self.config.rsi_overbought
        if direction is None:
            return None

        stop_distance = atr * self.config.atr_stop_mult
        target_distance = stop_distance * self.config.reward_risk_target
        if direction == "BUY":
            stop, target = close - stop_distance, close + target_distance
        else:
            stop, target = close + stop_distance, close - target_distance

        bar_time = prepared["timestamp"].iloc[position]
        return TradeSignal(
            strategy=self.name,
            symbol=str(prepared["symbol"].iloc[position]),
            timeframe=str(prepared["timeframe"].iloc[position]),
            direction=direction,
            bar_time=bar_time.to_pydatetime() if hasattr(bar_time, "to_pydatetime") else bar_time,
            entry_price=float(close),
            stop_price=float(stop),
            target_price=float(target),
            atr=float(atr),
            rsi=float(current_rsi),
            adx=float(adx),
            reasons=(
                f"RSI({self.config.rsi_period}) crossed back through {level} "
                f"({'up' if direction == 'BUY' else 'down'})",
                f"ADX {adx:.1f} below the {self.config.adx_max} ceiling, so the market is ranging",
            ),
        )
