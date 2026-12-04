"""EURUSD H1 trend-following strategy (EMA + RSI + ADX).

BUY
  * EMA50 above EMA200 (trend filter)
  * price pulls back below EMA50 and closes back above it (reclaim)
  * RSI(14) between 50 and 68
  * ADX(14) at or above the configured trend-strength floor

SELL
  * EMA50 below EMA200
  * price rallies above EMA50 and closes back below it
  * RSI(14) between 32 and 50
  * ADX(14) at or above the floor

Stop-loss: 1.5 x ATR(14).  Take-profit: 2R.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.indicators.technical import add_indicators, ema
from app.strategies.base import Strategy, TradeSignal


@dataclass(frozen=True)
class EmaTrendConfig:
    ema_fast: int = 50
    ema_slow: int = 200
    rsi_period: int = 14
    atr_period: int = 14
    adx_period: int = 14
    adx_min: float = 20.0
    rsi_buy_min: float = 50.0
    rsi_buy_max: float = 68.0
    rsi_sell_min: float = 32.0
    rsi_sell_max: float = 50.0
    atr_stop_mult: float = 1.5
    reward_risk_target: float = 2.0
    pullback_lookback: int = 8

    def __post_init__(self) -> None:
        if self.ema_fast < 2:
            raise ValueError("ema_fast must be at least 2")
        if not 2 <= self.ema_slow <= 400:
            raise ValueError("ema_slow must be between 2 and 400")
        if self.ema_slow <= self.ema_fast:
            raise ValueError("ema_slow must be greater than ema_fast")
        if self.pullback_lookback < 1:
            raise ValueError("pullback_lookback must be at least 1")
        if not 0 < self.atr_stop_mult <= 10:
            raise ValueError("atr_stop_mult must be greater than 0 and at most 10")
        if not 0 < self.reward_risk_target <= 10:
            raise ValueError("reward_risk_target must be greater than 0 and at most 10")
        if not 0 <= self.adx_min <= 100:
            raise ValueError("adx_min must be between 0 and 100")
        for name, lower, upper in (
            ("rsi_buy", self.rsi_buy_min, self.rsi_buy_max),
            ("rsi_sell", self.rsi_sell_min, self.rsi_sell_max),
        ):
            if not 0 <= lower < upper <= 100:
                raise ValueError(f"{name} range must satisfy 0 <= min < max <= 100")

    def to_dict(self) -> dict:
        return {
            "ema_fast": self.ema_fast,
            "ema_slow": self.ema_slow,
            "rsi_period": self.rsi_period,
            "atr_period": self.atr_period,
            "adx_period": self.adx_period,
            "adx_min": self.adx_min,
            "rsi_buy_range": [self.rsi_buy_min, self.rsi_buy_max],
            "rsi_sell_range": [self.rsi_sell_min, self.rsi_sell_max],
            "atr_stop_mult": self.atr_stop_mult,
            "reward_risk_target": self.reward_risk_target,
            "pullback_lookback": self.pullback_lookback,
        }


class EmaTrendStrategy(Strategy):
    name = "ema_trend_rsi_adx"
    version = "1.0.0"
    required_history = 260

    def __init__(self, config: EmaTrendConfig | None = None) -> None:
        self.config = config or EmaTrendConfig()
        self.required_history = max(
            220, self.config.ema_slow + self.config.pullback_lookback + 2
        )
        self._fast_column = f"ema{self.config.ema_fast}"
        self._slow_column = f"ema{self.config.ema_slow}"

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        prepared = add_indicators(frame)
        # The shared indicator set carries EMA 20/50/100/200.  Any other span a
        # sweep asks for is computed with the same seeded formula.
        close = prepared["close"].astype(float)
        for column in (self._fast_column, self._slow_column):
            if column not in prepared.columns:
                prepared[column] = ema(close, int(column[3:]))
        return prepared

    def params(self) -> dict:
        return {"name": self.name, "config": self.config.to_dict()}

    def evaluate(  # noqa: C901 - explicit conditions are clearer than a table
        self, prepared: pd.DataFrame, index: int = -1
    ) -> TradeSignal | None:
        cfg = self.config
        if len(prepared) == 0:
            return None
        if index < 0:
            index = len(prepared) + index
        if index < self.required_history or index >= len(prepared):
            return None

        # Scalar access via ``iat`` avoids materialising a Series per row,
        # which dominates runtime when sweeping thousands of bars.
        close_series = prepared["close"]
        fast_series = prepared[self._fast_column]
        close = float(close_series.iat[index])
        ema_fast = float(fast_series.iat[index])
        ema_slow = float(prepared[self._slow_column].iat[index])
        prev_close = float(close_series.iat[index - 1])
        prev_fast = float(fast_series.iat[index - 1])
        rsi_value = float(prepared["rsi14"].iat[index])
        adx_value = float(prepared["adx14"].iat[index])
        atr_value = float(prepared["atr14"].iat[index])
        signal_symbol = str(prepared["symbol"].iat[index])
        signal_timeframe = str(prepared["timeframe"].iat[index])
        signal_time = pd.Timestamp(prepared["timestamp"].iat[index]).to_pydatetime()

        if any(
            pd.isna(value)
            for value in (close, ema_fast, ema_slow, prev_close, prev_fast, rsi_value, adx_value, atr_value)
        ):
            return None
        if atr_value <= 0 or adx_value < cfg.adx_min:
            return None

        window = close_series.iloc[index - cfg.pullback_lookback : index]
        recent_close_low = float(window.min())
        recent_close_high = float(window.max())

        bullish_trend = ema_fast > ema_slow
        bearish_trend = ema_fast < ema_slow

        pulled_back = recent_close_low < ema_fast
        rallied = recent_close_high > ema_fast

        crossed_up = prev_close <= prev_fast and close > ema_fast
        crossed_down = prev_close >= prev_fast and close < ema_fast

        if (
            bullish_trend
            and pulled_back
            and crossed_up
            and cfg.rsi_buy_min <= rsi_value <= cfg.rsi_buy_max
        ):
            stop = close - cfg.atr_stop_mult * atr_value
            risk = close - stop
            target = close + cfg.reward_risk_target * risk
            return TradeSignal(
                strategy=self.name,
                symbol=signal_symbol,
                timeframe=signal_timeframe,
                direction="BUY",
                bar_time=signal_time,
                entry_price=close,
                stop_price=stop,
                target_price=target,
                atr=atr_value,
                rsi=rsi_value,
                adx=adx_value,
                reasons=(
                    f"EMA{cfg.ema_fast} above EMA{cfg.ema_slow}",
                    "Close reclaimed EMA50 after a pullback",
                    f"RSI {rsi_value:.1f} within {cfg.rsi_buy_min:.0f}-{cfg.rsi_buy_max:.0f}",
                    f"ADX {adx_value:.1f} >= {cfg.adx_min:.0f}",
                ),
            )

        if (
            bearish_trend
            and rallied
            and crossed_down
            and cfg.rsi_sell_min <= rsi_value <= cfg.rsi_sell_max
        ):
            stop = close + cfg.atr_stop_mult * atr_value
            risk = stop - close
            target = close - cfg.reward_risk_target * risk
            return TradeSignal(
                strategy=self.name,
                symbol=signal_symbol,
                timeframe=signal_timeframe,
                direction="SELL",
                bar_time=signal_time,
                entry_price=close,
                stop_price=stop,
                target_price=target,
                atr=atr_value,
                rsi=rsi_value,
                adx=adx_value,
                reasons=(
                    f"EMA{cfg.ema_fast} below EMA{cfg.ema_slow}",
                    "Close lost EMA50 after a rally",
                    f"RSI {rsi_value:.1f} within {cfg.rsi_sell_min:.0f}-{cfg.rsi_sell_max:.0f}",
                    f"ADX {adx_value:.1f} >= {cfg.adx_min:.0f}",
                ),
            )

        return None
