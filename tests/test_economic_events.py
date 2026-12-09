"""P1-5 — the real economic calendar, its failure modes, and its path to SCOUT.

No test here touches the network: the FMP provider accepts an injected
``httpx.Client``, and every request goes through ``httpx.MockTransport``. The two
properties that matter most:

1. **A real feed is parsed, cached and labelled.** ``source="fmp"``, UTC timestamps,
   lower-case impact, sane numeric coercion.
2. **Unavailable is not clear.** A missing key, an HTTP error or a malformed payload
   yields no events and ``available=False`` with a sanitised reason — never synthetic
   rows, and never the API key in a status or log.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.agents import Discovery, Scout
from app.agents.base import run_agent
from app.agents.contracts import Challenge, EvidenceRef
from app.config import Settings
from app.intelligence.review import AgentReviewer
from app.market_data.events import (
    FmpEconomicCalendarProvider,
    SyntheticEconomicEventsProvider,
    build_events_provider,
)

CLOCK = datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc)
API_KEY = "fmp-test-key-do-not-leak"

FIXTURE = [
    {
        "date": "2026-01-05 14:30:00",
        "country": "US",
        "event": "US Non-Farm Payrolls",
        "currency": "USD",
        "previous": "150000",
        "estimate": 180000,
        "actual": None,
        "impact": "High",
        "unit": "K",
    },
    {
        "date": "2026-01-05 15:00:00",
        "country": "EU",
        "event": "ECB Speech",
        "currency": "EUR",
        "previous": None,
        "estimate": None,
        "actual": None,
        "impact": "Medium",
        "unit": None,
    },
    {
        "date": "2026-01-06 09:00:00",
        "country": "GB",
        "event": "No currency row",
        "currency": "",
        "impact": "High",
    },
]


def provider(handler, *, key: str = API_KEY) -> FmpEconomicCalendarProvider:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return FmpEconomicCalendarProvider(
        key, client=client, clock=lambda: CLOCK, cache_seconds=900
    )


def ok_handler(requests: list[httpx.Request]):
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=FIXTURE)

    return handle


def evidence() -> tuple[EvidenceRef, ...]:
    return (EvidenceRef(source="strategy", ref="EURUSD:H1"),)


def plan() -> dict:
    return {
        "instrument": "EURUSD",
        "timeframe": "H1",
        "direction": "BUY",
        "entry_price": 1.1000,
        "stop_price": 1.0950,
        "target_price": 1.1100,
        "strategy": "fake",
        "confidence": 0.6,
        "reasons": ["pullback"],
        "invalidations": [],
        "evidence": [ref.model_dump(mode="json") for ref in evidence()],
    }


# --- parsing and caching ---------------------------------------------------
def test_a_real_feed_is_parsed_and_labelled():
    requests: list[httpx.Request] = []
    feed = provider(ok_handler(requests))

    events = feed.high_impact_within(hours=24, now=CLOCK)

    assert len(requests) == 1
    assert requests[0].headers.get("apikey") == API_KEY
    assert requests[0].url.params["from"] == "2026-01-05"
    assert len(events) == 1
    event = events[0]
    assert event.title == "US Non-Farm Payrolls"
    assert event.currency == "USD"
    assert event.impact == "high"
    assert event.source == "fmp"
    assert event.scheduled_at == datetime(2026, 1, 5, 14, 30, tzinfo=timezone.utc)
    assert event.previous == 150000.0
    assert event.forecast == 180000.0
    assert event.actual is None
    #: The row without a currency is dropped rather than guessed.
    assert all(item.currency for item in feed.events_for(impact="high"))
    assert feed.status()["available"] is True


def test_a_cached_window_does_not_refetch():
    requests: list[httpx.Request] = []
    feed = provider(ok_handler(requests))

    feed.high_impact_within(hours=24, now=CLOCK)
    feed.high_impact_within(hours=24, now=CLOCK)

    assert len(requests) == 1


def test_a_missing_key_never_fetches_and_is_not_available():
    requests: list[httpx.Request] = []
    feed = provider(ok_handler(requests), key="")

    assert feed.high_impact_within(hours=24, now=CLOCK) == []
    assert requests == []
    status = feed.status()
    assert status["available"] is False
    assert status["reason"] == "api_key_missing"


def test_an_http_error_is_sanitised_and_not_available():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"error": "premium endpoint"})

    feed = provider(handler)

    assert feed.high_impact_within(hours=24, now=CLOCK) == []
    status = feed.status()
    assert status["available"] is False
    assert status["reason"] == "http_error:402"
    assert API_KEY not in json.dumps(status)


def test_a_malformed_payload_is_not_available():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"not": "a list"})

    feed = provider(handler)

    assert feed.events_for(start=CLOCK, end=CLOCK) == []
    assert feed.status()["reason"] == "invalid_response"


def test_manual_events_survive_a_remote_fetch():
    feed = provider(ok_handler([]))
    synthetic = SyntheticEconomicEventsProvider(seed=False)
    from app.market_data.events import EconomicEvent

    feed.add_event(
        EconomicEvent(
            id="manual-1",
            title="Manual",
            currency="USD",
            impact="high",
            scheduled_at=CLOCK,
            source="test",
        )
    )

    titles = {event.title for event in feed.high_impact_within(hours=24, now=CLOCK)}
    assert "Manual" in titles
    assert synthetic.events_for() == []


# --- factory ---------------------------------------------------------------
def test_the_factory_selects_the_real_provider_and_never_the_key():
    config = Settings(
        _env_file=None, economic_events_provider="fmp", economic_events_api_key=API_KEY
    )

    feed = build_events_provider(config)

    assert feed.name == "fmp"
    assert feed.status()["available"] is False  # no fetch yet, no key leak
    assert API_KEY not in json.dumps(feed.status())


def test_the_factory_honours_synthetic_and_none():
    synthetic = build_events_provider(
        Settings(_env_file=None, economic_events_provider="synthetic")
    )
    assert synthetic.name == "synthetic"
    assert synthetic.high_impact_within(hours=72, now=datetime.now(timezone.utc))

    none = build_events_provider(
        Settings(_env_file=None, economic_events_provider="none")
    )
    assert none.high_impact_within(hours=24) == []
    assert none.status()["available"] is False
    assert none.status()["reason"] == "disabled"


# --- surfaced to SCOUT -----------------------------------------------------
def test_scout_reports_a_real_event_as_risk():
    requests: list[httpx.Request] = []
    feed = provider(ok_handler(requests))
    reviewer = AgentReviewer(
        events_provider=feed, config=Settings(_env_file=None)
    )
    ctx = reviewer.context(
        cycle_id="cycle-1",
        account_id="acc-1",
        broker="mt5",
        environment="demo",
        instrument="EURUSD",
        timeframe="H1",
        observations={"spread_pips": 1.0, "max_spread_pips": 2.0},
        proposal=plan(),
        evidence=evidence(),
        generated_at=CLOCK,
    )

    run = run_agent(Scout(events_provider=feed), ctx, output_model=Discovery)

    assert run.status == "OK", run.message
    assert "EVENT_RISK" in run.observations


def test_an_unavailable_calendar_is_surfaced_not_silently_clear():
    feed = FmpEconomicCalendarProvider("", clock=lambda: CLOCK)
    reviewer = AgentReviewer(events_provider=feed, config=Settings(_env_file=None))
    ctx = reviewer.context(
        cycle_id="cycle-1",
        account_id="acc-1",
        broker="mt5",
        environment="demo",
        instrument="EURUSD",
        timeframe="H1",
        observations={"spread_pips": 1.0, "max_spread_pips": 2.0},
        proposal=plan(),
        evidence=evidence(),
        generated_at=CLOCK,
    )

    scout_run = run_agent(Scout(events_provider=feed), ctx, output_model=Discovery)
    assert "EVENTS_UNAVAILABLE" in scout_run.observations

    #: The SKEPTIC warns that event risk is unknown; it does not pretend the calendar
    #: was checked, and it does not veto on the absence of an API key.
    from app.agents import Skeptic

    challenge = Challenge.model_validate(Skeptic().evaluate(ctx))
    assert "EVENT_DATA_UNAVAILABLE" in challenge.codes
    assert challenge.veto is False
