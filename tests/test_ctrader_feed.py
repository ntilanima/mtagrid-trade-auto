"""Genuine cTrader feed verification and the synthetic-to-real guard.

The transport is scripted, so no network is touched.  The tests assert that
health follows a real response (never configuration), that a stale feed is not
healthy, and that a real provider can never be presented with synthetic
candles — the series is replaced explicitly or the request fails.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.broker.ctrader import CTraderReadOnlyProvider
from app.broker.ctrader_protocol import CTraderError
from app.config import Settings
from app.market_data.base import ProviderHealth
from app.market_data.service import MarketDataError, MarketDataService
from app.market_data.storage import load_candles, upsert_candles
from app.market_data.synthetic import generate_synthetic_candles


def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_client_id="client-id",
        ctrader_client_secret="secret",
        ctrader_access_token="token",
        ctrader_account_id="1234567",
        ctrader_transport_enabled=True,
        ctrader_transport_kind="websocket",
        ctrader_symbol_ids="EURUSD=1",
        ctrader_max_retries=0,
        ctrader_timeout_seconds=2,
    )
    values.update(overrides)
    return Settings(**values)


def trendbar(when: pd.Timestamp) -> dict:
    return {
        "low": 108_500,
        "deltaOpen": 10,
        "deltaHigh": 40,
        "deltaClose": 20,
        "volume": 250,
        "utcTimestampInMinutes": int(when.timestamp() // 60),
    }


class FakeTrendbarTransport:
    def __init__(self, bars: list[dict] | None = None, error: Exception | None = None) -> None:
        self.bars = list(bars or [])
        self.error = error
        self.calls = 0
        self.closed = False

    def get_trendbars(self, symbol_id: int, timeframe: str, limit: int = 300, end=None):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.bars)

    def close(self) -> None:
        self.closed = True


def closed_bar_time() -> pd.Timestamp:
    """Start of the most recently closed H1 candle."""

    now = pd.Timestamp.now(tz="UTC")
    return (now - pd.Timedelta(hours=1)).floor("h")


def test_configured_but_unverified_is_not_healthy():
    provider = CTraderReadOnlyProvider(
        config(), transport=FakeTrendbarTransport([trendbar(closed_bar_time())])
    )
    health = provider.health()

    assert health.verified is False
    assert health.healthy is False
    assert "NOT verified" in health.detail


def test_a_real_trendbar_read_marks_the_feed_verified():
    when = closed_bar_time()
    provider = CTraderReadOnlyProvider(
        config(), transport=FakeTrendbarTransport([trendbar(when)])
    )
    frame = provider.fetch_candles("EURUSD", "H1", limit=1)

    assert frame["source"].unique().tolist() == ["ctrader"]
    assert frame["timestamp"].iloc[-1] == when

    health = provider.health()
    assert health.verified is True
    assert health.healthy is True
    assert health.fresh is True
    assert health.last_symbol == "EURUSD"
    assert health.last_timeframe == "H1"
    assert health.last_bar_at is not None
    assert health.rows == 1
    assert health.transport == "websocket"


def test_a_stale_feed_is_verified_but_not_healthy():
    when = pd.Timestamp(datetime.now(timezone.utc) - timedelta(days=3)).floor("h")
    provider = CTraderReadOnlyProvider(
        config(), transport=FakeTrendbarTransport([trendbar(when)])
    )
    provider.fetch_candles("EURUSD", "H1", limit=1)

    health = provider.health()
    assert health.verified is True
    assert health.healthy is False
    assert health.fresh is False
    assert "stale" in health.detail


def test_a_failed_read_reports_the_failure_and_fabricates_nothing():
    provider = CTraderReadOnlyProvider(
        config(), transport=FakeTrendbarTransport(error=CTraderError("no data"))
    )
    with pytest.raises(CTraderError):
        provider.fetch_candles("EURUSD", "H1", limit=1)

    health = provider.health()
    assert health.verified is False
    assert health.healthy is False
    assert health.last_error is not None
    assert "CTraderError" in health.last_error
class StubRealProvider:
    name = "ctrader"
    is_synthetic = False

    def __init__(self, frame: pd.DataFrame | None = None, error: Exception | None = None):
        self.frame = frame
        self.error = error

    def fetch_candles(self, symbol: str, timeframe: str, limit: int = 300, end=None):
        if self.error is not None:
            raise self.error
        return self.frame.copy()

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            name=self.name,
            healthy=self.error is None,
            simulated=False,
            verified=self.error is None,
            detail="stub",
        )


def real_frame(rows: int = 20) -> pd.DataFrame:
    frame = generate_synthetic_candles("EURUSD", "H1", rows)
    # Only the source label is changed: this is a transport stub, not a price
    # generator.  The storage/API path being tested is the source decision.
    frame["source"] = "ctrader"
    return frame


def test_a_real_provider_replaces_a_stored_synthetic_series(session, clean_db):
    synthetic = generate_synthetic_candles("EURUSD", "H1", 30)
    upsert_candles(session, synthetic, "EURUSD", "H1", "synthetic")
    session.commit()

    provider = StubRealProvider(frame=real_frame(20))
    service = MarketDataService(session, config(), provider=provider)
    bundle = service.get_candles("EURUSD", "H1", limit=20)

    assert bundle.source == "ctrader"
    assert bundle.is_synthetic is False
    assert bundle.provider_verified is True
    assert service.last_sync_info["replaced_synthetic"] is True

    stored = load_candles(session, "EURUSD", "H1", limit=100)
    assert stored["source"].unique().tolist() == ["ctrader"]


def test_synthetic_candles_are_never_served_under_a_real_provider(session, clean_db):
    synthetic = generate_synthetic_candles("EURUSD", "H1", 30)
    upsert_candles(session, synthetic, "EURUSD", "H1", "synthetic")
    session.commit()

    provider = StubRealProvider(error=CTraderError("broker unreachable"))
    service = MarketDataService(session, config(), provider=provider)

    with pytest.raises(MarketDataError) as error:
        service.get_candles("EURUSD", "H1", limit=20)
    assert "synthetic" in str(error.value).lower()

    stored = load_candles(session, "EURUSD", "H1", limit=100)
    assert stored["source"].unique().tolist() == ["synthetic"]
