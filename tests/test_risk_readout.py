"""The panel's daily loss and drawdown readout.

Display only: the gate still decides whether an order may be sent. These tests
pin the arithmetic and, just as importantly, that an unknown baseline is
reported as unknown rather than as a comfortable zero.
"""

from __future__ import annotations

import pytest

from app.risk.readout import broker_risk, panel_risk


def daily(
    opening: float = 10_000.0,
    realised: float = 0.0,
    peak: float = 10_000.0,
    trades: int = 0,
) -> dict:
    return {
        "opening_balance": opening,
        "realised_pnl": realised,
        "peak_equity": peak,
        "trades_today": trades,
    }


def account(equity: float = 10_000.0) -> dict:
    return {"equity": equity}


def test_daily_loss_is_measured_against_the_opening_balance():
    entry = broker_risk("mt5", account=account(), daily=daily(realised=-50))

    assert entry["daily"]["known"] is True
    assert entry["daily"]["limit"] == pytest.approx(100.0)
    assert entry["daily"]["used"] == pytest.approx(50.0)
    assert entry["daily"]["remaining"] == pytest.approx(50.0)
    assert entry["daily"]["used_pct"] == pytest.approx(50.0)
    assert entry["daily"]["status"] == "ok"
    assert entry["limit_pct"] == pytest.approx(1.0)


def test_reaching_the_limit_is_breached():
    at_limit = broker_risk("mt5", account=account(), daily=daily(realised=-100))
    assert at_limit["daily"]["status"] == "breached"
    assert at_limit["daily"]["used_pct"] == pytest.approx(100.0)

    beyond = broker_risk("mt5", account=account(), daily=daily(realised=-150))
    assert beyond["daily"]["used"] == pytest.approx(150.0)
    assert beyond["daily"]["remaining"] == pytest.approx(-50.0)
    assert beyond["daily"]["used_pct"] == pytest.approx(150.0)
    assert beyond["daily"]["status"] == "breached"


def test_profit_does_not_build_a_buffer():
    entry = broker_risk("mt5", account=account(), daily=daily(realised=250))

    assert entry["daily"]["used"] == pytest.approx(0.0)
    assert entry["daily"]["remaining"] == pytest.approx(100.0)
    assert entry["daily"]["used_pct"] == pytest.approx(0.0)
    assert entry["daily"]["status"] == "ok"


def test_a_custom_limit_percentage_is_honoured():
    entry = broker_risk(
        "mt5", account=account(), daily=daily(realised=-50), limit_pct=0.25
    )

    assert entry["daily"]["limit"] == pytest.approx(25.0)
    assert entry["daily"]["status"] == "breached"


def test_drawdown_is_equity_below_the_high_water_mark():
    entry = broker_risk(
        "mt5",
        account=account(equity=9_880),
        daily=daily(peak=10_400),
    )

    assert entry["drawdown"]["known"] is True
    assert entry["drawdown"]["amount"] == pytest.approx(520.0)
    assert entry["drawdown"]["pct"] == pytest.approx(5.0)
    assert entry["drawdown"]["peak_equity"] == pytest.approx(10_400)
    assert entry["drawdown"]["equity"] == pytest.approx(9_880)


def test_equity_above_the_peak_is_not_a_negative_drawdown():
    entry = broker_risk(
        "mt5", account=account(equity=10_600), daily=daily(peak=10_500)
    )
    assert entry["drawdown"]["amount"] == pytest.approx(0.0)
    assert entry["drawdown"]["pct"] == pytest.approx(0.0)


def test_without_a_baseline_everything_is_unknown():
    entry = broker_risk("mt5", account=account(), daily=None)

    assert entry["daily"]["known"] is False
    assert entry["daily"]["limit"] is None
    assert entry["daily"]["used"] is None
    assert entry["daily"]["status"] == "unknown"
    assert entry["drawdown"]["known"] is False
    assert entry["drawdown"]["pct"] is None


def test_a_zero_opening_balance_cannot_be_turned_into_a_limit():
    entry = broker_risk("mt5", account=account(), daily=daily(opening=0.0))
    assert entry["daily"]["known"] is False
    assert entry["daily"]["status"] == "unknown"


def test_the_panel_sums_the_limits_and_keeps_the_worst_status():
    entries = [
        broker_risk(
            "mt5",
            account=account(equity=9_950),
            daily=daily(opening=10_000, realised=-50, peak=10_000),
        ),
        broker_risk(
            "ctrader",
            # 250 used against a 200 limit: this broker is over its limit.
            account=account(equity=19_700),
            daily=daily(opening=20_000, realised=-250, peak=19_800),
        ),
    ]

    risk = panel_risk(entries)

    assert risk["daily"]["known"] is True
    assert risk["daily"]["limit"] == pytest.approx(300.0)
    assert risk["daily"]["used"] == pytest.approx(300.0)
    assert risk["daily"]["used_pct"] == pytest.approx(100.0)
    assert risk["daily"]["status"] == "breached"
    assert risk["daily"]["brokers_measured"] == 2


def test_an_unknown_broker_does_not_dilute_the_total():
    entries = [
        broker_risk("mt5", account=account(), daily=daily(realised=-50)),
        broker_risk("ctrader", account=account(), daily=None),
    ]

    risk = panel_risk(entries)

    assert risk["daily"]["limit"] == pytest.approx(100.0)
    assert risk["daily"]["used"] == pytest.approx(50.0)
    assert risk["daily"]["used_pct"] == pytest.approx(50.0)
    assert risk["daily"]["brokers_measured"] == 1


def test_the_worst_drawdown_is_reported():
    entries = [
        broker_risk(
            "mt5", account=account(equity=9_900), daily=daily(peak=10_000)
        ),
        broker_risk(
            "ctrader",
            account=account(equity=9_600),
            daily=daily(opening=10_000, peak=10_000),
        ),
    ]

    risk = panel_risk(entries)

    assert risk["drawdown"]["known"] is True
    assert risk["drawdown"]["pct"] == pytest.approx(4.0)
    assert risk["drawdown"]["broker"] == "ctrader"
    assert risk["drawdown"]["amount"] == pytest.approx(400.0)


def test_no_brokers_means_no_readout():
    risk = panel_risk([])

    assert risk["daily"]["known"] is False
    assert risk["daily"]["status"] == "unknown"
    assert risk["drawdown"]["known"] is False
