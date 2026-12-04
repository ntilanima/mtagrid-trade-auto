"""Ledger analytics: realised performance, with unknowns kept unknown."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.analytics.ledger import performance
from app.db.models import ExecutionRecord

ACCOUNT = "11111111-2222-3333-4444-555555555555"


def _row(
    session,
    *,
    profit: float | None,
    account_id: str | None = ACCOUNT,
    status: str = "closed",
    age_days: int = 0,
    client_order_id: str | None = None,
) -> ExecutionRecord:
    moment = datetime.now(timezone.utc) - timedelta(days=age_days)
    row = ExecutionRecord(
        account_id=account_id,
        client_order_id=client_order_id or f"perf-{moment.timestamp()}-{profit}",
        broker="ctrader",
        symbol="EURUSD",
        side="buy",
        order_type="market",
        volume=0.1,
        stop_price=1.095,
        status=status,
        profit=profit,
        mode="demo",
        created_at=moment,
        updated_at=moment,
    )
    session.add(row)
    session.commit()
    return row


def test_an_empty_ledger_reports_no_ratios(clean_db):
    report = performance(days=30)

    assert report["trades"] == 0
    assert report["win_rate"] is None
    assert report["profit_factor"] is None
    assert report["expectancy"] is None
    assert report["series"] == []


def test_wins_losses_and_ratios(clean_db, session):
    _row(session, profit=100.0, client_order_id="a")
    _row(session, profit=50.0, client_order_id="b")
    _row(session, profit=-30.0, client_order_id="c")

    report = performance(days=30)

    assert report["trades"] == 3
    assert report["wins"] == 2
    assert report["losses"] == 1
    assert report["net"] == pytest.approx(120.0)
    assert report["gross_profit"] == pytest.approx(150.0)
    assert report["gross_loss"] == pytest.approx(30.0)
    assert report["win_rate"] == pytest.approx(66.67)
    assert report["profit_factor"] == pytest.approx(5.0)
    assert report["average_win"] == pytest.approx(75.0)
    assert report["average_loss"] == pytest.approx(30.0)
    assert report["expectancy"] == pytest.approx(40.0)
    assert report["largest_win"] == pytest.approx(100.0)
    assert report["largest_loss"] == pytest.approx(-30.0)


def test_unknown_profit_is_incomplete_not_zero(clean_db, session):
    _row(session, profit=None, client_order_id="unknown")
    _row(session, profit=10.0, client_order_id="known")

    report = performance(days=30)

    assert report["trades"] == 1
    assert report["incomplete"] == 1
    assert report["net"] == pytest.approx(10.0)
    assert "incomplete" in report["note"]


def test_the_worst_loss_streak_is_measured(clean_db, session):
    for index, profit in enumerate([-10.0, -20.0, 5.0, -30.0, -40.0, -50.0]):
        _row(session, profit=profit, client_order_id=f"streak-{index}")

    report = performance(days=30)

    assert report["max_consecutive_losses"] == 3


def test_breakeven_trades_break_a_streak_without_counting_as_wins(clean_db, session):
    _row(session, profit=-10.0, client_order_id="l1")
    _row(session, profit=0.0, client_order_id="flat")
    _row(session, profit=-10.0, client_order_id="l2")

    report = performance(days=30)

    assert report["breakeven"] == 1
    assert report["wins"] == 0
    assert report["losses"] == 2
    assert report["max_consecutive_losses"] == 1
    assert report["win_rate"] == pytest.approx(0.0)


def test_the_series_groups_by_day(clean_db, session):
    _row(session, profit=10.0, client_order_id="today-1")
    _row(session, profit=5.0, client_order_id="today-2")
    _row(session, profit=-4.0, account_id=ACCOUNT, age_days=2, client_order_id="older")

    report = performance(days=30)

    assert len(report["series"]) == 2
    assert report["series"][-1]["net"] == pytest.approx(15.0)
    assert report["series"][-1]["trades"] == 2
    for point in report["series"]:
        assert set(point) == {"day", "net", "trades"}


def test_the_account_filter_is_exact(clean_db, session):
    _row(session, profit=100.0, account_id=ACCOUNT, client_order_id="mine")
    _row(session, profit=999.0, account_id="other-account", client_order_id="theirs")
    _row(session, profit=777.0, account_id=None, client_order_id="unassigned")

    mine = performance(account_id=ACCOUNT, days=30)
    theirs = performance(account_id="other-account", days=30)
    everything = performance(days=30)

    assert mine["trades"] == 1 and mine["net"] == pytest.approx(100.0)
    assert theirs["trades"] == 1 and theirs["net"] == pytest.approx(999.0)
    assert everything["trades"] == 3


def test_the_window_excludes_older_rows(clean_db, session):
    _row(session, profit=10.0, age_days=40, client_order_id="old")
    _row(session, profit=20.0, age_days=1, client_order_id="recent")

    report = performance(days=7)

    assert report["trades"] == 1
    assert report["net"] == pytest.approx(20.0)
