"""One deterministic verdict about market data (M5).

Why this module exists
----------------------
Data integrity was checked in **three** places with three vocabularies:
``market_data/quality.py`` (candles), ``risk/gate.py`` (spread, quote age, gaps) and
``engines/policies.py`` (stale feed, lost session). Three components could disagree and
nothing adjudicated, so "the data is fine" was an inference from three silences.

This module is the adjudicator. It reuses those primitives — it does not re-derive
them — and returns one explicit verdict:

```
PASS     every check passed; the data may be used
BLOCKED  a check failed, with a stable code naming which one
ERROR    the evaluation itself failed (never an approval)
TIMEOUT  the caller's deadline was exceeded (never an approval)
```

Two rules, and they are why the module earns its place:

1. **Only PASS approves.** No path returns ``PASS`` for missing, stale, crossed or
   unpriceable data.
2. **Unmeasured is not zero.** A check that cannot be performed is reported as a
   failure rather than skipped, because a silently skipped check is an approval.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.config import Settings, settings
from app.market_clock import weekly_closure
from app.market_data.instruments import (
    SUPPORTED_SYMBOLS,
    SUPPORTED_TIMEFRAMES,
    normalise_timeframe,
)
from app.market_data.quality import find_duplicates, find_missing, validate_ohlc

__all__ = ["DATA_STATUSES", "DataGuard", "DataVerdict"]

logger = logging.getLogger(__name__)

STATUS_PASS = "PASS"
STATUS_BLOCKED = "BLOCKED"
STATUS_ERROR = "ERROR"
STATUS_TIMEOUT = "TIMEOUT"
DATA_STATUSES: tuple[str, ...] = (
    STATUS_PASS,
    STATUS_BLOCKED,
    STATUS_ERROR,
    STATUS_TIMEOUT,
)

#: Stable codes. An operator, a test and a console all read these, so a new failure mode
#: extends the tuple rather than inventing a string at a call site.
DATA_OK = "DATA_OK"
DATA_SYMBOL_UNSUPPORTED = "DATA_SYMBOL_UNSUPPORTED"
DATA_TIMEFRAME_UNSUPPORTED = "DATA_TIMEFRAME_UNSUPPORTED"
DATA_MISSING = "DATA_MISSING"
DATA_TIMESTAMPS = "DATA_TIMESTAMPS"
DATA_DUPLICATES = "DATA_DUPLICATES"
DATA_OHLC = "DATA_OHLC"
DATA_GAPS = "DATA_GAPS"
DATA_STALE = "DATA_STALE"
DATA_QUOTE_MISSING = "DATA_QUOTE_MISSING"
DATA_QUOTE_INVALID = "DATA_QUOTE_INVALID"
DATA_SPREAD = "DATA_SPREAD"
DATA_SESSION = "DATA_SESSION"
DATA_FEED = "DATA_FEED"
DATA_ERROR = "DATA_ERROR"
DATA_TIMEOUT = "DATA_TIMEOUT"


@dataclass(frozen=True)
class DataVerdict:
    """The one answer. ``ok`` is true only for PASS."""

    status: str
    code: str = DATA_OK
    message: str = ""
    checks: Mapping[str, bool] = field(default_factory=dict)
    facts: Mapping[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == STATUS_PASS

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "code": self.code,
            "message": self.message,
            "ok": self.ok,
            "checks": dict(self.checks),
            "facts": dict(self.facts),
        }


class DataGuard:
    """Evaluate one instrument's data and return a :class:`DataVerdict`.

    Pure and synchronous: no sockets, no database, no clock other than the one the
    caller supplies. ``timeout_seconds`` is a **cooperative** deadline checked at each
    stage boundary — the hard, thread-enforced timeout lives in the cycle supervisor
    (``app/execution/supervisor.py``), because only a caller can abandon a running
    callable.
    """

    def __init__(self, config: Settings | None = None) -> None:
        self.config = config or settings

    def _timeout(
        self, checks: Mapping[str, bool], facts: Mapping[str, Any], seconds: float | None
    ) -> DataVerdict:
        return DataVerdict(
            status=STATUS_TIMEOUT,
            code=DATA_TIMEOUT,
            message=f"the data check exceeded its {float(seconds or 0):g}s deadline",
            checks=dict(checks),
            facts=dict(facts),
        )

    def evaluate(
        self,
        *,
        symbol: str,
        timeframe: str,
        frame: Any,
        quote: Any | None = None,
        spec: Any | None = None,
        now: datetime | None = None,
        session_ok: bool | None = None,
        session_reason: str = "",
        feed_healthy: bool | None = None,
        block_on_gaps: bool | None = None,
        min_rows: int = 1,
        require_quote: bool = False,
        timeout_seconds: float | None = None,
    ) -> DataVerdict:

        """Judge the data. Returns PASS, BLOCKED, ERROR or TIMEOUT — never raises."""

        started = time.monotonic()
        checks: dict[str, bool] = {}
        facts: dict[str, Any] = {"symbol": (symbol or "").upper(), "timeframe": timeframe}

        def expired() -> bool:
            return bool(timeout_seconds) and (time.monotonic() - started) > float(
                timeout_seconds
            )

        def blocked(code: str, message: str) -> DataVerdict:
            return DataVerdict(
                status=STATUS_BLOCKED,
                code=code,
                message=message,
                checks=dict(checks),
                facts=dict(facts),
            )

        try:
            name = (symbol or "").strip().upper()
            tf = (timeframe or "").strip().upper()

            checks["SYMBOL_SUPPORTED"] = name in SUPPORTED_SYMBOLS
            if not checks["SYMBOL_SUPPORTED"]:
                return blocked(
                    DATA_SYMBOL_UNSUPPORTED,
                    f"{name or 'the symbol'} is not one of the instruments this "
                    "deployment knows how to price",
                )

            checks["TIMEFRAME_SUPPORTED"] = tf in SUPPORTED_TIMEFRAMES
            if not checks["TIMEFRAME_SUPPORTED"]:
                return blocked(
                    DATA_TIMEFRAME_UNSUPPORTED, f"{tf or 'the timeframe'} is not supported"
                )
            tf = normalise_timeframe(tf)
            if expired():
                return self._timeout(checks, facts, timeout_seconds)

            rows = 0 if frame is None else int(len(frame))
            facts["rows"] = rows
            checks["FRAME_PRESENT"] = rows >= max(1, int(min_rows))
            if frame is None or rows == 0:
                return blocked(DATA_MISSING, "no candles were returned for this instrument")
            if not checks["FRAME_PRESENT"]:
                return blocked(
                    DATA_MISSING,
                    f"{rows} candle(s) returned; the strategy needs at least {min_rows}",
                )

            timestamps = frame["timestamp"]
            checks["TIMESTAMPS_UTC"] = getattr(timestamps.dt, "tz", None) is not None
            checks["TIMESTAMPS_ORDERED"] = bool(timestamps.is_monotonic_increasing)
            if not checks["TIMESTAMPS_UTC"]:
                return blocked(
                    DATA_TIMESTAMPS,
                    "candle timestamps are not timezone-aware; a naive bar cannot be "
                    "placed in time",
                )
            if not checks["TIMESTAMPS_ORDERED"]:
                return blocked(
                    DATA_TIMESTAMPS, "candle timestamps are not in ascending order"
                )
            if expired():
                return self._timeout(checks, facts, timeout_seconds)

            duplicates = find_duplicates(frame)
            checks["NO_DUPLICATES"] = not duplicates
            facts["duplicates"] = len(duplicates)
            if duplicates:
                return blocked(
                    DATA_DUPLICATES,
                    f"{len(duplicates)} duplicate timestamp(s); the bar grid is ambiguous",
                )


            ohlc = validate_ohlc(frame)
            checks["OHLC_INTEGRITY"] = not ohlc
            facts["ohlc_problems"] = ohlc[:5]
            if ohlc:
                return blocked(DATA_OHLC, "; ".join(ohlc))

            missing = find_missing(frame, tf)
            facts["missing_bars"] = len(missing)
            facts["missing_examples"] = missing[:5]
            #: Gaps are reported by default and blocked only when the caller's policy
            #: says so — the risk gate already owns that policy per signal, and two
            #: layers blocking on the same gap would make the first refusal unreadable.
            checks["NO_GAPS"] = not (bool(block_on_gaps) and missing)
            if checks["NO_GAPS"] is False:
                return blocked(
                    DATA_GAPS,
                    f"{len(missing)} missing bar(s) inside the FX session and the "
                    "policy blocks on gaps",
                )

            if now is not None:
                verdict = self._staleness(frame, tf, now, checks, facts, blocked)
                if verdict is not None:
                    return verdict
            if expired():
                return self._timeout(checks, facts, timeout_seconds)

            if session_ok is not None:
                checks["SESSION_OPEN"] = bool(session_ok)
                if not session_ok:
                    return blocked(
                        DATA_SESSION,
                        session_reason or "the trading-session policy refuses this time",
                    )
            if feed_healthy is not None:
                checks["FEED_HEALTHY"] = bool(feed_healthy)
                if not feed_healthy:
                    return blocked(
                        DATA_FEED, "the market-data feed reports itself unavailable"
                    )

            verdict = self._quote(quote, spec, checks, facts, blocked, required=require_quote)
            if verdict is not None:
                return verdict


            return DataVerdict(
                status=STATUS_PASS,
                code=DATA_OK,
                message="the data passes every check",
                checks=dict(checks),
                facts=dict(facts),
            )
        except Exception as exc:  # noqa: BLE001 - a failure is never an approval
            logger.error(
                "Data guard evaluation failed",
                extra={
                    "event": "data_guard_error",
                    "symbol": symbol,
                    "reason": type(exc).__name__,
                },
            )
            return DataVerdict(
                status=STATUS_ERROR,
                code=DATA_ERROR,
                message=f"the data could not be evaluated ({type(exc).__name__}: {exc})",
                checks=dict(checks),
                facts=dict(facts),
            )


    # --- the two checks that need a reference ----------------------------
    def _staleness(
        self,
        frame: Any,
        timeframe: str,
        now: datetime,
        checks: dict[str, bool],
        facts: dict[str, Any],
        blocked: Any,
    ) -> DataVerdict | None:
        """Is the newest *closed* bar young enough to trade?

        The frame timestamp is the bar's **open** time. A closed-bar strategy
        cannot act until that bar closes, so the age that matters is measured
        from ``open + one timeframe``. One full interval is the allowance: if
        the next expected bar has not arrived, the feed has missed a close and a
        plan built on the old close is stale. The old 3x allowance let a feed
        that had missed two H1 closes still produce executable plans.
        """

        from app.market_data.instruments import timeframe_minutes

        last = frame["timestamp"].max()
        try:
            last_dt = last.to_pydatetime() if hasattr(last, "to_pydatetime") else last
        except Exception:  # noqa: BLE001 - an unreadable timestamp is a failure
            checks["FRESH"] = False
            return blocked(DATA_STALE, "the newest bar timestamp could not be read")
        if last_dt.tzinfo is None:
            checks["FRESH"] = False
            return blocked(DATA_STALE, "the newest bar is not timezone-aware")

        minutes = float(timeframe_minutes(timeframe))
        bar_close = last_dt + timedelta(minutes=minutes)
        #: The market being closed is not the feed being late. Measure the age at
        #: the weekly close instead of at the wall clock, so a Friday close still
        #: passes on Saturday and Sunday. The session policy refuses an entry on
        #: its own; this check only judges whether the data exists.
        closure = weekly_closure(now)
        reference = closure if closure is not None else now.astimezone(last_dt.tzinfo)
        age_minutes = max(
            0.0, (reference - bar_close).total_seconds() / 60.0
        )
        allowed = minutes
        facts["market_closed"] = closure is not None
        facts["staleness_reference"] = reference.isoformat()
        facts["bar_open_at"] = last_dt.isoformat()
        facts["bar_close_at"] = bar_close.isoformat()
        facts["bar_age_minutes"] = round(age_minutes, 2)
        facts["bar_age_basis"] = "bar_close"
        facts["max_age_minutes"] = round(allowed, 2)
        checks["FRESH"] = age_minutes <= allowed
        if not checks["FRESH"]:
            return blocked(
                DATA_STALE,
                f"the newest {timeframe} bar closed {age_minutes:.1f} minutes ago "
                f"(limit {allowed:.1f}); a missing close is stale data",
            )
        return None

    def _quote(
        self,
        quote: Any,
        spec: Any,
        checks: dict[str, bool],
        facts: dict[str, Any],
        blocked: Any,
        *,
        required: bool = False,
    ) -> DataVerdict | None:
        """Is there an executable, sane quote?

        ``required`` is how the caller says "an order is about to be priced". A missing
        quote then refuses: an order priced from a bar close is an order priced at a
        price nobody is quoting. When the caller only wants the candles judged, a
        missing quote is not a question and is left alone.
        """

        if quote is None:
            if not required:
                return None  # the caller did not ask about a quote; nothing to refuse
            checks["QUOTE_PRESENT"] = False
            return blocked(
                DATA_QUOTE_MISSING,
                "no bid/ask is available, so an entry price cannot be quoted",
            )

        try:
            bid = float(getattr(quote, "bid", 0.0) or 0.0)
            ask = float(getattr(quote, "ask", 0.0) or 0.0)
        except (TypeError, ValueError):
            checks["QUOTE_VALID"] = False
            return blocked(DATA_QUOTE_INVALID, "the quote is not numeric")
        facts["bid"] = bid
        facts["ask"] = ask
        checks["QUOTE_PRESENT"] = bid > 0 and ask > 0
        if not checks["QUOTE_PRESENT"]:
            return blocked(
                DATA_QUOTE_MISSING,
                "no bid/ask is available, so an entry price cannot be quoted",
            )
        checks["QUOTE_VALID"] = ask >= bid
        if not checks["QUOTE_VALID"]:
            return blocked(
                DATA_QUOTE_INVALID, f"the quote is crossed (bid {bid:g} > ask {ask:g})"
            )

        pip_size = float(getattr(spec, "pip_size", 0.0) or 0.0) if spec is not None else 0.0
        if pip_size <= 0:
            #: Without a pip size the spread cannot be expressed, and an unmeasurable
            #: spread is a refusal (rule 2), not a pass.
            checks["SPREAD_MEASURABLE"] = False
            return blocked(
                DATA_SPREAD,
                "the instrument's pip size is unknown, so the spread cannot be measured",
            )
        spread_pips = (ask - bid) / pip_size
        limit = float(self.config.max_spread_pips)
        facts["spread_pips"] = round(spread_pips, 3)
        facts["max_spread_pips"] = limit
        checks["SPREAD_OK"] = spread_pips <= limit
        if not checks["SPREAD_OK"]:
            return blocked(
                DATA_SPREAD,
                f"the spread is {spread_pips:.1f} pips (limit {limit:.1f})",
            )
        return None

