"""Protective policies: the conditions that stop an engine on their own.

The risk gate refuses *one signal*.  A policy is stronger: when the account has
already lost more than its daily, weekly or monthly budget, has drawn down past its
high-water mark, has hit the consecutive-loss limit, has stopped receiving market
data, or has lost the broker session, the engine **pauses itself** and stays paused
until an operator resumes it.

Deliberate choices:

* a policy pauses, it never flattens.  Closing a position is a broker action with
  its own costs; a protective pause must not become an unplanned exit;
* policies are evaluated from the same client-side facts the gate uses, so there is
  one definition of "daily loss" in the platform;
* the first match wins and is reported with the number that triggered it — an
  operator should not have to reconstruct the arithmetic.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.config import Settings, settings
from app.risk.account_state import (
    POLICY_CONSECUTIVE_LOSSES,
    POLICY_DAILY_LOSS,
    POLICY_DATA_STALE,
    POLICY_DRAWDOWN,
    POLICY_MONTHLY_LOSS,
    POLICY_SESSION_LOST,
    POLICY_WEEKLY_LOSS,
)

__all__ = ["PolicyAction", "POLICY_CODES", "evaluate_policies"]

POLICY_CODES = (
    POLICY_DAILY_LOSS,
    POLICY_WEEKLY_LOSS,
    POLICY_MONTHLY_LOSS,
    POLICY_DRAWDOWN,
    POLICY_CONSECUTIVE_LOSSES,
    POLICY_DATA_STALE,
    POLICY_SESSION_LOST,
)

#: Consecutive failed market-data reads that count as a lost session.  One
#: hiccup is noise; three in a row is a broker that is not answering.
DATA_FAILURE_LIMIT = 3


@dataclass(frozen=True)
class PolicyAction:
    code: str
    message: str
    observed: float | None = None
    limit: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "observed": None if self.observed is None else round(self.observed, 2),
            "limit": None if self.limit is None else round(self.limit, 2),
        }


def _number(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def evaluate_policies(
    facts: Mapping[str, Any],
    *,
    config: Settings | None = None,
    data_age_seconds: float | None = None,
    interval_seconds: int = 60,
    data_failures: int = 0,
) -> PolicyAction | None:
    """Return the first policy that has fired, or ``None`` when all is well."""

    cfg = config or settings
    balance = _number(facts.get("opening_balance")) or _number(facts.get("balance"))
    equity = _number(facts.get("equity"))
    streak = _number(facts.get("consecutive_losses"))

    if balance and balance > 0:
        day = _number(facts.get("day_realized_pnl"))
        if day is not None:
            limit = balance * cfg.daily_loss_limit_pct / 100.0
            if day <= -limit + 1e-9:
                return PolicyAction(
                    POLICY_DAILY_LOSS,
                    (
                        f"realised {day:.2f} today against a {limit:.2f} daily loss "
                        "limit; the engine is paused until an operator resumes it"
                    ),
                    observed=day,
                    limit=-limit,
                )
        week = _number(facts.get("week_realized_pnl"))
        if week is not None:
            limit = balance * cfg.weekly_loss_limit_pct / 100.0
            if week <= -limit + 1e-9:
                return PolicyAction(
                    POLICY_WEEKLY_LOSS,
                    f"realised {week:.2f} this week against a {limit:.2f} weekly limit",
                    observed=week,
                    limit=-limit,
                )
        month = _number(facts.get("month_realized_pnl"))
        if month is not None:
            limit = balance * cfg.monthly_loss_limit_pct / 100.0
            if month <= -limit + 1e-9:
                return PolicyAction(
                    POLICY_MONTHLY_LOSS,
                    f"realised {month:.2f} this month against a {limit:.2f} monthly limit",
                    observed=month,
                    limit=-limit,
                )

    high_water = _number(facts.get("high_water_equity"))
    if equity is not None and high_water and high_water > 0:
        floor = high_water * (1.0 - cfg.max_drawdown_pct / 100.0)
        if equity <= floor + 1e-9:
            return PolicyAction(
                POLICY_DRAWDOWN,
                (
                    f"equity {equity:.2f} is at or below the {cfg.max_drawdown_pct:.1f}% "
                    f"drawdown floor {floor:.2f} from a high of {high_water:.2f}"
                ),
                observed=equity,
                limit=floor,
            )

    if streak is not None and streak >= cfg.max_consecutive_losses:
        return PolicyAction(
            POLICY_CONSECUTIVE_LOSSES,
            (
                f"{int(streak)} consecutive realised losses reached the "
                f"{cfg.max_consecutive_losses} limit"
            ),
            observed=streak,
            limit=float(cfg.max_consecutive_losses),
        )

    if data_failures >= DATA_FAILURE_LIMIT:
        return PolicyAction(
            POLICY_SESSION_LOST,
            (
                f"{data_failures} consecutive market-data reads failed; the broker "
                "session is treated as lost"
            ),
            observed=float(data_failures),
            limit=float(DATA_FAILURE_LIMIT),
        )

    if data_age_seconds is not None:
        # Three intervals of slack with a three-minute floor: a slow tick is not a
        # dead feed, but a feed that has been silent for several intervals is.
        allowed = max(3 * max(10, int(interval_seconds)), 180)
        if data_age_seconds > allowed:
            return PolicyAction(
                POLICY_DATA_STALE,
                (
                    f"no market data has been seen for {data_age_seconds:.0f}s "
                    f"(limit {allowed}s)"
                ),
                observed=data_age_seconds,
                limit=float(allowed),
            )
    return None
