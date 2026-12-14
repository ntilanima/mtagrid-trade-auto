"""Strategy framework contracts.

Strategies are deterministic: the same bars always produce the same signal.
``evaluate`` only reads bars up to ``index`` so it can be used in a bar-by-bar
backtest without look-ahead bias.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

import pandas as pd

from app.market_clock import effective_now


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
    #: Optional identity and provenance.  Kept optional so every existing strategy
    #: keeps constructing a signal exactly as it did; a caller that needs to trace a
    #: signal through the ledger can attach it without changing the strategy contract.
    signal_id: str = ""
    account_id: str = ""
    #: The strategy's own confidence, when it publishes one.  ``None`` means "not
    #: estimated", which is not the same as a neutral 0.5 and is not invented here.
    confidence: float | None = None
    #: A signal that is still valid after this moment must not be acted on: a bar
    #: evaluated late is a stale plan, not a current one.
    expires_at: datetime | None = None

    def expired(self, now: datetime | None = None) -> bool:
        """Whether this plan is past its validity window.

        Measured on market time: during the weekly FX closure no bar closes, so
        a plan built on the last bar has not aged. Otherwise a Friday close would
        be refused as expired for the whole weekend.
        """

        if self.expires_at is None:
            return False
        moment = effective_now(now or datetime.now(UTC))
        expires = self.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return moment >= expires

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
        payload["expires_at"] = (
            None if self.expires_at is None else self.expires_at.isoformat()
        )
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
        """Every parameter that determined this strategy's signals.

        The backtest record stores this so a run can be reproduced. A strategy that
        reported only its name lost the configuration: ``rsi_reversal`` runs were
        persisted with ``config: {}``, which makes a stored run impossible to repeat.
        Any config exposing ``to_dict`` is included, so a new strategy inherits this.
        """

        payload = {"name": self.name, "required_history": self.required_history}
        config = getattr(self, "config", None)
        to_dict = getattr(config, "to_dict", None)
        if callable(to_dict):
            payload["config"] = to_dict()
        return payload
