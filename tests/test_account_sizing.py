"""Broker-fact sizing: the account's volume grid, not the research default."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.broker.models import InstrumentSpec
from app.config import Settings
from app.risk.account_sizing import (
    ABOVE_BROKER_MAXIMUM,
    BELOW_BROKER_MINIMUM,
    UNSUPPORTED_CURRENCY,
    broker_pip_value,
    conversion_rate,
    size_for_instrument,
    volume_for_step,
)
from app.strategies.base import TradeSignal


def settings(**overrides) -> Settings:
    values = dict(_env_file=None, risk_per_trade_pct=0.25, account_currency="USD")
    values.update(overrides)
    return Settings(**values)


def signal(symbol="EURUSD", entry=1.1000, stop=1.0950) -> TradeSignal:
    return TradeSignal(
        strategy="fake",
        symbol=symbol,
        timeframe="H1",
        direction="BUY",
        bar_time=datetime(2026, 1, 5, 10, tzinfo=timezone.utc),
        entry_price=entry,
        stop_price=stop,
        target_price=entry + (entry - stop) * 2,
        atr=0.0012,
        rsi=57.0,
        adx=28.0,
    )


def spec(
    *, symbol="EURUSD", pip=0.0001, contract=100_000.0, minimum=0.01, maximum=5.0, step=0.01
) -> InstrumentSpec:
    return InstrumentSpec(
        broker="mt5",
        symbol=symbol,
        broker_symbol=symbol,
        digits=5,
        pip_size=pip,
        contract_size=contract,
        volume_min=minimum,
        volume_max=maximum,
        volume_step=step,
    )


def test_lots_are_floored_to_the_broker_step():
    # 25 USD budget / 500 USD per lot = 0.05 lots; a 0.1 step can only offer 0.0.
    out = size_for_instrument(
        signal(), 10_000, instrument=spec(step=0.01), account_currency="USD", config=settings()
    )
    assert out.lots == pytest.approx(0.05)
    assert out.valid

    coarse = size_for_instrument(
        signal(),
        100_000,
        instrument=spec(step=0.1),
        account_currency="USD",
        config=settings(),
    )
    # 0.5 lots of budget on a 0.1 grid stays 0.5 (a coarse step does not inflate).
    assert coarse.lots == pytest.approx(0.5)


def test_a_broker_minimum_above_the_budget_is_refused():
    out = size_for_instrument(
        signal(),
        10_000,
        instrument=spec(minimum=0.10, step=0.10),
        account_currency="USD",
        config=settings(),
    )
    assert out.lots == 0.0
    assert out.rejected_reason is not None
    assert out.rejected_reason.startswith(BELOW_BROKER_MINIMUM)
    assert "0.1" in out.rejected_reason


def test_a_size_above_the_broker_maximum_is_capped_not_rejected():
    out = size_for_instrument(
        signal(),
        10_000_000,
        instrument=spec(maximum=2.0),
        account_currency="USD",
        config=settings(),
    )
    assert out.lots == pytest.approx(2.0)
    assert out.rejected_reason is not None
    assert out.rejected_reason.startswith(ABOVE_BROKER_MAXIMUM)
    # Less risk than the budget, never more.
    assert out.planned_loss <= out.risk_amount + 1e-9


def test_costs_are_inside_the_budget():
    out = size_for_instrument(
        signal(),
        10_000,
        costs_per_lot=80.0,
        instrument=spec(),
        account_currency="USD",
        config=settings(),
    )
    assert out.valid
    assert out.planned_loss <= out.risk_amount + 1e-9
    assert out.cost_amount > 0


def test_a_non_usd_account_converts_the_pip_value():
    out = size_for_instrument(
        signal(),
        1_290_000,
        instrument=spec(),
        account_currency="KES",
        config=settings(account_currency="KES"),
    )
    # One pip of one lot is 10 USD = 1,290 KES; the budget is 3,225 KES.
    assert out.pip_value_per_lot == pytest.approx(1290.0)
    assert out.lots == pytest.approx(0.05)


def test_a_symbol_without_a_known_quote_currency_is_refused():
    # EURTRY is not in the application instrument table, so the quote leg (and
    # therefore every conversion) is unknown.  Guessing 1.0 here would size a
    # Turkish-lira risk as if it were dollars.
    out = size_for_instrument(
        signal("EURTRY", 35.0, 34.5),
        10_000,
        instrument=spec(symbol="EURTRY", pip=0.01),
        account_currency="USD",
        config=settings(),
    )
    assert out.valid is False
    assert out.rejected_reason is not None
    assert out.rejected_reason.startswith(UNSUPPORTED_CURRENCY)


def test_pip_value_uses_the_broker_contract_size():
    large = broker_pip_value(
        "EURUSD", spec(contract=100_000.0), account_currency="USD", config=settings()
    )
    mini = broker_pip_value(
        "EURUSD", spec(contract=10_000.0), account_currency="USD", config=settings()
    )
    assert large == pytest.approx(10.0)
    assert mini == pytest.approx(1.0)


def test_volume_stepping_never_rounds_up():
    assert volume_for_step(0.019, 0.01) == pytest.approx(0.01)
    assert volume_for_step(0.0199, 0.01) == pytest.approx(0.01)
    assert volume_for_step(0.20, 0.1) == pytest.approx(0.2)


def test_conversion_refuses_an_unknown_pair():
    assert conversion_rate("USD", "USD") == 1.0
    assert conversion_rate("USD", "KES") == pytest.approx(settings().usd_kes)
    with pytest.raises(ValueError):
        conversion_rate("AUD", "USD")
