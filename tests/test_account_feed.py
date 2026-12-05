"""Bars read per account must be as honest as the shared series.

The console has five account scopes and, as the whitepaper has it, each engine owns
its own market-data subscription — so an account can legitimately see different
prices from the shared stored series. ``/api/analysis`` could only ever analyse the
shared series, and the source dialog therefore said "one feed serves every account
scope". That is now a choice: pass ``account_id`` and the same pipeline runs on bars
read through that account's own session.

What these tests hold to account:

* the bundle names the account it came from, so no consumer can present one account's
  prices as a deployment-wide truth;
* the indicator maths is not re-implemented — quality and freshness come from the
  same helpers as the shared series;
* an account with no session is a stated reason, not an empty chart.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.accounts.session_service import SessionUnavailable
from app.config import Settings
from app.market_data.account_feed import account_bundle
from app.market_data.service import MarketDataError


def _candles(count: int = 300) -> list[dict]:
    start = datetime(2025, 6, 2, tzinfo=timezone.utc)
    rows = []
    price = 1.08
    for index in range(count):
        stamp = start + timedelta(hours=index)
        close = price + (index % 5) * 0.0001
        rows.append(
            {
                "timestamp": stamp.isoformat(),
                "open": round(close - 0.0002, 6),
                "high": round(close + 0.0003, 6),
                "low": round(close - 0.0004, 6),
                "close": round(close, 6),
                "volume": 100 + index,
            }
        )
    return rows


class _FakeSessionService:
    def __init__(self, payload: dict | None = None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls: list[tuple] = []

    def candles(self, account_id, symbol, timeframe, count=300, **kwargs):
        self.calls.append((account_id, symbol, timeframe, count))
        if self.error:
            raise self.error
        return self.payload


@pytest.fixture()
def config() -> Settings:
    return Settings(_env_file=None)


def _patch(monkeypatch, service) -> None:
    monkeypatch.setattr(
        "app.market_data.account_feed.AccountSessionService",
        lambda *_args, **_kwargs: service,
    )


def test_the_bundle_names_the_account_it_read_from(monkeypatch, config):
    _patch(
        monkeypatch,
        _FakeSessionService(
            {
                "account_id": "acc-1",
                "symbol": "EURUSD",
                "timeframe": "H1",
                "source": "ctrader",
                "is_synthetic": False,
                "candles": _candles(),
            }
        ),
    )

    bundle = account_bundle(None, config, "acc-1", "EURUSD", "H1", limit=300)
    meta = bundle.meta()

    assert meta["account_id"] == "acc-1"
    assert meta["source"] == "ctrader"
    assert meta["rows"] == 300
    # Fetched now, so it is not a "synced"/stored read.
    assert meta["synced"] is False
    # A session answering is not the deployment provider being verified.
    assert meta["provider_verified"] is None


def test_quality_comes_from_the_same_helper_as_the_shared_series(monkeypatch, config):
    _patch(
        monkeypatch,
        _FakeSessionService(
            {"source": "mt5", "is_synthetic": True, "candles": _candles(120)}
        ),
    )

    bundle = account_bundle(None, config, "acc-2", "EURUSD", "H1", limit=120)

    assert bundle.quality["rows"] == 120
    assert "coverage_pct" in bundle.quality
    assert bundle.quality["timeframe"] == "H1"
    assert bundle.is_synthetic is True


def test_an_account_without_a_session_says_so(monkeypatch, config):
    """A closed session is the real reason there are no bars — not an empty chart."""

    _patch(monkeypatch, _FakeSessionService(error=SessionUnavailable("OAuth token expired")))

    with pytest.raises(MarketDataError) as excinfo:
        account_bundle(None, config, "acc-3", "EURUSD", "H1")

    assert "no open session" in str(excinfo.value)
    assert "OAuth token expired" in str(excinfo.value)


def test_an_account_that_returns_nothing_is_an_error_not_an_empty_frame(monkeypatch, config):
    _patch(monkeypatch, _FakeSessionService({"source": "ctrader", "candles": []}))

    with pytest.raises(MarketDataError):
        account_bundle(None, config, "acc-4", "EURUSD", "H1")


def test_unusable_candles_are_reported_against_the_account(monkeypatch, config):
    _patch(
        monkeypatch,
        _FakeSessionService({"source": "ctrader", "candles": [{"timestamp": "not-a-date"}]}),
    )

    with pytest.raises(MarketDataError) as excinfo:
        account_bundle(None, config, "acc-5", "EURUSD", "H1")

    assert "acc-5" in str(excinfo.value)


def test_the_frame_is_normalised_like_any_other(monkeypatch, config):
    """Same columns, same dtypes, same ordering — the pipeline must not care."""

    rows = _candles(80)
    rows.append(rows[-1])  # a duplicate the broker should not have sent
    _patch(monkeypatch, _FakeSessionService({"source": "ctrader", "candles": rows}))

    bundle = account_bundle(None, config, "acc-6", "EURUSD", "H1", limit=80)

    assert isinstance(bundle.frame, pd.DataFrame)
    assert list(bundle.frame["timestamp"]) == sorted(bundle.frame["timestamp"])
    assert bundle.frame["timestamp"].duplicated().sum() == 0
    assert bundle.frame["symbol"].iloc[0] == "EURUSD"
    assert bundle.frame["source"].iloc[0] == "ctrader"
