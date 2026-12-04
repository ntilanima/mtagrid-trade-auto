"""Protective policies: each trigger fires once, with the number that caused it."""

from __future__ import annotations

import pytest

from app.config import Settings
from app.engines.policies import DATA_FAILURE_LIMIT, evaluate_policies


def settings(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        daily_loss_limit_pct=1.0,
        weekly_loss_limit_pct=3.0,
        monthly_loss_limit_pct=8.0,
        max_drawdown_pct=10.0,
        max_consecutive_losses=4,
    )
    values.update(overrides)
    return Settings(**values)


def facts(**overrides):
    values = dict(
        opening_balance=10_000.0,
        equity=10_000.0,
        high_water_equity=10_000.0,
        day_realized_pnl=0.0,
        week_realized_pnl=0.0,
        month_realized_pnl=0.0,
        consecutive_losses=0,
    )
    values.update(overrides)
    return values


def test_a_healthy_account_fires_nothing():
    assert evaluate_policies(facts(), config=settings()) is None


def test_the_daily_loss_limit_fires_at_the_limit():
    action = evaluate_policies(
        facts(day_realized_pnl=-100.0), config=settings()  # 1% of 10,000
    )

    assert action is not None
    assert action.code == "DAILY_LOSS_LIMIT"
    assert action.observed == pytest.approx(-100.0)
    assert action.limit == pytest.approx(-100.0)
    assert "daily loss limit" in action.message


def test_a_day_inside_the_limit_does_not_fire():
    assert evaluate_policies(facts(day_realized_pnl=-99.0), config=settings()) is None


def test_the_weekly_and_monthly_limits_fire():
    weekly = evaluate_policies(facts(week_realized_pnl=-300.0), config=settings())
    assert weekly is not None and weekly.code == "WEEKLY_LOSS_LIMIT"

    monthly = evaluate_policies(facts(month_realized_pnl=-800.0), config=settings())
    assert monthly is not None and monthly.code == "MONTHLY_LOSS_LIMIT"


def test_the_drawdown_policy_uses_the_high_water_mark():
    action = evaluate_policies(
        facts(equity=9_000.0, high_water_equity=10_000.0),
        config=settings(max_drawdown_pct=10.0),
    )

    assert action is not None
    assert action.code == "MAX_DRAWDOWN"
    assert action.limit == pytest.approx(9_000.0)
    assert "high of 10000.00" in action.message


def test_the_consecutive_loss_limit_fires():
    action = evaluate_policies(facts(consecutive_losses=4), config=settings())

    assert action is not None
    assert action.code == "CONSECUTIVE_LOSSES"
    assert action.observed == pytest.approx(4.0)


def test_a_lost_session_fires_after_consecutive_data_failures():
    action = evaluate_policies(
        facts(), config=settings(), data_failures=DATA_FAILURE_LIMIT
    )

    assert action is not None
    assert action.code == "BROKER_SESSION_LOST"
    assert str(DATA_FAILURE_LIMIT) in action.message

    assert (
        evaluate_policies(facts(), config=settings(), data_failures=DATA_FAILURE_LIMIT - 1)
        is None
    )


def test_stale_market_data_fires_after_several_intervals():
    action = evaluate_policies(
        facts(), config=settings(), data_age_seconds=1_000.0, interval_seconds=60
    )
    assert action is not None and action.code == "MARKET_DATA_STALE"

    # Two minutes of silence on a 60s interval is inside the three-interval window.
    assert (
        evaluate_policies(
            facts(), config=settings(), data_age_seconds=120.0, interval_seconds=60
        )
        is None
    )


def test_unknown_facts_never_fire_a_loss_policy():
    # An empty facts dict means nothing was measurable; the policy engine must not
    # invent a breach (the gate separately refuses to trade on unknown P&L).
    assert evaluate_policies({}, config=settings()) is None


def test_the_daily_limit_is_measured_from_the_opening_balance():
    # Equity has already fallen to 9,900 but the day's realised loss is only 50:
    # the limit is about realised money, not a floating drawdown.
    assert (
        evaluate_policies(
            facts(opening_balance=10_000.0, equity=9_900.0, day_realized_pnl=-50.0),
            config=settings(),
        )
        is None
    )
