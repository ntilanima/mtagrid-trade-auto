"""Multi-indicator confirmation: four independent conditions must agree.

The trend strategy already asks for a trend, momentum and strength — but each is a single
reading from one indicator. Here the *same* factors must agree in **two** forms each:

  trend      ``ema_fast`` above ``ema_slow``  **and**  close above ``ema_slow``
  momentum   RSI inside the buy band          **and**  MACD histogram positive and rising
  strength   ADX at or above ``adx_min``

Requiring two readings per factor is what makes this a different strategy rather than a
stricter ``ema_trend_rsi_adx``: price can sit above a fast EMA while the histogram is
already rolling over, and the two only line up on bars where the move is still being
paid for.

BUY   all three rows agree upward, SELL  all three agree downward

Stop: ``atr_stop_mult`` x ATR. Target: ``reward_risk_target`` R.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.indicators.technical import add_indicators, ema, macd
from app.strategies.base import Strategy, TradeSignal


@dataclass(frozen=True)
class MultiConfirmationConfig:
    ema_fast: int = 50
    ema_slow: int = 200
    rsi_period: int = 14
    rsi_buy_min: float = 50.0
    rsi_buy_max: float = 70.0
    rsi_sell_min: float = 30.0
    rsi_sell_max: float = 50.0
    adx_min: float = 20.0
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    atr_period: int = 14
    atr_stop_mult: float = 1.5
    reward_risk_target: float = 2.0

    def __post_init__(self) -> None:
        if not 2 <= self.ema_fast < self.ema_slow <= 400:
            raise ValueError("ema_fast must be below ema_slow and both within 2-400")
        if self.rsi_period < 2:
            raise ValueError("rsi_period must be at least 2")
        if not 0 <= self.rsi_buy_min < self.rsi_buy_max <= 100:
            raise ValueError("RSI buy band must satisfy 0 <= min < max <= 100")
        if not 0 <= self.rsi_sell_min < self.rsi_sell_max <= 100:
            raise ValueError("RSI sell band must satisfy 0 <= min < max <= 100")
        if not 0 <= self.adx_min <= 60:
            raise ValueError("adx_min must be between 0 and 60")
        if not 2 <= self.macd_fast < self.macd_slow <= 200:
            raise ValueError("macd_fast must be below macd_slow and both within 2-200")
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
            "ema_fast": self.ema_fast,
            "ema_slow": self.ema_slow,
            "rsi_period": self.rsi_period,
            "rsi_buy_min": self.rsi_buy_min,
            "rsi_buy_max": self.rsi_buy_max,
            "rsi_sell_min": self.rsi_sell_min,
            "rsi_sell_max": self.rsi_sell_max,
            "adx_min": self.adx_min,
            "macd_fast": self.macd_fast,
            "macd_slow": self.macd_slow,
            "macd_signal": self.macd_signal,
            "atr_period": self.atr_period,
            "atr_stop_mult": self.atr_stop_mult,
            "reward_risk_target": self.reward_risk_target,
        }

class MultiConfirmationStrategy(Strategy):
    name = "multi_confirmation"
    version = "1.0.0"
    required_history = 260

    def __init__(self, config: MultiConfirmationConfig | None = None) -> None:
        self.config = config or MultiConfirmationConfig()
        self.required_history = max(
            220, self.config.ema_slow + 5, self.config.macd_slow + self.config.macd_signal + 20
        )
        self._fast = f"ema{self.config.ema_fast}"
        self._slow = f"ema{self.config.ema_slow}"
        self._atr = f"atr{self.config.atr_period}"

    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        prepared = add_indicators(frame)
        close = prepared["close"].astype(float)
        for span, column in ((self.config.ema_fast, self._fast), (self.config.ema_slow, self._slow)):
            if column not in prepared.columns:
                prepared[column] = ema(close, span)
        series = macd(
            close,
            fast=self.config.macd_fast,
            slow=self.config.macd_slow,
            signal=self.config.macd_signal,
        )
        prepared["hist"] = series["macd_hist"]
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

    def _agrees(self, prepared: pd.DataFrame, position: int, direction: str) -> tuple[bool, list[str]]:
        close = self._value(prepared, position, "close")
        fast = self._value(prepared, position, self._fast)
        slow = self._value(prepared, position, self._slow)
        hist = self._value(prepared, position, "hist")
        prior_hist = self._value(prepared, position - 1, "hist")
        rsi = self._value(prepared, position, f"rsi{self.config.rsi_period}") or self._value(
            prepared, position, "rsi14"
        )
        adx = self._value(prepared, position, "adx14")
        if None in (close, fast, slow, hist, prior_hist, rsi, adx):
            return False, []
        if adx < self.config.adx_min:
            return False, []

        if direction == "BUY":
            trend = fast > slow and close > slow
            momentum = self.config.rsi_buy_min <= rsi <= self.config.rsi_buy_max and hist > 0 and hist > prior_hist
        else:
            trend = fast < slow and close < slow
            momentum = self.config.rsi_sell_min <= rsi <= self.config.rsi_sell_max and hist < 0 and hist < prior_hist
        if not (trend and momentum):
            return False, []
        return True, [
            f"trend: EMA{self.config.ema_fast} {'above' if direction == 'BUY' else 'below'} "
            f"EMA{self.config.ema_slow} and close beyond it",
            f"momentum: RSI {rsi:.1f} in band, MACD histogram {hist:.6f} "
            f"{'rising' if direction == 'BUY' else 'falling'}",
            f"strength: ADX {adx:.1f} at or above {self.config.adx_min}",
        ]

    def evaluate(self, prepared: pd.DataFrame, index: int = -1) -> TradeSignal | None:
        if len(prepared) < 3:
            return None
        position = index if index >= 0 else len(prepared) + index
        if position < 2:
            return None

        close = self._value(prepared, position, "close")
        atr = self._value(prepared, position, self._atr) or self._value(prepared, position, "atr14")
        rsi = self._value(prepared, position, "rsi14") or 0.0
        adx = self._value(prepared, position, "adx14") or 0.0
        if close is None or atr is None or atr <= 0:
            return None

        direction = None
        reasons: list[str] = []
        for candidate in ("BUY", "SELL"):
            agrees, detail = self._agrees(prepared, position, candidate)
            if agrees:
                direction, reasons = candidate, detail
                break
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
            reasons=tuple(reasons),
        )
