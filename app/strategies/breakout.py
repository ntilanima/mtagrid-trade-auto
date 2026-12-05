"""Squeeze breakout: trade the expansion after volatility has been compressed.

The entry condition has two parts and both matter. A breakout on its own fires constantly
in a busy market; the point of a *squeeze* is that the range before it was unusually
tight, so the expansion carries information. Bandwidth is measured against its own recent
distribution rather than a fixed number of pips, because "tight" scales with the pair and
the regime.

BUY   bandwidth is in the lowest ``squeeze_quantile`` of the last ``squeeze_lookback``
      bars, and close breaks above the highest high of the last ``breakout_lookback`` bars
SELL  the same squeeze, and close breaks below the lowest low of those bars

The breakout level excludes the current bar: including it would make "close above the
highest high" true on any bar that simply made a new high by definition.

Stop: ``atr_stop_mult`` x ATR. Target: ``reward_risk_target`` R.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.indicators.technical import add_indicators
from app.strategies.base import Strategy, TradeSignal


@dataclass(frozen=True)
class BreakoutConfig:
    #: Bars whose high/low defines the level being broken.
    breakout_lookback: int = 20
    #: Bars whose bandwidth distribution the squeeze is measured against.
    squeeze_lookback: int = 50
    #: Fraction of that distribution below which bandwidth counts as squeezed.
    squeeze_quantile: float = 0.30
    atr_period: int = 14
    atr_stop_mult: float = 1.5
    reward_risk_target: float = 2.0

    def __post_init__(self) -> None:
        if self.breakout_lookback < 2:
            raise ValueError("breakout_lookback must be at least 2")
        if self.squeeze_lookback < self.breakout_lookback:
            raise ValueError("squeeze_lookback must be at least breakout_lookback")
        if not 0 < self.squeeze_quantile < 1:
            raise ValueError("squeeze_quantile must be between 0 and 1")
        if self.atr_period < 2:
            raise ValueError("atr_period must be at least 2")
        if not 0 < self.atr_stop_mult <= 10:
            raise ValueError("atr_stop_mult must be greater than 0 and at most 10")
        if not 0 < self.reward_risk_target <= 10:
            raise ValueError("reward_risk_target must be greater than 0 and at most 10")

    def to_dict(self) -> dict:
        return {
            "breakout_lookback": self.breakout_lookback,
            "squeeze_lookback": self.squeeze_lookback,
            "squeeze_quantile": self.squeeze_quantile,
            "atr_period": self.atr_period,
            "atr_stop_mult": self.atr_stop_mult,
            "reward_risk_target": self.reward_risk_target,
        }


class BreakoutStrategy(Strategy):
    name = "breakout"
    version = "1.0.0"
    required_history = 260

    def __init__(self, config: BreakoutConfig | None = None) -> None:
        self.config = config or BreakoutConfig()
        self.required_history = max(
            220, self.config.squeeze_lookback + self.config.breakout_lookback + 30
        )
        self._atr_column = f"atr{self.config.atr_period}"

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        prepared = add_indicators(frame)
        #: Shifts exclude the current bar from its own breakout level. ``bb_width`` comes
        #: from the shared indicator set and is the volatility measure being compared.
        prepared["prior_high"] = (
            prepared["high"].astype(float).rolling(self.config.breakout_lookback).max().shift(1)
        )
        prepared["prior_low"] = (
            prepared["low"].astype(float).rolling(self.config.breakout_lookback).min().shift(1)
        )
        width = prepared["bb_width"].astype(float) if "bb_width" in prepared else None
        if width is not None:
            prepared["bandwidth_threshold"] = (
                width.rolling(self.config.squeeze_lookback).quantile(self.config.squeeze_quantile)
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
        prior_high = self._value(prepared, position, "prior_high")
        prior_low = self._value(prepared, position, "prior_low")
        width = self._value(prepared, position, "bb_width")
        threshold = self._value(prepared, position, "bandwidth_threshold")
        atr = self._value(prepared, position, self._atr_column) or self._value(
            prepared, position, "atr14"
        )
        rsi = self._value(prepared, position, "rsi14") or 0.0
        adx = self._value(prepared, position, "adx14") or 0.0
        if None in (close, prior_high, prior_low, width, threshold, atr) or atr <= 0:
            return None

        #: No squeeze, no trade: an expansion out of a normal range is just noise.
        if width > threshold:
            return None

        if close > prior_high:
            direction = "BUY"
        elif close < prior_low:
            direction = "SELL"
        else:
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
            rsi=float(rsi),
            adx=float(adx),
            reasons=(
                f"bandwidth {width:.4f} is inside the tightest "
                f"{self.config.squeeze_quantile:.0%} of the last {self.config.squeeze_lookback} bars",
                f"close broke the {self.config.breakout_lookback}-bar "
                f"{'high' if direction == 'BUY' else 'low'} "
                f"({prior_high if direction == 'BUY' else prior_low})",
            ),
        )
