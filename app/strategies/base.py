"""Strategy framework contracts.

Strategies are deterministic: the same bars always produce the same signal.
``evaluate`` only reads bars up to ``index`` so it can be used in a bar-by-bar
backtest without look-ahead bias.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime

import pandas as pd


@dataclass(frozen=True)
class TradeSignal:
    strategy: str
    symbol: str
    timeframe: str
    direction: str
    bar_time: datetime
    entry_price: float
    stop_price: float
    target_price: float
    atr: float
    rsi: float
    adx: float
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def risk_per_unit(self) -> float:
        return abs(self.entry_price - self.stop_price)

    @property
    def reward_risk(self) -> float:
        risk = self.risk_per_unit
        if risk <= 0:
            return 0.0
        return abs(self.target_price - self.entry_price) / risk

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["reasons"] = list(self.reasons)
        payload["bar_time"] = self.bar_time.isoformat()
        payload["reward_risk"] = round(self.reward_risk, 3)
        for key in ("entry_price", "stop_price", "target_price", "atr", "rsi", "adx"):
            payload[key] = round(float(payload[key]), 6)
        return payload


class Strategy(ABC):
    """Base class for deterministic, indicator-driven strategies."""

    name: str = "unnamed"
    required_history: int = 250

    @abstractmethod
    def prepare(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Return ``frame`` with every column the strategy needs."""

    @abstractmethod
    def evaluate(self, prepared: pd.DataFrame, index: int = -1) -> TradeSignal | None:
        """Return a signal for the bar at ``index`` (default: latest bar)."""

    def latest_signal(self, frame: pd.DataFrame) -> TradeSignal | None:
        return self.evaluate(self.prepare(frame))

    def params(self) -> dict:
        return {"name": self.name, "required_history": self.required_history}
