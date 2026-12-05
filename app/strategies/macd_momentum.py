"""MACD momentum: enter on a histogram zero-cross in the direction of the trend.

The rules here are impulse-based, not level-based: the trigger is the MACD histogram
changing sign, confirmed by price being on the trend side of the slow EMA. That is a
different question from "is price above a moving average" (``ema_trend_rsi_adx``) and from
"did two averages cross" (``ema_cross``): the histogram can flip while both EMAs keep
their order, which is the case this strategy exists to trade.

BUY   MACD histogram crosses from <= 0 to > 0, close above the slow EMA
SELL  MACD histogram crosses from >= 0 to < 0, close below the slow EMA

The MACD periods are parameters rather than the usual 12/26/9 constants, because the
histogram's scale — and therefore how often it crosses — depends on them.

Stop: ``atr_stop_mult`` x ATR. Target: ``reward_risk_target`` R.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.indicators.technical import add_indicators, ema, macd
from app.strategies.base import Strategy, TradeSignal


@dataclass(frozen=True)
class MacdMomentumConfig:
    ema_slow: int = 200
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    atr_period: int = 14
    atr_stop_mult: float = 1.5
    reward_risk_target: float = 2.0

    def __post_init__(self) -> None:
        if not 3 <= self.ema_slow <= 400:
            raise ValueError("ema_slow must be between 3 and 400")
        if self.macd_fast < 2:
            raise ValueError("macd_fast must be at least 2")
        if not self.macd_fast < self.macd_slow <= 200:
            raise ValueError("macd_slow must be greater than macd_fast and at most 200")
        if self.macd_signal < 2:
            raise ValueError("macd_signal must be at least 2")
        if self.atr_period < 2:
            raise ValueError("atr_period must be at least 2")
        if not 0 < self.atr_stop_mult <= 10:
            raise ValueError("atr_stop_mult must be greater than 0 and at most 10")
        if not 0 < self.reward_risk_target <= 10:
            raise ValueError("reward_risk_target must be greater than 0 and at most 10")

    def to_dict(self) -> dict:
        return {
            "ema_slow": self.ema_slow,
            "macd_fast": self.macd_fast,
            "macd_slow": self.macd_slow,
            "macd_signal": self.macd_signal,
            "atr_period": self.atr_period,
            "atr_stop_mult": self.atr_stop_mult,
            "reward_risk_target": self.reward_risk_target,
        }


class MacdMomentumStrategy(Strategy):
    name = "macd_momentum"
    version = "1.0.0"
    required_history = 260

    def __init__(self, config: MacdMomentumConfig | None = None) -> None:
        self.config = config or MacdMomentumConfig()
        self.required_history = max(
            220, self.config.ema_slow + 5, self.config.macd_slow + self.config.macd_signal + 20
        )
        self._histogram = "hist"
        self._trend_column = f"ema{self.config.ema_slow}"
        self._atr_column = f"atr{self.config.atr_period}"

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        prepared = add_indicators(frame)
        close = prepared["close"].astype(float)
        #: Recomputed rather than reused: the shared frame's ``macd_hist`` is the fixed
        #: 12/26/9 series, and this strategy's periods are parameters.
        series = macd(
            close,
            fast=self.config.macd_fast,
            slow=self.config.macd_slow,
            signal=self.config.macd_signal,
        )
        prepared[self._histogram] = series["macd_hist"]
        if self._trend_column not in prepared.columns:
            prepared[self._trend_column] = ema(close, self.config.ema_slow)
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
        trend = self._value(prepared, position, self._trend_column)
        hist = self._value(prepared, position, self._histogram)
        previous = self._value(prepared, position - 1, self._histogram)
        atr = self._value(prepared, position, self._atr_column) or self._value(
            prepared, position, "atr14"
        )
        rsi = self._value(prepared, position, "rsi14") or 0.0
        adx = self._value(prepared, position, "adx14") or 0.0
        if None in (close, trend, hist, previous, atr) or atr <= 0:
            return None

        direction = None
        if previous <= 0 < hist and close > trend:
            direction = "BUY"
        elif previous >= 0 > hist and close < trend:
            direction = "SELL"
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
            rsi=float(rsi),
            adx=float(adx),
            reasons=(
                f"MACD({self.config.macd_fast}/{self.config.macd_slow}/{self.config.macd_signal}) "
                f"histogram crossed {'above' if direction == 'BUY' else 'below'} zero",
                f"close is {'above' if direction == 'BUY' else 'below'} EMA{self.config.ema_slow}",
            ),
        )
