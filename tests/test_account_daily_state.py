"""The durable per-account trading day: baseline, high-water, policies, history."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from app.risk.account_state import AccountDailyStateService

ACCOUNT = "11111111-2222-3333-4444-555555555555"
DAY = date(2026, 1, 5)


def test_the_first_observation_fixes_the_opening_values(clean_db):
    service = AccountDailyStateService()

    first = service.observe(ACCOUNT, balance=10_000.0, equity=10_050.0, day=DAY)

    assert first["opening_balance"] == pytest.approx(10_000.0)
    assert first["opening_equity"] == pytest.approx(10_050.0)
    assert first["high_water_equity"] == pytest.approx(10_050.0)
    assert first["trading_day"] == DAY.isoformat()


def test_later_observations_never_rewrite_the_opening_balance(clean_db):
    service = AccountDailyStateService()
    service.observe(ACCOUNT, balance=10_000.0, equity=10_000.0, day=DAY)

    # The account lost 400 during the day; the daily limit must still be measured
    # from the opening balance, not from the balance after the loss.
    later = service.observe(ACCOUNT, balance=9_600.0, equity=9_600.0, day=DAY)

    assert later["opening_balance"] == pytest.approx(10_000.0)
    assert later["high_water_equity"] == pytest.approx(10_000.0)


def test_the_high_water_mark_only_rises(clean_db):
    service = AccountDailyStateService()
    service.observe(ACCOUNT, balance=10_000.0, equity=10_000.0, day=DAY)

    up = service.observe(ACCOUNT, balance=10_500.0, equity=10_600.0, day=DAY)
    down = service.observe(ACCOUNT, balance=10_200.0, equity=10_100.0, day=DAY)

    assert up["high_water_equity"] == pytest.approx(10_600.0)
    assert down["high_water_equity"] == pytest.approx(10_600.0)


def test_each_day_is_its_own_row(clean_db):
    service = AccountDailyStateService()
    service.observe(ACCOUNT, balance=10_000.0, equity=10_000.0, day=DAY)
    tomorrow = DAY + timedelta(days=1)

    next_day = service.observe(ACCOUNT, balance=9_700.0, equity=9_700.0, day=tomorrow)

    assert next_day["opening_balance"] == pytest.approx(9_700.0)
    assert next_day["high_water_equity"] == pytest.approx(9_700.0)
    assert service.read(ACCOUNT, day=DAY)["opening_balance"] == pytest.approx(10_000.0)


def test_broker_realised_facts_are_mirrored(clean_db):
    service = AccountDailyStateService()
    service.observe(ACCOUNT, balance=10_000.0, equity=10_000.0, day=DAY)

    record = service.record_pnl(
        ACCOUNT, realised_pnl=-120.5, trades_closed=3, consecutive_losses=2, day=DAY
    )

    assert record["realised_pnl"] == pytest.approx(-120.5)
    assert record["trades_closed"] == 3
    assert record["consecutive_losses"] == 2


def test_policies_can_be_set_cleared_and_listed(clean_db):
    service = AccountDailyStateService()
    service.observe(ACCOUNT, balance=10_000.0, equity=10_000.0, day=DAY)

    service.set_policy(ACCOUNT, "DAILY_LOSS_LIMIT", "lost 120", day=DAY)
    service.set_policy(ACCOUNT, "MAX_DRAWDOWN", "equity below floor", day=DAY)
    assert service.policies(ACCOUNT, day=DAY) == {
        "DAILY_LOSS_LIMIT": "lost 120",
        "MAX_DRAWDOWN": "equity below floor",
    }

    service.clear_policy(ACCOUNT, "MAX_DRAWDOWN", day=DAY)
    assert set(service.policies(ACCOUNT, day=DAY)) == {"DAILY_LOSS_LIMIT"}

    service.clear_policy(ACCOUNT, day=DAY)
    assert service.policies(ACCOUNT, day=DAY) == {}


def test_history_is_ordered_newest_first_and_bounded(clean_db):
    service = AccountDailyStateService()
    # ``history`` is a rolling window from today, so seed days relative to it.
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=offset) for offset in range(3)]
    for day in days:
        service.observe(ACCOUNT, balance=10_000.0, equity=10_000.0, day=day)

    history = service.history(ACCOUNT, days=30)

    assert [row["trading_day"] for row in history] == [day.isoformat() for day in days]


def test_an_unknown_account_has_no_state(clean_db):
    service = AccountDailyStateService()
    assert service.read("missing") is None
    assert service.policies("missing") == {}
