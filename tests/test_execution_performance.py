"""Realised performance from the execution ledger.

The rule under test throughout: a number the broker did not report is ``None``,
never ``0.0``, and a ratio over an empty sample is ``None`` too. The console
relies on that distinction to decide between ``—`` and a real zero.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.execution.performance import REALISED_NOTE, summarise_realised
from app.execution.state import (
    DatabaseExecutionStore,
    InMemoryExecutionStore,
    LedgerEntry,
)

BASE = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)


def entry(
    *,
    broker: str = "mt5",
    client_order_id: str = "sg-1",
    status: str = "closed",
    profit: float | None = 10.0,
    commission: float | None = -1.0,
    swap: float | None = 0.0,
    minutes: int = 0,
) -> LedgerEntry:
    return LedgerEntry(
        client_order_id=client_order_id,
        broker=broker,
        symbol="EURUSD",
        status=status,
        side="BUY",
        volume=0.1,
        profit=profit,
        commission=commission,
        swap=swap,
        created_at=BASE + timedelta(minutes=minutes),
        updated_at=BASE + timedelta(minutes=minutes),
    )


# --- the summary ----------------------------------------------------------


def test_an_empty_ledger_measures_nothing_rather_than_zero():
    summary = summarise_realised([], currency="USD")

    assert summary["closed_positions"] == 0
    assert summary["reported_positions"] == 0
    # Every money and ratio field is None: nothing was measured.
    for key in (
        "net_realised",
        "gross_profit",
        "gross_loss",
        "profit_factor",
        "win_rate_pct",
        "average_win",
        "average_loss",
        "best",
        "worst",
        "max_drawdown",
        "max_drawdown_pct",
    ):
        assert summary[key] is None, key
    assert summary["curve"] == []
    assert summary["daily"] == []
    assert summary["note"] == REALISED_NOTE
    assert summary["currency"] == "USD"


def test_money_is_profit_plus_commission_plus_swap():
    summary = summarise_realised(
        [entry(profit=10.0, commission=-1.5, swap=-0.5)], currency="USD"
    )

    assert summary["net_realised"] == 8.0
    assert summary["reported_positions"] == 1
    assert summary["costs_incomplete"] == 0
    assert summary["win_rate_pct"] == 100.0


def test_an_unreported_profit_is_not_a_loss_and_not_a_zero():
    summary = summarise_realised(
        [
            entry(client_order_id="sg-1", profit=None),
            entry(client_order_id="sg-2", profit=5.0),
        ]
    )

    assert summary["closed_positions"] == 2
    assert summary["reported_positions"] == 1
    assert summary["unreported_positions"] == 1
    # The unknown row contributes nothing to the total, and does not drag it to 0.
    assert summary["net_realised"] == 4.0
    assert summary["win_rate_pct"] == 100.0


def test_a_missing_cost_is_counted_as_incomplete_not_as_free():
    summary = summarise_realised([entry(profit=10.0, commission=None, swap=None)])

    assert summary["net_realised"] == 10.0
    assert summary["costs_incomplete"] == 1


def test_profit_factor_is_undefined_without_a_loss():
    summary = summarise_realised([entry(profit=10.0), entry(profit=4.0)])

    assert summary["gross_profit"] == 12.0
    assert summary["gross_loss"] is None
    # No losses means no division; it is not an infinite profit factor.
    assert summary["profit_factor"] is None
    assert summary["win_rate_pct"] == 100.0


def test_win_rate_and_breakdown_use_net_values():
    summary = summarise_realised(
        [
            entry(client_order_id="a", profit=20.0, commission=0.0, swap=0.0),
            entry(client_order_id="b", profit=-15.0, commission=0.0, swap=0.0),
            entry(client_order_id="c", profit=-5.0, commission=0.0, swap=0.0),
        ]
    )

    assert summary["net_realised"] == 0.0
    assert summary["win_rate_pct"] == pytest.approx(33.33)
    assert summary["profit_factor"] == pytest.approx(1.0)
    assert summary["average_win"] == 20.0
    assert summary["average_loss"] == -10.0
    assert summary["best"] == 20.0
    assert summary["worst"] == -15.0


def test_drawdown_is_peak_to_trough_of_the_realised_curve():
    summary = summarise_realised(
        [
            entry(client_order_id="a", profit=10.0, commission=0.0, swap=0.0),
            entry(client_order_id="b", profit=-4.0, commission=0.0, swap=0.0),
            entry(client_order_id="c", profit=-3.0, commission=0.0, swap=0.0),
        ],
        opening_balance=100.0,
    )

    assert [point["value"] for point in summary["curve"]] == [10.0, 6.0, 3.0]
    assert summary["max_drawdown"] == 7.0
    assert summary["max_drawdown_pct"] == 7.0


def test_drawdown_percentage_is_unknown_without_an_opening_balance():
    summary = summarise_realised([entry(profit=-5.0, commission=0.0, swap=0.0)])

    assert summary["max_drawdown"] == 5.0
    # No denominator was provided, so no percentage is invented.
    assert summary["max_drawdown_pct"] is None


def test_the_curve_follows_close_time_not_insertion_order():
    summary = summarise_realised(
        [
            entry(
                client_order_id="late",
                profit=5.0,
                commission=0.0,
                swap=0.0,
                minutes=10,
            ),
            entry(
                client_order_id="early",
                profit=2.0,
                commission=0.0,
                swap=0.0,
                minutes=0,
            ),
        ]
    )

    assert [point["client_order_id"] for point in summary["curve"]] == [
        "early",
        "late",
    ]
    assert [point["value"] for point in summary["curve"]] == [2.0, 7.0]


def test_daily_buckets_group_by_close_date():
    summary = summarise_realised(
        [
            entry(client_order_id="a", profit=5.0, commission=0.0, swap=0.0, minutes=0),
            entry(client_order_id="b", profit=-2.0, commission=0.0, swap=0.0, minutes=30),
            entry(
                client_order_id="c",
                profit=3.0,
                commission=0.0,
                swap=0.0,
                minutes=24 * 60,
            ),
        ]
    )

    assert [row["date"] for row in summary["daily"]] == [
        "2025-06-01",
        "2025-06-02",
    ]
    assert [row["value"] for row in summary["daily"]] == [3.0, 3.0]


# --- which reservations count --------------------------------------------


def test_in_memory_store_lists_closed_entries_per_broker_newest_first():
    store = InMemoryExecutionStore()
    store.reserve(entry(client_order_id="open", status="submitted", minutes=0))
    store.reserve(entry(client_order_id="closed-old", minutes=1))
    store.reserve(entry(client_order_id="closed-new", minutes=5))
    store.reserve(entry(broker="ctrader", client_order_id="other-broker", minutes=2))

    mt5 = store.closed_entries("mt5")

    assert [item.client_order_id for item in mt5] == ["closed-new", "closed-old"]
    assert all(item.status == "closed" for item in mt5)


def test_in_memory_store_reports_every_broker_when_asked():
    store = InMemoryExecutionStore()
    store.reserve(entry(broker="mt5", client_order_id="a"))
    store.reserve(entry(broker="ctrader", client_order_id="b"))

    assert len(store.closed_entries()) == 2


def test_database_store_excludes_open_and_cancelled_reservations(clean_db):
    store = DatabaseExecutionStore()
    closed = entry(client_order_id="sg-closed", profit=12.0)
    store.reserve(closed)
    store.update(replace(closed, status="closed"))
    cancelled = entry(client_order_id="sg-cancelled")
    store.reserve(cancelled)
    store.update(replace(cancelled, status="cancelled", profit=None))

    items = store.closed_entries("mt5")

    assert [item.client_order_id for item in items] == ["sg-closed"]
    assert items[0].profit == 12.0


def test_database_store_filters_by_broker(clean_db):
    store = DatabaseExecutionStore()
    for broker, client_id in (("mt5", "sg-mt5"), ("ctrader", "sg-ctrader")):
        row = entry(broker=broker, client_order_id=client_id)
        store.reserve(row)
        store.update(replace(row, status="closed"))

    assert [item.client_order_id for item in store.closed_entries("ctrader")] == [
        "sg-ctrader"
    ]


def test_database_store_splits_demo_from_live(clean_db):
    """A demo result must never be readable as a live one, or the reverse."""

    store = DatabaseExecutionStore()
    for client_id, mode in (("sg-demo", "demo"), ("sg-live", "live")):
        row = entry(client_order_id=client_id, status="filled")
        row = replace(row, mode=mode)
        store.reserve(row)
        store.update(replace(row, status="closed"))

    assert [item.client_order_id for item in store.closed_entries(mode="demo")] == [
        "sg-demo"
    ]
    assert [item.client_order_id for item in store.closed_entries(mode="live")] == [
        "sg-live"
    ]
    # No filter means both, which is what "no scope asked" looks like.
    assert len(store.closed_entries("mt5")) == 2


def test_in_memory_store_splits_demo_from_live():
    store = InMemoryExecutionStore()
    store.reserve(replace(entry(client_order_id="a"), mode="demo"))
    store.reserve(replace(entry(client_order_id="b"), mode="live"))

    assert [item.client_order_id for item in store.closed_entries(mode="live")] == [
        "b"
    ]
