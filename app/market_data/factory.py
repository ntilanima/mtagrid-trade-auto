"""Provider selection.

When cTrader is requested but the Spotware application has not been approved
(or credentials are missing), the platform falls back to a clearly labelled
simulated adapter instead of failing silently or pretending to be connected.
"""

from __future__ import annotations

from app.config import Settings, settings
from app.market_data.base import MarketDataProvider
from app.market_data.providers import SyntheticProvider


def build_provider(config: Settings | None = None) -> MarketDataProvider:
    cfg = config or settings
    if cfg.market_data_provider == "ctrader":
        # Imported lazily: the broker package imports market-data helpers, so a
        # module-level import here would create a cycle through app.market_data.
        from app.broker.ctrader import CTraderMockProvider, CTraderReadOnlyProvider

        if not cfg.ctrader_api_approved or not cfg.ctrader_credentials_present:
            return CTraderMockProvider(cfg)
        return CTraderReadOnlyProvider(cfg)
    return SyntheticProvider()
