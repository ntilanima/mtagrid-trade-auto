"""Autonomous market-universe scanner: scoring, filtering, ranking, selection.

All data here is deterministic, so the assertions pin the scanner's own logic —
never a broker's mood.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from app.market_universe import (
    MarketUniverseScanner,
    UniverseConfig,
    asset_class_for,
    compute_metrics,
)

PRICE = {"EURUSD": 1.1, "GBPUSD": 1.3, "USDJPY": 150.0, "XAUUSD": 2400.0}
PIP = {"EURUSD": 0.0001, "GBPUSD": 0.0001, "USDJPY": 0.01, "XAUUSD": 0.1}


class Quote:
    def __init__(self, bid: float, ask: float) -> None:
        self.bid = bid
        self.ask = ask


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


def fresh_rows(symbol: str, count: int = 120, *, end: datetime | None = None) -> list[dict]:
    """A clean hourly series ending near now (so it is not stale)."""

    end = end or _now()
    start = end - timedelta(hours=count - 1)
    base = PRICE.get(symbol, 1.0)
    rows = []
    for i in range(count):
        close = base * (1 + 0.001 * math.sin(i / 5.0) + 0.0002 * i)
        rows.append(
            {
                "timestamp": start + timedelta(hours=i),
                "open": close,
                "high": close * 1.0008,
                "low": close * 0.9992,
                "close": close,
                "volume": 100 + i,
            }
        )
    return rows


class Source:
    def __init__(self, symbols, *, spreads=None, open_symbols=None, rows_fn=None):
        self._symbols = list(symbols)
        self._spreads = spreads or {}
        self._open = open_symbols or []
        self._rows_fn = rows_fn or (lambda symbol: fresh_rows(symbol))

    def available_symbols(self):
        return list(self._symbols)

    def quote(self, symbol):
        spread = self._spreads.get(symbol, 1.0)
        price = PRICE.get(symbol, 1.0)
        pip = PIP.get(symbol, 0.0001)
        return Quote(price, price + spread * pip)

    def candles(self, symbol, timeframe, limit):
        return self._rows_fn(symbol)

    def open_symbols(self):
        return list(self._open)


def _scanner(**overrides) -> MarketUniverseScanner:
    values = dict(mode="automatic", max_monitored=8, max_spread_pips=3.0)
    values.update(overrides)
    return MarketUniverseScanner(UniverseConfig(**values))


def test_asset_class_mapping():
    assert asset_class_for("EURUSD") == "fx"
    assert asset_class_for("XAUUSD") == "metal"
    assert asset_class_for("BTCUSD") == "unknown"


def test_compute_metrics_reads_clean_data():
    metrics = compute_metrics(fresh_rows("EURUSD"), "H1", now=_now())
    assert metrics["data_ok"] is True
    assert metrics["atr_pct"] is not None and metrics["atr_pct"] > 0
    assert metrics["activity"] is not None and metrics["activity"] > 0
    assert metrics["reasons"] == []


def test_compute_metrics_flags_insufficient_and_stale():
    assert compute_metrics([], "H1", now=_now())["data_ok"] is False
    old = _now() - timedelta(days=5)
    metrics = compute_metrics(fresh_rows("EURUSD", end=old), "H1", now=_now())
    assert metrics["data_ok"] is False
    assert any("DATA_STALE" in reason for reason in metrics["reasons"])


def test_automatic_discovers_supported_and_drops_unknown():
    report = _scanner().scan(Source(["EURUSD", "GBPUSD", "XAUUSD", "BTCUSD"]), now=_now())
    symbols = {c.symbol for c in report.candidates}
    assert "BTCUSD" not in symbols  # unsupported -> never "available"
    assert symbols == {"EURUSD", "GBPUSD", "XAUUSD"}


def test_automatic_blocks_wide_spread():
    report = _scanner().scan(
        Source(["EURUSD", "GBPUSD"], spreads={"GBPUSD": 9.0}), now=_now()
    )
    by = {c.symbol: c for c in report.candidates}
    assert by["EURUSD"].eligible is True
    assert by["GBPUSD"].eligible is False
    assert by["GBPUSD"].blocked is True
    assert any("SPREAD_TOO_WIDE" in r for r in by["GBPUSD"].reasons)


def test_automatic_excludes_asset_class():
    report = _scanner(asset_classes=("fx",)).scan(Source(["EURUSD", "XAUUSD"]), now=_now())
    by = {c.symbol: c for c in report.candidates}
    assert by["EURUSD"].eligible is True
    assert by["XAUUSD"].blocked is True
    assert any("ASSET_CLASS_EXCLUDED" in r for r in by["XAUUSD"].reasons)


def test_excluded_and_preferred_are_honoured():
    report = _scanner(excluded=("GBPUSD",), preferred=("USDJPY",)).scan(
        Source(["EURUSD", "GBPUSD", "USDJPY"]), now=_now()
    )
    by = {c.symbol: c for c in report.candidates}
    assert by["GBPUSD"].blocked is True and "EXCLUDED" in by["GBPUSD"].reasons
    assert by["USDJPY"].score >= by["EURUSD"].score


def test_min_suitability_score_filters():
    report = _scanner(min_score=0.99).scan(Source(["EURUSD", "XAUUSD"]), now=_now())
    assert all(not c.eligible for c in report.candidates)


def test_missing_data_blocks_an_instrument():
    report = _scanner().scan(
        Source(
            ["EURUSD", "GBPUSD"],
            rows_fn=lambda symbol: [] if symbol == "GBPUSD" else fresh_rows(symbol),
        ),
        now=_now(),
    )
    by = {c.symbol: c for c in report.candidates}
    assert by["GBPUSD"].blocked is True
    assert any("DATA_INSUFFICIENT" in r for r in by["GBPUSD"].reasons)


def test_session_closed_blocks():
    scanner = MarketUniverseScanner(
        UniverseConfig(mode="automatic"), session_check=lambda: (False, "weekend")
    )
    (candidate,) = scanner.scan(Source(["EURUSD"]), now=_now()).candidates
    assert candidate.blocked is True
    assert any("SESSION_CLOSED" in r for r in candidate.reasons)


def test_ranking_and_report_states():
    report = _scanner().scan(
        Source(["EURUSD", "USDJPY", "XAUUSD"], open_symbols=["XAUUSD"]), now=_now()
    )
    data = report.to_dict()
    eligible = [c for c in report.candidates if c.eligible]
    assert sorted(c.rank for c in eligible) == list(range(1, len(eligible) + 1))
    ordered = sorted(eligible, key=lambda c: c.rank)
    scores = [c.score for c in ordered]
    assert scores == sorted(scores, reverse=True)
    assert "XAUUSD" in data["active_positions"]
    assert set(data["counts"]) >= {"available", "eligible", "blocked", "active_position"}


def test_manual_mode_reports_only_selected():
    report = MarketUniverseScanner(UniverseConfig(mode="manual")).scan(
        Source(["EURUSD", "XAUUSD"]), now=_now()
    )
    assert {c.symbol for c in report.candidates} == {"EURUSD", "XAUUSD"}


def test_select_respects_max_monitored_and_active_positions():
    report = _scanner().scan(Source(["EURUSD", "USDJPY", "XAUUSD"]), now=_now())
    scanner = MarketUniverseScanner(UniverseConfig(mode="automatic", max_monitored=2))
    assert len(scanner.select(report, max_monitored=2)) == 2

    # An active-position symbol is always monitored, even if it would be blocked.
    blocked_report = _scanner(max_spread_pips=0.5).scan(
        Source(["EURUSD", "GBPUSD"], open_symbols=["GBPUSD"]), now=_now()
    )
    selected = MarketUniverseScanner(
        UniverseConfig(mode="automatic", max_monitored=1)
    ).select(blocked_report, max_monitored=1)
    assert "GBPUSD" in selected


def test_universe_config_from_values_parses_and_clamps():
    cfg = UniverseConfig.from_values(
        {
            "mode": "AUTOMATIC",
            "asset_classes": ["fx", "metals", "fx"],
            "preferred_instruments": "eurusd, xauusd",
            "excluded_instruments": ["GBPUSD"],
            "max_monitored": 5,
            "min_suitability_score": 2.0,
            "max_spread_pips": 1.5,
        }
    )
    assert cfg.automatic is True
    assert cfg.asset_classes == ("fx",)
    assert cfg.preferred == ("EURUSD", "XAUUSD")
    assert cfg.excluded == ("GBPUSD",)
    assert cfg.max_monitored == 5
    assert cfg.min_score == 1.0  # clamped 0..1
    assert cfg.max_spread_pips == 1.5


def test_universe_config_defaults_to_manual():
    assert UniverseConfig.from_values({}).automatic is False

