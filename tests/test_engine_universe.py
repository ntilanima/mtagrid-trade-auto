"""Engine integration: MANUAL keeps the configured symbols; AUTOMATIC selects.

The scanner logic is pinned in ``test_market_universe``; here we pin that the
*worker* uses it only in AUTOMATIC mode, throttles re-scans, and fails safe.
"""

from __future__ import annotations

from test_engine_worker import FakeStrategy, _engine, settings
from test_market_universe import _now, Source

from app.engines.service import EngineService
from app.engines.worker import EngineWorker
from app.market_universe import MarketUniverseScanner, UniverseConfig


def _worker(bundle, *, scanner, source, symbols=None, market_data=None):
    worker = EngineWorker(
        engine=bundle["engine"],
        account=bundle["account"],
        strategy=FakeStrategy(),
        market_data=market_data or (lambda symbol, timeframe, limit: []),
        service=EngineService(),
        config=settings(),
        universe=scanner,
        universe_source=source,
    )
    if symbols is not None:
        worker.symbols = list(symbols)
    return worker


def test_manual_mode_uses_the_configured_symbols(clean_db):
    bundle = _engine(mode="paper")
    scanner = MarketUniverseScanner(UniverseConfig(mode="manual"))
    source = Source(["EURUSD", "USDJPY", "XAUUSD"])
    worker = _worker(bundle, scanner=scanner, source=source, symbols=["EURUSD", "GBPUSD"])

    assert worker._active_symbols() == ["EURUSD", "GBPUSD"]
    # No scan is performed in manual mode.
    assert worker.last_universe_report is None


def test_automatic_mode_selects_ranked_instruments(clean_db):
    bundle = _engine(mode="paper")
    scanner = MarketUniverseScanner(
        UniverseConfig(mode="automatic", max_monitored=2, max_spread_pips=3.0)
    )
    source = Source(["EURUSD", "GBPUSD", "USDJPY"], spreads={"GBPUSD": 9.0})
    worker = _worker(bundle, scanner=scanner, source=source)

    selected = worker._active_symbols()

    assert len(selected) == 2
    assert "GBPUSD" not in selected  # blocked by spread
    assert worker.last_universe_report is not None
    assert worker.last_universe_report.to_dict()["counts"]["blocked"] == 1


def test_reassess_is_throttled(clean_db):
    counter = {"scans": 0}

    class CountingScanner(MarketUniverseScanner):
        def scan(self, *args, **kwargs):
            counter["scans"] += 1
            return super().scan(*args, **kwargs)

    bundle = _engine(mode="paper")
    scanner = CountingScanner(
        UniverseConfig(mode="automatic", reassess_seconds=300, max_monitored=2)
    )
    source = Source(["EURUSD", "USDJPY"])
    worker = _worker(bundle, scanner=scanner, source=source)

    worker._active_symbols()
    worker._active_symbols()

    assert counter["scans"] == 1  # the second call is served from cache


def test_scan_failure_falls_back_to_configured_symbols(clean_db):
    class BoomScanner(MarketUniverseScanner):
        def scan(self, *args, **kwargs):
            raise RuntimeError("universe feed down")

    bundle = _engine(mode="paper")
    scanner = BoomScanner(UniverseConfig(mode="automatic"))
    worker = _worker(bundle, scanner=scanner, source=Source(["EURUSD"]), symbols=["EURUSD"])

    assert worker._active_symbols() == ["EURUSD"]


def test_no_eligible_instrument_selects_nothing(clean_db):
    bundle = _engine(mode="paper")
    scanner = MarketUniverseScanner(UniverseConfig(mode="automatic", max_monitored=8))
    # A source with no candle data -> every instrument is blocked -> nothing to do.
    source = Source(["EURUSD", "USDJPY"], rows_fn=lambda symbol: [])
    worker = _worker(bundle, scanner=scanner, source=source)

    assert worker._active_symbols() == []
    assert worker.last_universe_report.to_dict()["counts"]["eligible"] == 0


def test_active_position_symbol_is_always_monitored(clean_db):
    bundle = _engine(mode="paper")
    # XAUUSD is blocked by a wide spread, but it holds an open position.
    scanner = MarketUniverseScanner(
        UniverseConfig(mode="automatic", max_monitored=1, max_spread_pips=0.5)
    )
    source = Source(
        ["EURUSD", "XAUUSD"],
        spreads={"XAUUSD": 9.0},
        open_symbols=["XAUUSD"],
    )
    worker = _worker(bundle, scanner=scanner, source=source)

    selected = worker._active_symbols()

    assert "XAUUSD" in selected  # managed because a position is open
