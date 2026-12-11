"""Provider selection.

A deployment configured for cTrader reads the **real** read-only feed or fails
loudly.  There is no synthetic fallback: serving simulated candles under a
"ctrader" label is exactly the silent substitution the platform forbids
(CONSTITUTION: synthetic data must never be presented as broker data).  The
``CTraderMockProvider`` class still exists as an explicit test double, but no
production code path selects it.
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
        from app.broker.ctrader import CTraderReadOnlyProvider

        #: Real feed only.  ``CTraderReadOnlyProvider`` refuses (with a clear
        #: code) when approval, credentials, the transport opt-in or a symbol id
        #: is missing.  A refusal is an answer; a synthetic candle labelled
        #: "ctrader" is a lie.
        return CTraderReadOnlyProvider(cfg)
    return SyntheticProvider()

