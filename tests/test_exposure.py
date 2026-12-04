"""Exposure in money: gross, per symbol, per currency leg, and projections."""

from __future__ import annotations

import pytest

from app.broker.models import InstrumentSpec, OrderSide, Position
from app.config import Settings
from app.risk.exposure import EXPOSURE_UNKNOWN, compute_exposure, project_order


def settings(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        max_gross_exposure_pct=500.0,
        max_symbol_exposure_pct=200.0,
        max_currency_exposure_pct=300.0,
    )
    values.update(overrides)
    return Settings(**values)


SPECS = {
    "EURUSD": InstrumentSpec(
        broker="mt5", symbol="EURUSD", broker_symbol="EURUSD", digits=5, pip_size=0.0001,
        contract_size=100_000.0, volume_min=0.01, volume_max=50.0, volume_step=0.01,
    ),
    "GBPUSD": InstrumentSpec(
        broker="mt5", symbol="GBPUSD", broker_symbol="GBPUSD", digits=5, pip_size=0.0001,
        contract_size=100_000.0, volume_min=0.01, volume_max=50.0, volume_step=0.01,
    ),
}


def resolver(symbol: str):
    return SPECS.get(symbol)


def position(symbol: str, volume: float, price: float, side=OrderSide.BUY) -> Position:
    return Position(
        broker="mt5", position_id=f"{symbol}-{volume}-{price}", symbol=symbol,
        side=side, volume=volume, entry_price=price,
    )


def test_one_long_position_is_measured_in_both_currency_legs():
    report = compute_exposure(
        [position("EURUSD", 1.0, 1.10)],
        resolver=resolver,
        equity=10_000.0,
        currency="USD",
        config=settings(),
    )

    # 1 lot of EURUSD at 1.10 is 110,000 USD of notional.
    assert report.gross_notional == pytest.approx(110_000.0)
    assert report.net_notional == pytest.approx(110_000.0)
    assert report.by_symbol["EURUSD"] == pytest.approx(110_000.0)
    assert report.by_currency["EUR"] == pytest.approx(110_000.0)
    assert report.by_currency["USD"] == pytest.approx(110_000.0)


def test_gross_adds_magnitudes_and_net_cancels_them():
    report = compute_exposure(
        [
            position("EURUSD", 1.0, 1.10, OrderSide.BUY),
            position("EURUSD", 1.0, 1.10, OrderSide.SELL),
        ],
        resolver=resolver,
        equity=10_000.0,
        currency="USD",
        config=settings(),
    )

    assert report.gross_notional == pytest.approx(220_000.0)
    assert report.net_notional == pytest.approx(0.0, abs=1e-6)


def test_an_unpriceable_position_is_reported_as_unmeasured():
    report = compute_exposure(
        [position("EURTRY", 1.0, 35.0)],
        resolver=resolver,
        equity=10_000.0,
        currency="USD",
        config=settings(),
    )

    assert report.gross_notional == 0.0
    assert report.unknown == ["EURTRY"]


def test_limits_report_headroom_against_equity():
    report = compute_exposure(
        [position("EURUSD", 0.2, 1.10)],
        resolver=resolver,
        equity=10_000.0,
        currency="USD",
        config=settings(max_gross_exposure_pct=100.0),
    )
    limits = report.limits(settings(max_gross_exposure_pct=100.0))

    assert limits["gross"]["used"] == pytest.approx(22_000.0)
    assert limits["gross"]["limit"] == pytest.approx(10_000.0)
    assert limits["gross"]["ok"] is False
    assert limits["by_symbol"]["EURUSD"]["used"] == pytest.approx(22_000.0)


def test_a_projected_order_inside_every_cap_is_allowed():
    report = compute_exposure([], resolver=resolver, equity=10_000.0, currency="USD", config=settings())
    projection = project_order(
        report, symbol="EURUSD", volume=0.1, price=1.10, spec=SPECS["EURUSD"], config=settings()
    )

    assert projection["ok"] is True
    assert projection["notional"] == pytest.approx(11_000.0)
    assert set(projection["checks"]) == {
        "GROSS_EXPOSURE",
        "SYMBOL_EXPOSURE",
        "CURRENCY_EXPOSURE_EUR",
        "CURRENCY_EXPOSURE_USD",
    }


def test_a_projected_order_that_breaches_the_gross_cap_is_refused():
    report = compute_exposure(
        [position("EURUSD", 0.45, 1.10)], resolver=resolver, equity=10_000.0, currency="USD",
        config=settings(max_gross_exposure_pct=500.0),
    )
    projection = project_order(
        report, symbol="GBPUSD", volume=0.1, price=1.25,
        spec=SPECS["GBPUSD"], config=settings(max_gross_exposure_pct=500.0),
    )

    assert projection["ok"] is False
    assert projection["code"] == "EXPOSURE_LIMIT"
    assert "gross exposure" in projection["message"]
    assert projection["checks"]["GROSS_EXPOSURE"]["ok"] is False


def test_a_projected_order_that_breaches_the_currency_cap_is_refused():
    report = compute_exposure(
        [position("EURUSD", 0.25, 1.10)], resolver=resolver, equity=10_000.0, currency="USD",
        config=settings(max_currency_exposure_pct=300.0),
    )
    projection = project_order(
        report, symbol="EURUSD", volume=0.1, price=1.10, spec=SPECS["EURUSD"],
        config=settings(max_currency_exposure_pct=300.0),
    )

    assert projection["ok"] is False
    assert "EUR exposure" in projection["message"] or "USD exposure" in projection["message"]


def test_an_unmeasurable_projection_is_refused_not_ignored():
    report = compute_exposure([], resolver=resolver, equity=10_000.0, currency="USD", config=settings())
    projection = project_order(
        report, symbol="EURTRY", volume=0.1, price=35.0, spec=None, config=settings()
    )

    assert projection["ok"] is False
    assert projection["code"] == EXPOSURE_UNKNOWN
    assert "cannot be priced" in projection["message"]
