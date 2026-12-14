"""Regression tests for the lifecycle faults found in the Live Trading Room."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from test_engine_worker import FakeAdapter, FakeStrategy, _engine, _worker

from app.accounts import AccountService
from app.config import settings
from app.db.database import SessionLocal
from app.execution.account_engine import AccountExecutionEngine
from app.execution.control import InMemoryExecutionControl
from app.execution.signals import expiry_for
from app.execution.state import InMemoryExecutionStore
from app.market_clock import effective_now
from app.market_data.storage import upsert_candles
from app.paper.adapter import PaperExecutionAdapter
from app.risk.gate import RiskContext
from app.strategies.base import TradeSignal

SYMBOL = "EURUSD"


def test_a_signal_stays_valid_for_the_bar_after_it_closed():
    bar_open = datetime(2026, 12, 11, 19, 0, tzinfo=UTC)
    expires = expiry_for(bar_open, "H1")
    assert expires == datetime(2026, 12, 11, 21, 0, tzinfo=UTC)
    # The bar closed at 20:00; processing a few seconds later must not be
    # immediately "expired", which was the old bug.
    assert (
        datetime(2026, 12, 11, 20, 0, 5, tzinfo=UTC)
        < expires
    )
    signal = TradeSignal(
        strategy="test",
        symbol=SYMBOL,
        timeframe="H1",
        direction="BUY",
        bar_time=bar_open,
        entry_price=1.1,
        stop_price=1.095,
        target_price=1.11,
        atr=0.001,
        rsi=55,
        adx=30,
        expires_at=expires,
    )
    assert signal.expired(datetime(2026, 12, 11, 20, 30, tzinfo=UTC)) is False
    assert signal.expired(datetime(2026, 12, 11, 21, 0, tzinfo=UTC)) is True


def _paper_account(timeframes: list[str]) -> dict:
    return AccountService().create_account(
        {
            "name": "Signal repair paper",
            "broker": "paper",
            "environment": "demo",
            "currency": "USD",
            "execution_mode": "paper",
            "symbols": [SYMBOL],
            "timeframes": timeframes,
            "leverage": 30,
            "settings": {"paper_starting_balance": 5_000},
        }
    )


def _store(timeframe: str, close: float) -> None:
    import pandas as pd

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    frame = pd.DataFrame(
        {
            "timestamp": [now - timedelta(hours=1)],
            "open": [close],
            "high": [close + 0.001],
            "low": [close - 0.001],
            "close": [close],
            "volume": [100.0],
        }
    )
    with SessionLocal() as session:
        upsert_candles(session, frame, SYMBOL, timeframe, source="ctrader")
        session.commit()


def test_a_paper_quote_uses_the_signal_timeframe_not_the_first_account_timeframe(clean_db):
    account = _paper_account(["M1", "H1"])
    _store("M1", 1.08)
    _store("H1", 1.10)
    adapter = PaperExecutionAdapter(account, config=settings)
    adapter.attach_order_context(timeframe="H1", strategy="test")
    quote = adapter.quote(SYMBOL)
    assert quote.mid == pytest.approx(1.10, abs=1e-4)


def test_slippage_is_not_measured_against_another_timeframe(clean_db):
    account = _paper_account(["M1", "H1"])
    _store("M1", 1.08)
    _store("H1", 1.10)
    adapter = PaperExecutionAdapter(account, config=settings)
    engine = AccountExecutionEngine(
        adapter,
        account["id"],
        store=InMemoryExecutionStore(),
        control=InMemoryExecutionControl(),
        config=settings,
    )
    signal = TradeSignal(
        strategy="test",
        symbol=SYMBOL,
        timeframe="H1",
        direction="BUY",
        bar_time=datetime.now(UTC) - timedelta(hours=1),
        entry_price=1.10,
        stop_price=1.095,
        target_price=1.11,
        atr=0.001,
        rsi=55,
        adx=30,
    )
    decision = engine.decide(
        signal,
        RiskContext(
            equity=5_000,
            starting_balance=5_000,
            open_positions=0,
            open_risk_amount=0,
            day_realized_pnl=0,
            spread_pips=1.0,
        ),
    )
    assert decision.checks.get("SLIPPAGE") is True, decision.codes


def test_the_worker_refuses_a_stale_bar_before_any_signal(clean_db):
    #: Anchor to market time: on a weekend the clock stops at the Friday close,
    #: and bars dated after it would be impossible data rather than stale data.
    old = effective_now(datetime.now(UTC)) - timedelta(hours=4)

    def old_rows(symbol, timeframe, limit):
        return [
            {
                "timestamp": old - timedelta(hours=11 - index),
                "open": 1.1,
                "high": 1.101,
                "low": 1.099,
                "close": 1.1,
                "volume": 100,
            }
            for index in range(12)
        ]

    bundle = _engine(mode="demo")
    worker = _worker(
        bundle,
        strategy=FakeStrategy(),
        adapter=FakeAdapter(),
        market_data=old_rows,
    )
    result = worker.tick()
    assert result["signals"] == 0
    assert any("DATA_STALE" in note for note in result["notes"])
