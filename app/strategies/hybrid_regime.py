"""Hybrid regime switch: the ADX decides *which* rule applies, not whether to trade.

Trend following and mean reversion fail in each other's conditions. Rather than pick one,
this strategy reads the regime from ADX and applies the rule that suits it:

  trending (ADX >= ``adx_min``)   BUY when EMA fast is above EMA slow and close is above
                                  the fast EMA and RSI is above ``rsi_buy_min``;
                                  SELL mirrored
  ranging  (ADX <  ``adx_min``)   BUY when RSI crosses back up through ``rsi_oversold``;
                                  SELL when RSI crosses back down through ``rsi_overbought``

The point of a switch is that *both* branches exist: a strategy that only ever fires in
one regime is a trend rule with a filter, and this is not that. Which branch produced a
signal is stated in its reasons, so an operator can see why it acted.

Stop: ``atr_stop_mult`` x ATR. Target: ``reward_risk_target`` R.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.indicators.technical import add_indicators, ema, rsi
from app.strategies.base import Strategy, TradeSignal


@dataclass(frozen=True)
class HybridRegimeConfig:
    #: ADX at or above this is treated as trending; below it, as ranging.
    adx_min: float = 25.0
    ema_fast: int = 50
    ema_slow: int = 200
    rsi_period: int = 14
    rsi_buy_min: float = 50.0
    rsi_oversold: float = 30.0
    rsi_overbought: float = 70.0
    atr_period: int = 14
    atr_stop_mult: float = 1.5
    reward_risk_target: float = 2.0

    def __post_init__(self) -> None:
        if not 0 <= self.adx_min <= 60:
            raise ValueError("adx_min must be between 0 and 60")
        if not 2 <= self.ema_fast < self.ema_slow <= 400:
            raise ValueError("ema_fast must be below ema_slow and both within 2-400")
        if self.rsi_period < 2:
            raise ValueError("rsi_period must be at least 2")
        if not 0 <= self.rsi_buy_min <= 100:
            raise ValueError("rsi_buy_min must be between 0 and 100")
        if not 0 < self.rsi_oversold < self.rsi_overbought < 100:
            raise ValueError("oversold must be below overbought, both inside 0-100")
        if self.atr_period < 2:
            raise ValueError("atr_period must be at least 2")
        if not 0 < self.atr_stop_mult <= 10:
            raise ValueError("atr_stop_mult must be greater than 0 and at most 10")
        if not 0 < self.reward_risk_target <= 10:
            raise ValueError("reward_risk_target must be greater than 0 and at most 10")

    def to_dict(self) -> dict:
        return {
            "adx_min": self.adx_min,
            "ema_fast": self.ema_fast,
            "ema_slow": self.ema_slow,
            "rsi_period": self.rsi_period,
            "rsi_buy_min": self.rsi_buy_min,
            "rsi_oversold": self.rsi_oversold,
            "rsi_overbought": self.rsi_overbought,
            "atr_period": self.atr_period,
            "atr_stop_mult": self.atr_stop_mult,
            "reward_risk_target": self.reward_risk_target,
        }


class HybridRegimeStrategy(Strategy):
    name = "hybrid_regime"
    version = "1.0.0"
    required_history = 260

    def __init__(self, config: HybridRegimeConfig | None = None) -> None:
        self.config = config or HybridRegimeConfig()
        self.required_history = max(220, self.config.ema_slow + 5, self.config.rsi_period + 40)
        self._fast = f"ema{self.config.ema_fast}"
        self._slow = f"ema{self.config.ema_slow}"
        self._rsi = f"rsi{self.config.rsi_period}"
        self._atr = f"atr{self.config.atr_period}"

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        prepared = add_indicators(frame)
        close = prepared["close"].astype(float)
        for span, column in ((self.config.ema_fast, self._fast), (self.config.ema_slow, self._slow)):
            if column not in prepared.columns:
                prepared[column] = ema(close, span)
        if self._rsi not in prepared.columns:
            prepared[self._rsi] = rsi(close, self.config.rsi_period)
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
        fast = self._value(prepared, position, self._fast)
        slow = self._value(prepared, position, self._slow)
        current_rsi = self._value(prepared, position, self._rsi) or self._value(
            prepared, position, "rsi14"
        )
        previous_rsi = self._value(prepared, position - 1, self._rsi) or self._value(
            prepared, position - 1, "rsi14"
        )
        adx = self._value(prepared, position, "adx14")
        atr = self._value(prepared, position, self._atr) or self._value(prepared, position, "atr14")
        if None in (close, fast, slow, current_rsi, previous_rsi, adx, atr) or atr <= 0:
            return None

        trending = adx >= self.config.adx_min
        direction = None
        regime_reason = None
        if trending:
            #: Event-based, not state-based: a reclaim of the fast EMA while the stack is
            #: aligned. Testing only "price is above the fast EMA" is true on almost every
            #: bar of a trend, which would emit the same signal continuously — measured at
            #: 38% of bars, against 0.3% for the trend strategy it is meant to complement.
            prior_close = self._value(prepared, position - 1, "close")
            prior_fast = self._value(prepared, position - 1, self._fast)
            if prior_close is None or prior_fast is None:
                return None
            reclaimed_up = prior_close <= prior_fast < close
            reclaimed_down = prior_close >= prior_fast > close
            if fast > slow and reclaimed_up and current_rsi > self.config.rsi_buy_min:
                direction = "BUY"
            elif fast < slow and reclaimed_down and current_rsi < (100 - self.config.rsi_buy_min):
                direction = "SELL"
            regime_reason = (
                f"trending: ADX {adx:.1f} at or above {self.config.adx_min}, "
                f"price reclaimed EMA{self.config.ema_fast} with the stack aligned"
            )
        else:
            if previous_rsi <= self.config.rsi_oversold < current_rsi:
                direction = "BUY"
            elif previous_rsi >= self.config.rsi_overbought > current_rsi:
                direction = "SELL"
            regime_reason = (
                f"ranging: ADX {adx:.1f} below {self.config.adx_min}, fading an RSI extreme"
            )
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
                regime_reason,
                f"RSI({self.config.rsi_period}) at {current_rsi:.1f}, "
                f"EMA{self.config.ema_fast} {fast:.5f} vs EMA{self.config.ema_slow} {slow:.5f}",
            ),
        )
