"""Economic-events data source.

Two providers share one interface:

* :class:`SyntheticEconomicEventsProvider` — deterministic events for tests and demos.
  Every event is labelled ``source="synthetic"``.
* :class:`FmpEconomicCalendarProvider` — a real Financial Modeling Prep economic
  calendar (``/stable/economic-calendar``), fetched over HTTP, cached, and parsed into
  :class:`EconomicEvent` rows.

Design invariants
-----------------
* **No silent substitution.** When a real provider is configured but has no key or the
  fetch fails, it returns no remote events and reports
  ``status()["available"] == False`` with a sanitised reason. It never pretends to be
  the synthetic provider, and it never invents an event.
* **No secret leaks.** The API key is used only in the request query string. Errors are
  recorded as an exception type and HTTP status, never ``str(exc)`` (which can contain
  the URL and therefore the key), and ``status()`` never includes it.
* **Cached, windowed fetches.** A request for a window already covered by a fresh cache
  is served locally. A failed fetch is cached for the same TTL, so an outage does not
  produce one network call per agent run.
* **Manual events remain available.** ``add_event`` is used by tests and by callers
  that already hold an event; it is never discarded by a refresh.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

__all__ = [
    "EconomicEvent",
    "EconomicEventsProvider",
    "FmpEconomicCalendarProvider",
    "SyntheticEconomicEventsProvider",
    "build_events_provider",
    "get_default_provider",
    "reset_default_provider",
    "set_default_provider",
]

logger = logging.getLogger(__name__)

#: The status vocabulary a provider reports. ``available`` false means "unknown", not
#: "no events happened".
STATUS_OK = "ok"
STATUS_NOT_FETCHED = "not_fetched"
STATUS_DISABLED = "disabled"
STATUS_KEY_MISSING = "api_key_missing"
STATUS_HTTP_ERROR = "http_error"
STATUS_INVALID_RESPONSE = "invalid_response"
STATUS_ERROR = "error"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_moment(value: Any) -> datetime | None:
    """Parse FMP's ``YYYY-MM-DD HH:MM:SS`` (UTC) or an ISO timestamp."""

    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _event_id(*parts: Any) -> str:
    """A stable id that does not depend on row order."""

    digest = hashlib.sha1("|".join(str(part or "") for part in parts).encode()).hexdigest()
    return f"evt-{digest[:16]}"


@dataclass(frozen=True)
class EconomicEvent:
    """One economic event."""

    id: str
    title: str
    currency: str
    impact: str  # "high", "medium", "low", "unknown"
    scheduled_at: datetime
    actual: float | None = None
    forecast: float | None = None
    previous: float | None = None
    country: str = ""
    unit: str = ""
    source: str = "synthetic"


class EconomicEventsProvider:
    """In-memory provider: the base every other provider shares.

    It holds manually supplied events and answers the filter questions the agents ask.
    Subclasses add a remote source without changing the query interface.
    """

    name = "memory"

    def __init__(self, events: Iterable[EconomicEvent] | None = None) -> None:
        self._events: list[EconomicEvent] = list(events or ())
        self._last_error = ""
        self._last_fetched_at: datetime | None = None
        self._available = True

    # --- writing ---------------------------------------------------------
    def add_event(self, event: EconomicEvent) -> None:
        self._events.append(event)

    # --- reading ---------------------------------------------------------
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

        moment = now or _utcnow()
        end = moment + timedelta(hours=hours)
        return self.events_for(impact="high", start=moment, end=end)

    def status(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "available": bool(self._available),
            "reason": self._last_error,
            "last_fetched_at": (
                self._last_fetched_at.isoformat() if self._last_fetched_at else None
            ),
            "event_count": len(self._events),
            "source": self.name,
        }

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
            "country": event.country,
            "unit": event.unit,
            "source": event.source,
        }


