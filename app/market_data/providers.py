"""Built-in market-data providers."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

from app.market_data.base import MarketDataProvider, ProviderError, ProviderHealth
from app.market_data.instruments import normalise_symbol, normalise_timeframe
from app.market_data.quality import normalise_candles
from app.market_data.synthetic import generate_synthetic_candles


class SyntheticProvider(MarketDataProvider):
    """Deterministic generated prices. Never presented as market data."""

    name = "synthetic"
    is_synthetic = True
    description = (
        "Deterministic generated candles for tests, demos and UI wiring. "
        "Not broker data and not usable for real trading decisions."
    )

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        end: datetime | None = None,
    ) -> pd.DataFrame:
        frame = generate_synthetic_candles(symbol, timeframe, limit, end=end)
        return normalise_candles(frame, symbol, timeframe, source=self.name)

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            name=self.name,
            healthy=True,
            simulated=True,
            detail=self.description,
        )


class CSVProvider(MarketDataProvider):
    """Read candles from a CSV file (reference datasets, imports)."""

    name = "csv"
    is_synthetic = False

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if not self.path.exists():
            raise ProviderError(f"CSV file not found: {self.path}")
        self.description = f"CSV candle file: {self.path.name}"

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        end: datetime | None = None,
    ) -> pd.DataFrame:
        symbol = normalise_symbol(symbol)
        timeframe = normalise_timeframe(timeframe)
        frame = pd.read_csv(self.path)
        normalised = normalise_candles(frame, symbol, timeframe, source=self.name)
        if end is not None:
            normalised = normalised[normalised["timestamp"] <= pd.Timestamp(end, tz="UTC")]
        return normalised.tail(limit).reset_index(drop=True)

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            name=self.name,
            healthy=self.path.exists(),
            simulated=False,
            detail=self.description,
        )
