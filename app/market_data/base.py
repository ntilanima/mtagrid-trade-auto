"""Market-data provider contract.

A provider returns *normalised* OHLCV frames.  Every candle carries the
identifier of its source, and every provider states whether its data is
synthetic.  Synthetic data is only ever used for tests, demos and the mock
cTrader feed, and is never presented as broker data.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime

import pandas as pd

CANDLE_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]
FRAME_COLUMNS = CANDLE_COLUMNS + ["symbol", "timeframe", "source"]


@dataclass(frozen=True)
class ProviderHealth:
    name: str
    healthy: bool
    simulated: bool
    detail: str
    token_valid: bool | None = None
    token_expires_in_seconds: int | None = None
    #: True only after a real response from the provider.  It is never derived
    #: from configuration, so "credentials present" cannot look healthy.
    verified: bool | None = None
    last_bar_at: str | None = None
    last_success_at: str | None = None
    last_attempt_at: str | None = None
    last_error: str | None = None
    transport: str | None = None
    last_symbol: str | None = None
    last_timeframe: str | None = None
    rows: int | None = None
    fresh: bool | None = None
    age_minutes: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class MarketDataProvider(ABC):
    """Read-only historical candle source."""

    name: str = "unconfigured"
    is_synthetic: bool = False
    description: str = ""

    @abstractmethod
    def fetch_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        end: datetime | None = None,
    ) -> pd.DataFrame:
        """Return the last ``limit`` closed candles, oldest first, UTC."""

    def health(self) -> ProviderHealth:  # pragma: no cover - overridden
        return ProviderHealth(
            name=self.name,
            healthy=True,
            simulated=self.is_synthetic,
            detail=self.description,
        )


class ProviderError(RuntimeError):
    """Raised when a provider cannot deliver requested data."""


class DataSourceConflict(RuntimeError):
    """Raised when data from incompatible sources would be mixed in storage."""