class SyntheticEconomicEventsProvider(EconomicEventsProvider):
    """Deterministic events for tests and demos. Every row is labelled synthetic."""

    name = "synthetic"

    def __init__(self, *, seed: bool = True) -> None:
        super().__init__()
        if seed:
            now = _utcnow()
            self.add_event(
                EconomicEvent(
                    id="evt-1",
                    title="US Non-Farm Payrolls",
                    currency="USD",
                    impact="high",
                    scheduled_at=now + timedelta(days=1),
                    forecast=180000.0,
                    previous=150000.0,
                    source="synthetic",
                )
            )
            self.add_event(
                EconomicEvent(
                    id="evt-2",
                    title="ECB Interest Rate Decision",
                    currency="EUR",
                    impact="high",
                    scheduled_at=now + timedelta(days=2),
                    forecast=4.5,
                    previous=4.25,
                    source="synthetic",
                )
            )


class FmpEconomicCalendarProvider(EconomicEventsProvider):
    """A real economic calendar, fetched from Financial Modeling Prep.

    The request is made only when the configured key is present and the requested
    window is not already cached. ``client`` is injectable so tests can use an
    ``httpx.MockTransport`` and no network is touched.
    """

    name = "fmp"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://financialmodelingprep.com/stable/economic-calendar",
        timeout_seconds: float = 8.0,
        cache_seconds: int = 900,
        client: Any | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__()
        self._api_key = (api_key or "").strip()
        self._base_url = base_url
        self._timeout = float(timeout_seconds)
        self._cache_seconds = max(0, int(cache_seconds))
        self._client = client
        self._clock = clock or _utcnow
        self._remote: list[EconomicEvent] = []
        self._covered: tuple[datetime, datetime] | None = None
        self._attempted_at: datetime | None = None
        #: A key alone is not evidence the feed works. Until a fetch succeeds, the
        #: calendar is "unknown", which is why ``available`` starts false.
        self._available = False
        self._last_error = STATUS_NOT_FETCHED
        if not self._api_key:
            self._last_error = STATUS_KEY_MISSING

    # --- window management ----------------------------------------------
    def events_for(
        self,
        *,
        currency: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        impact: str | None = None,
    ) -> list[EconomicEvent]:
        """Manual events plus remote events, deduplicated by id."""

        self._ensure_window(start, end)
        merged: dict[str, EconomicEvent] = {event.id: event for event in self._events}
        for event in self._remote:
            merged.setdefault(event.id, event)
        rows = list(merged.values())
        if currency is not None:
            rows = [e for e in rows if e.currency.upper() == currency.upper()]
        if start is not None:
            rows = [e for e in rows if e.scheduled_at >= start]
        if end is not None:
            rows = [e for e in rows if e.scheduled_at <= end]
        if impact is not None:
            rows = [e for e in rows if e.impact == impact]
        return sorted(rows, key=lambda e: e.scheduled_at)

    def high_impact_within(
        self, hours: int = 24, now: datetime | None = None
    ) -> list[EconomicEvent]:
        moment = now or self._clock()
        return self.events_for(
            impact="high", start=moment, end=moment + timedelta(hours=hours)
        )

    def _ensure_window(
        self, start: datetime | None, end: datetime | None
    ) -> None:
        moment = self._clock()
        window_start = (start or moment).astimezone(timezone.utc)
        window_end = (end or (window_start + timedelta(days=1))).astimezone(timezone.utc)
        if window_end <= window_start:
            window_end = window_start + timedelta(days=1)

        if self._fresh_enough(window_start, window_end):
            return

        self._attempted_at = moment
        if not self._api_key:
            self._available = False
            self._last_error = STATUS_KEY_MISSING
            return

        self._fetch(window_start, window_end)

    def _fresh_enough(self, start: datetime, end: datetime) -> bool:
        if self._attempted_at is None or self._covered is None:
            return False
        age = (self._clock() - self._attempted_at).total_seconds()
        if age > self._cache_seconds:
            return False
        covered_start, covered_end = self._covered
        return covered_start <= start and end <= covered_end

    def _fetch(self, start: datetime, end: datetime) -> None:
        import httpx

        #: FMP accepts at most 90 days; the agent window is far smaller. Clamp anyway
        #: so a bad caller cannot build a request the vendor rejects.
        if (end - start).days > 90:
            end = start + timedelta(days=90)
        params = {
            "from": start.strftime("%Y-%m-%d"),
            "to": end.strftime("%Y-%m-%d"),
        }
        client = self._client
        owns_client = client is None
        if owns_client:
            client = httpx.Client(timeout=self._timeout)
        try:
            response = client.get(
                self._base_url,
                params=params,
                headers={"apikey": self._api_key},
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            #: ``str(exc)`` can contain the request URL (and therefore the key). Only
            #: the status code is recorded.
            self._available = False
            self._last_error = f"{STATUS_HTTP_ERROR}:{exc.response.status_code}"
            self._covered = (start, end)
            logger.warning(
                "economic calendar returned HTTP %s", exc.response.status_code,
                extra={"event": "economic_events_http_error"},
            )
            return
        except Exception as exc:  # noqa: BLE001 - an outage is "unknown", not "clear"
            self._available = False
            self._last_error = type(exc).__name__
            self._covered = (start, end)
            logger.warning(
                "economic calendar fetch failed",
                extra={"event": "economic_events_fetch_failed", "error": type(exc).__name__},
            )
            return
        finally:
            if owns_client:
                client.close()

        parsed = self._parse(payload)
        if parsed is None:
            self._available = False
            self._last_error = STATUS_INVALID_RESPONSE
            self._covered = (start, end)
            return

        self._remote = parsed
        self._covered = (start, end)
        self._last_fetched_at = self._clock()
        self._available = True
        self._last_error = STATUS_OK

    @staticmethod
    def _parse(payload: Any) -> list[EconomicEvent] | None:
        if payload is None:
            return []
        if not isinstance(payload, list):
            return None
        events: list[EconomicEvent] = []
        for row in payload:
            if not isinstance(row, dict):
                continue
            title = str(row.get("event") or "").strip()
            currency = str(row.get("currency") or "").strip().upper()
            scheduled = _parse_moment(row.get("date"))
            if not title or not currency or scheduled is None:
                #: A row without an instrument currency or a timestamp cannot be
                #: matched to a pair; dropping it is not the same as inventing one.
                continue
            impact = str(row.get("impact") or "unknown").strip().lower()
            events.append(
                EconomicEvent(
                    id=_event_id(scheduled.isoformat(), currency, title),
                    title=title,
                    currency=currency,
                    impact=impact,
                    scheduled_at=scheduled,
                    actual=_as_float(row.get("actual")),
                    forecast=_as_float(row.get("estimate")),
                    previous=_as_float(row.get("previous")),
                    country=str(row.get("country") or ""),
                    unit=str(row.get("unit") or ""),
                    source="fmp",
                )
            )
        return events

    def status(self) -> dict[str, Any]:
        body = super().status()
        body.update(
            {
                "event_count": len(self._events) + len(self._remote),
                "source": "fmp" if self._available else self.name,
            }
        )
        return body


#: Process-wide default provider. Rebuilt from settings on first use, and replaceable
#: in tests so no network is touched.
_default_provider: EconomicEventsProvider | None = None


def build_events_provider(config: Any | None = None) -> EconomicEventsProvider:
    """Build the configured provider. Never falls back to synthetic silently."""

    if config is None:
        from app.config import settings as config  # local import: avoid a cycle

    kind = str(getattr(config, "economic_events_provider", "fmp") or "fmp").lower()
    if kind in ("none", "disabled"):
        provider = EconomicEventsProvider()
        provider.name = "none"
        provider._available = False
        provider._last_error = STATUS_DISABLED
        return provider
    if kind == "synthetic":
        return SyntheticEconomicEventsProvider()

    secret = getattr(config, "economic_events_api_key", None)
    api_key = secret.get_secret_value() if hasattr(secret, "get_secret_value") else str(secret or "")
    return FmpEconomicCalendarProvider(
        api_key,
        base_url=str(
            getattr(
                config,
                "economic_events_base_url",
                "https://financialmodelingprep.com/stable/economic-calendar",
            )
        ),
        timeout_seconds=float(getattr(config, "economic_events_timeout_seconds", 8.0) or 8.0),
        cache_seconds=int(getattr(config, "economic_events_cache_seconds", 900) or 900),
    )


def get_default_provider() -> EconomicEventsProvider:
    global _default_provider
    if _default_provider is None:
        _default_provider = build_events_provider()
    return _default_provider


def set_default_provider(provider: EconomicEventsProvider | None) -> None:
    global _default_provider
    _default_provider = provider


def reset_default_provider() -> None:
    global _default_provider
    _default_provider = None
