"""SCOUT — market discovery.

SCOUT monitors configured instruments, detects unusual conditions, and identifies
potential opportunities. It **cannot** approve or execute trades, and it does not
describe an order: its output is a :class:`~app.agents.contracts.Discovery` — codes,
notes and evidence references — which ANALYST and SKEPTIC may use.

Design invariants (enforced by the package, not convention):
- SCOUT never imports broker, execution, or risk modules.
- SCOUT never invents a price. It reasons only about ``context.observations`` that the
  caller measured (spread, volatility, session, quote age) and the economic-events
  provider.
- With no observations at all, SCOUT has nothing to say and returns ``None``, which the
  runner records as ``SKIPPED`` — never as ``OK``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.agents.contracts import AgentContext, Discovery, EvidenceRef
from app.market_data.events import EconomicEventsProvider, get_default_provider


def _number(observations: dict[str, Any], key: str) -> float | None:
    value = observations.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class Scout:
    """SCOUT — discovers conditions worth attention, and nothing more."""

    role = "SCOUT"

    #: A volatility expansion is a reading this much above its own baseline.
    VOLATILITY_EXPANSION_RATIO = 1.5
    #: A quote older than this cannot support a discovery.
    MAX_QUOTE_AGE_MINUTES = 5.0

    def __init__(
        self,
        value: Any | None = None,
        *,
        events_provider: EconomicEventsProvider | None = None,
    ) -> None:
        self.value = value
        self._events_provider = events_provider or get_default_provider()

    def evaluate(self, context: AgentContext) -> Discovery | dict | None:
        if self.value is not None:
            return self.value

        observations = getattr(context, "observations", None) or {}
        evidence = tuple(getattr(context, "evidence", ()) or ())
        #: Only measured facts count. Bookkeeping keys (an empty event list, an engine
        #: id) are not observations; evidence alone is a pointer, not a reading.
        measured = {
            key: value
            for key, value in observations.items()
            if value is not None
            and key
            not in (
                "account_id",
                "engine_id",
                "events",
                "events_available",
                "events_status",
            )
        }
        #: An unavailable calendar is itself something to report, even when no market
        #: reading was supplied; otherwise silence would look like a clear calendar.
        if not measured and observations.get("events_available") is not False:
            # Nothing measured, nothing to discover. Not an empty approval.
            return None

        codes: list[str] = []
        notes: list[str] = []

        spread = _number(observations, "spread_pips")
        max_spread = _number(observations, "max_spread_pips")
        if spread is not None and max_spread is not None and spread > max_spread:
            codes.append("SPREAD_ELEVATED")
            notes.append(f"spread {spread:g} pips exceeds {max_spread:g}")

        atr = _number(observations, "atr")
        baseline = _number(observations, "atr_baseline")
        if atr is not None and baseline is not None and baseline > 0:
            ratio = atr / baseline
            if ratio >= self.VOLATILITY_EXPANSION_RATIO:
                codes.append("VOLATILITY_EXPANSION")
                notes.append(f"ATR is {ratio:.2f}x its baseline")

        if observations.get("session_open") is False:
            codes.append("SESSION_CLOSED")
            notes.append("the configured trading session is closed")

        quote_age = _number(observations, "quote_age_minutes")
        if quote_age is not None and quote_age > self.MAX_QUOTE_AGE_MINUTES:
            codes.append("QUOTE_STALE")
            notes.append(f"the quote is {quote_age:g} minutes old")

        history = _number(observations, "history_bars")
        if history is not None and history <= 0:
            codes.append("NO_HISTORY")
            notes.append("no bar history was supplied")

        base = (context.instrument or "")[:3]
        quote = (context.instrument or "")[3:]
        #: Judge the window at the cycle's own time, not wall-clock time: a replayed or
        #: delayed cycle must see the events that applied when it was produced.
        now = getattr(context, "generated_at", None) or datetime.now(timezone.utc)
        upcoming = self._events_provider.high_impact_within(hours=24, now=now)
        relevant = [event for event in upcoming if event.currency in (base, quote)]
        if relevant:
            codes.append("EVENT_RISK")
            notes.append(
                f"high-impact event within 24h: {relevant[0].title} "
                f"({relevant[0].currency})"
            )

        #: Unknown is not clear. An unavailable calendar is reported as an
        #: observation, never silently treated as "no events".
        if observations.get("events_available") is False:
            codes.append("EVENTS_UNAVAILABLE")
            reason = (observations.get("events_status") or {}).get("reason") or ""
            notes.append(
                "the economic calendar could not be read"
                + (f" ({reason})" if reason else "")
            )

        if not codes:
            codes.append("NO_DISCOVERY")
            notes.append("no unusual condition was measured")

        if not evidence:
            evidence = (
                EvidenceRef(
                    source="market_data",
                    ref=f"{context.instrument}:{context.timeframe}",
                    as_of=getattr(context, "generated_at", None),
                ),
            )

        #: A candidate is an *observation* that something is worth reviewing; it is
        #: not a trade and it carries no entry, stop or target.
        candidate = bool(
            {"VOLATILITY_EXPANSION", "SPREAD_ELEVATED", "EVENT_RISK"} & set(codes)
        )
        return Discovery(
            instrument=context.instrument,
            timeframe=context.timeframe,
            codes=tuple(codes),
            notes=tuple(notes),
            candidate=candidate,
            evidence=evidence,
        )
