"""EMA crossover strategy (no RSI, no ADX filter).

This exists to make the registry real: the platform previously had exactly one
strategy, so "assign a strategy to an engine" was a setting with one value. This
is a genuinely different rule set — a fast/slow EMA cross with an ATR stop and a
reward:risk target — which produces signals the trend strategy does not.

BUY   fast EMA crosses above slow EMA, and the close is above the slow EMA
SELL  fast EMA crosses below slow EMA, and the close is below the slow EMA

Stop-loss: ``atr_stop_mult`` x ATR(14).  Take-profit: ``reward_risk_target`` R.

Deliberately *not* included: any filter that would make it a copy of the trend
strategy. A crossover system is noisier on purpose; the risk gate and the session
policy are where quiet is supposed to come from.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.indicators.technical import add_indicators, ema
from app.strategies.base import Strategy, TradeSignal


@dataclass(frozen=True)
class EmaCrossConfig:
    ema_fast: int = 20
    ema_slow: int = 50
    atr_period: int = 14
    atr_stop_mult: float = 1.5
    reward_risk_target: float = 2.0
    #: Bars to look back for the cross. 1 means "the last closed bar".
    cross_lookback: int = 1

    def __post_init__(self) -> None:
        if self.ema_fast < 2:
            raise ValueError("ema_fast must be at least 2")
        if not 3 <= self.ema_slow <= 400:
            raise ValueError("ema_slow must be between 3 and 400")
        if self.ema_slow <= self.ema_fast:
            raise ValueError("ema_slow must be greater than ema_fast")
        if self.atr_period < 2:
            raise ValueError("atr_period must be at least 2")
        if not 0 < self.atr_stop_mult <= 10:
            raise ValueError("atr_stop_mult must be greater than 0 and at most 10")
        if not 0 < self.reward_risk_target <= 10:
            raise ValueError("reward_risk_target must be greater than 0 and at most 10")
        if not 1 <= self.cross_lookback <= 5:
            raise ValueError("cross_lookback must be between 1 and 5")

    def to_dict(self) -> dict:
        return {
            "ema_fast": self.ema_fast,
            "ema_slow": self.ema_slow,
            "atr_period": self.atr_period,
            "atr_stop_mult": self.atr_stop_mult,
            "reward_risk_target": self.reward_risk_target,
            "cross_lookback": self.cross_lookback,
        }


class EmaCrossStrategy(Strategy):
    name = "ema_cross"
    version = "1.0.0"
    required_history = 220

    def __init__(self, config: EmaCrossConfig | None = None) -> None:
        self.config = config or EmaCrossConfig()
        self.required_history = max(
            200, self.config.ema_slow + self.config.cross_lookback + 5
        )
        self._fast_column = f"ema{self.config.ema_fast}"
        self._slow_column = f"ema{self.config.ema_slow}"

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        prepared = add_indicators(frame)
        close = prepared["close"].astype(float)
        for span, column in (
            (self.config.ema_fast, self._fast_column),
            (self.config.ema_slow, self._slow_column),
        ):
            if column not in prepared.columns:
                prepared[column] = ema(close, span)
        return prepared

    def _atr_column(self, prepared: pd.DataFrame) -> str:
        """The ATR column this frame carries.

        The shared indicator set names it ``atr<N>``; older frames used ``atr``.
        Resolving it by name rather than assuming is what makes a configurable
        ``atr_period`` work at all.
        """

        for candidate in (f"atr{self.config.atr_period}", "atr14", "atr"):
            if candidate in prepared.columns:
                return candidate
        return "atr"

    def evaluate(self, prepared: pd.DataFrame, index: int = -1) -> TradeSignal | None:
        lookback = self.config.cross_lookback
        position = index if index >= 0 else len(prepared) + index
        if position < lookback + 1:
            return None
        row = prepared.iloc[position]
        previous = prepared.iloc[position - lookback]
        atr_column = self._atr_column(prepared)
        for column in (self._fast_column, self._slow_column, atr_column):
            if column not in prepared.columns or pd.isna(row[column]):
                return None
        fast = float(row[self._fast_column])
        slow = float(row[self._slow_column])
        prev_fast = float(previous[self._fast_column])
        prev_slow = float(previous[self._slow_column])
        if any(pd.isna(value) for value in (fast, slow, prev_fast, prev_slow)):
            return None

        close = float(row["close"])
        atr = float(row[atr_column])
        if atr <= 0:
            return None

        # A cross is a *change* of side between the two bars, not just a position.
        crossed_up = prev_fast <= prev_slow and fast > slow
        crossed_down = prev_fast >= prev_slow and fast < slow
        if crossed_up and close > slow:
            direction = "BUY"
            stop = close - self.config.atr_stop_mult * atr
            target = close + self.config.reward_risk_target * (close - stop)
            reasons = (
                f"ema{self.config.ema_fast} crossed above ema{self.config.ema_slow}",
                "close above the slow EMA",
            )
        elif crossed_down and close < slow:
            direction = "SELL"
            stop = close + self.config.atr_stop_mult * atr
            target = close - self.config.reward_risk_target * (stop - close)
            reasons = (
                f"ema{self.config.ema_fast} crossed below ema{self.config.ema_slow}",
                "close below the slow EMA",
            )
        else:
            return None

        return TradeSignal(
            strategy=self.name,
            symbol=str(row.get("symbol", "")),
            timeframe=str(row.get("timeframe", "")),
            direction=direction,
            bar_time=pd.Timestamp(
                row["timestamp"] if "timestamp" in prepared.columns else row["time"]
            ).to_pydatetime(),
            entry_price=close,
            stop_price=stop,
            target_price=target,
            atr=atr,
            rsi=float(row.get("rsi", 0.0) or 0.0),
            adx=float(row.get("adx", 0.0) or 0.0),
            reasons=reasons,
        )
