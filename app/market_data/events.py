"""Economic-events data source (P1-5).

Provides a deterministic, in-memory economic calendar that SCOUT can use to
detect upcoming high-impact events.  No external network calls; the provider
returns a list of events for a given instrument and time window.

Design invariants:
- The provider is deterministic (no randomness, no network).
- Events are labelled as synthetic/deterministic, never real.
- SCOUT may read events; it cannot approve or execute trades.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any


@dataclass(frozen=True)
class EconomicEvent:
    """One economic event."""

    id: str
    title: str
    currency: str
    impact: str  # "high", "medium", "low"
    scheduled_at: datetime
    actual: float | None = None
    forecast: float | None = None
    previous: float | None = None
    source: str = "synthetic"


class EconomicEventsProvider:
    """Deterministic economic-events provider.

    Returns a fixed set of synthetic events for testing and demo purposes.
    In production this would be backed by a real calendar API.
    """

    def __init__(self) -> None:
        self._events: list[EconomicEvent] = []

    def add_event(self, event: EconomicEvent) -> None:
        self._events.append(event)

    def events_for(
        self,
        *,
        currency: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        impact: str | None = None,
    ) -> list[EconomicEvent]:
        """Return events matching the filters."""
        result = list(self._events)
        if currency is not None:
            result = [e for e in result if e.currency.upper() == currency.upper()]
        if start is not None:
            result = [e for e in result if e.scheduled_at >= start]
        if end is not None:
            result = [e for e in result if e.scheduled_at <= end]
        if impact is not None:
            result = [e for e in result if e.impact == impact]
        return sorted(result, key=lambda e: e.scheduled_at)

    def high_impact_within(
        self, hours: int = 24, now: datetime | None = None
    ) -> list[EconomicEvent]:
        """Return high-impact events within the next ``hours`` hours."""
        moment = now or datetime.now(timezone.utc)
        end = moment + timedelta(hours=hours)
        return self.events_for(impact="high", start=moment, end=end)

    def to_dict(self, event: EconomicEvent) -> dict[str, Any]:
        return {
            "id": event.id,
            "title": event.title,
            "currency": event.currency,
            "impact": event.impact,
            "scheduled_at": event.scheduled_at.isoformat(),
            "actual": event.actual,
            "forecast": event.forecast,
            "previous": event.previous,
            "source": event.source,
        }


#: Process-wide default provider (synthetic events for demo).
_default_provider: EconomicEventsProvider | None = None


def get_default_provider() -> EconomicEventsProvider:
    global _default_provider
    if _default_provider is None:
        _default_provider = EconomicEventsProvider()
        # Seed with a few synthetic events for demo
        now = datetime.now(timezone.utc)
        _default_provider.add_event(
            EconomicEvent(
                id="evt-1",
                title="US Non-Farm Payrolls",
                currency="USD",
                impact="high",
                scheduled_at=now + timedelta(days=1),
                forecast=180000.0,
                previous=150000.0,
            )
        )
        _default_provider.add_event(
            EconomicEvent(
                id="evt-2",
                title="ECB Interest Rate Decision",
                currency="EUR",
                impact="high",
                scheduled_at=now + timedelta(days=2),
                forecast=4.5,
                previous=4.25,
            )
        )
    return _default_provider