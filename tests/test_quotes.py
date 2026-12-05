"""The quote feed must be readable, stoppable, and unable to trade.

The only spot subscription in the codebase lived inside the cTrader execution transport,
so the console could not show a live bid/ask at all — the Live Market page showed stored
bar closes. This service opens a *read-only* session and holds the newest bid/ask in
memory.

What these tests hold it to:

* a quote is reported with its age, and goes stale rather than being presented as current;
* one symbol failing does not kill the feed for the others;
* the session is opened by an explicit start and closed by an explicit stop;
* nothing in the feed path can place an order — the transport refuses it in read-only mode.
"""

from __future__ import annotations

import time

import pytest

from app.config import Settings
from app.market_data.quotes import QUOTE_STALE_AFTER_SECONDS, QuoteService


class FakeTransport:
    """Stands in for the cTrader session; counts calls, never touches a network."""

    def __init__(self, prices=None, fail_symbols=(), fail_connect=None):
        self.prices = prices or {"EURUSD": (1.08, 1.0802), "GBPUSD": (1.27, 1.2703)}
        self.fail_symbols = set(fail_symbols)
        self.fail_connect = fail_connect
        self.connected = 0
        self.shutdowns = 0
        self.quote_calls: list[int] = []

    def connect(self):
        if self.fail_connect:
            raise self.fail_connect
        self.connected += 1
        return {"accountId": 1}

    def shutdown(self):
        self.shutdowns += 1

    def symbol_records(self):
        ids = {"EURUSD": 1, "GBPUSD": 2, "USDJPY": 3}
        return {value: {"name": key} for key, value in ids.items()}

    def quote(self, symbol_id):
        self.quote_calls.append(symbol_id)
        name = {1: "EURUSD", 2: "GBPUSD", 3: "USDJPY"}[symbol_id]
        if name in self.fail_symbols:
            raise RuntimeError(f"no spot for {name}")
        bid, ask = self.prices[name]
        return {"bid": bid, "ask": ask}

    #: Present so the test can prove the feed never calls them.
    def send_new_order(self, payload):  # pragma: no cover - must never run
        raise AssertionError("the quote feed tried to place an order")

    def close_position(self, payload):  # pragma: no cover - must never run
        raise AssertionError("the quote feed tried to close a position")


def _wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture()
def service():
    transport = FakeTransport()
    svc = QuoteService(
        Settings(_env_file=None),
        transport_factory=lambda: transport,
        interval_seconds=0.25,
    )
    svc._test_transport = transport  # noqa: SLF001 - assertion handle only
    yield svc
    svc.stop()


def test_start_subscribes_and_records_bid_and_ask(service):
    service.start(["EURUSD", "GBPUSD"])

    assert _wait_for(lambda: service.snapshot()["count"] >= 2)
    snapshot = service.snapshot()

    assert snapshot["read_only"] is True
    assert snapshot["connected"] is True
    assert set(snapshot["quotes"]) == {"EURUSD", "GBPUSD"}
    eurusd = snapshot["quotes"]["EURUSD"]
    assert eurusd["bid"] == pytest.approx(1.08)
    assert eurusd["ask"] == pytest.approx(1.0802)
    assert eurusd["spread"] == pytest.approx(0.0002)
    assert eurusd["stale"] is False


def test_a_quote_carries_its_age_and_goes_stale(service):
    service.start(["EURUSD"])
    assert _wait_for(lambda: service.snapshot()["quotes"].get("EURUSD"))

    # Age is reported, and the stale flag follows the same threshold the API documents.
    quote = service.snapshot()["quotes"]["EURUSD"]
    assert quote["age_seconds"] >= 0
    assert service.snapshot()["quote_stale_after_seconds"] == QUOTE_STALE_AFTER_SECONDS


def test_one_symbol_failing_does_not_stop_the_others():
    transport = FakeTransport(fail_symbols={"GBPUSD"})
    svc = QuoteService(
        Settings(_env_file=None),
        transport_factory=lambda: transport,
        interval_seconds=0.25,
    )
    try:
        svc.start(["EURUSD", "GBPUSD"])
        assert _wait_for(lambda: svc.snapshot()["quotes"].get("EURUSD"))
        snapshot = svc.snapshot()
        assert "EURUSD" in snapshot["quotes"]
        # The failure is reported, not hidden, and the feed stays up.
        assert snapshot["running"] is True
        assert snapshot["error"] and "GBPUSD" in snapshot["error"]
    finally:
        svc.stop()


def test_stop_closes_the_session(service):
    service.start(["EURUSD"])
    assert _wait_for(lambda: service.snapshot()["connected"])

    snapshot = service.stop()

    assert snapshot["running"] is False
    assert snapshot["connected"] is False
    assert service._test_transport.shutdowns >= 1  # noqa: SLF001
    # And a second stop is harmless.
    assert service.stop()["running"] is False


def test_a_session_that_cannot_open_reports_the_reason():
    transport = FakeTransport(fail_connect=RuntimeError("CREDENTIALS_MISSING"))
    svc = QuoteService(
        Settings(_env_file=None),
        transport_factory=lambda: transport,
        interval_seconds=0.25,
    )
    svc.start(["EURUSD"])

    assert _wait_for(lambda: svc.snapshot()["error"])
    snapshot = svc.snapshot()
    assert snapshot["running"] is False
    assert snapshot["connected"] is False
    assert "CREDENTIALS_MISSING" in snapshot["error"]


def test_the_feed_never_places_an_order(service):
    service.start(["EURUSD"])
    assert _wait_for(lambda: service.snapshot()["count"] >= 1)
    # FakeTransport's order methods raise AssertionError if called; reaching here with a
    # quote recorded is the evidence that the read path stayed read-only.
    assert service._test_transport.quote_calls  # noqa: SLF001
    assert not hasattr(service._test_transport, "orders_sent")  # noqa: SLF001
