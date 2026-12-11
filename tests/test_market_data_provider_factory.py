"""The market-data factory never falls back to a mock for cTrader.

Removing the ``CTraderMockProvider`` fallback means ``MARKET_DATA_PROVIDER=ctrader``
either yields the real read-only provider or raises — a refusal, never a
synthetic candle wearing a cTrader label.
"""

from __future__ import annotations

import pytest

from app.broker.ctrader import CTraderNotAuthorised, CTraderReadOnlyProvider
from app.config import Settings
from app.market_data.factory import build_provider
from app.market_data.providers import SyntheticProvider


def _settings(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        market_data_provider="ctrader",
        ctrader_api_approved=True,
        ctrader_client_id="client-id",
        ctrader_client_secret="client-secret",
        ctrader_access_token="access-token",
        ctrader_is_demo=True,
        ctrader_host="demo.ctraderapi.com",
        ctrader_transport_enabled=True,
        ctrader_symbol_ids="EURUSD=1",
    )
    values.update(overrides)
    return Settings(**values)


def test_synthetic_provider_is_only_used_when_configured():
    provider = build_provider(_settings(market_data_provider="synthetic"))
    assert isinstance(provider, SyntheticProvider)
    assert provider.is_synthetic is True


def test_ctrader_returns_the_real_read_only_provider():
    provider = build_provider(_settings())
    assert isinstance(provider, CTraderReadOnlyProvider)
    # Not the mock: the real provider is a live, non-synthetic feed.
    assert provider.name == "ctrader"
    assert provider.is_synthetic is False


def test_ctrader_without_approval_refuses_instead_of_mocking():
    # No approval recorded -> the real provider refuses. There is no mock fallback,
    # so the answer is a clear error rather than simulated candles.
    with pytest.raises(CTraderNotAuthorised):
        build_provider(_settings(ctrader_api_approved=False))


def test_ctrader_without_credentials_refuses():
    with pytest.raises(CTraderNotAuthorised):
        build_provider(_settings(ctrader_access_token=""))


def test_ctrader_host_and_declaration_must_agree():
    # A demo declaration with a live host is refused at configuration load, before
    # a provider is even built. Either way it never silently becomes a mock feed.
    with pytest.raises(ValueError):
        build_provider(_settings(ctrader_host="live.ctraderapi.com"))
