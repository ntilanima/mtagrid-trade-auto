"""The FX trading week, in one place.

Data freshness, signal expiry and the data guard all ask the same question:
"has time passed that the market could have used?" Between the Friday 21:00
UTC close and the Sunday 21:00 UTC open the answer is no: no bar can close and
no quote can move, so a Friday close is still the current one.

Keeping the rule here means the guard and the strategy layer cannot disagree
about whether a weekend makes a plan stale. The session policy still decides
whether an *entry* is allowed; this module only says whether time exists that
the market could have used.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

__all__ = ["WEEK_CLOSE_HOUR", "effective_now", "weekly_closure"]

#: Friday 21:00 UTC is the weekly close used by the supported FX feed.
WEEK_CLOSE_HOUR = 21


def weekly_closure(now: datetime) -> datetime | None:
    """The instant the market last closed, when it is closed now.

    Returns ``None`` while the market is open. A naive datetime has no
    defensible position in the week, so it is treated as open (the caller's
    staleness checks reject it separately).
    """

    if now.tzinfo is None:
        return None
    moment = now.astimezone(UTC)
    weekday = moment.weekday()  # Monday = 0 ... Sunday = 6
    close = moment.replace(
        hour=WEEK_CLOSE_HOUR, minute=0, second=0, microsecond=0
    )
    if weekday == 4 and moment.hour >= WEEK_CLOSE_HOUR:  # Friday after the close
        return close
    if weekday == 5:  # Saturday
        return close - timedelta(days=1)
    if weekday == 6 and moment.hour < WEEK_CLOSE_HOUR:  # Sunday before the open
        return close - timedelta(days=2)
    return None


def effective_now(now: datetime) -> datetime:
    """The clock the market has actually run, frozen during the weekly closure.

    During the closure the newest instant the market could have reached is the
    close, so an age measured against it is the age the market sees.
    """

    closure = weekly_closure(now)
    if closure is not None:
        return closure
    return now.astimezone(UTC) if now.tzinfo is not None else now
