"""A paper account behaves like a demo account, backed by its own ledger.

These tests pin the two halves of that sentence:

* **its own** — one row per trading account, money that cannot be shared with the
  sandbox or with another account, and money written back to the registry row the
  console reads;
* **behaves like a demo account** — an order fills at a real quote, a stop or a
  target closes the position against stored bars, and the balance moves by the
  realised result.

Nothing here is asserted against a literal: expectations are read from the same
settings the code reads, so a deployment that changes its spread, lot grid or
starting balance keeps these tests honest.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.accounts import AccountService
from app.broker.models import OrderRequest, OrderSide
from app.config import settings
from app.db.database import SessionLocal
from app.db.models import TradingAccount
from app.market_data.storage import upsert_candles
from app.paper.ledger import LedgerError, PaperLedger
from app.paper.service import PaperTradingService

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


def _account(name: str = "Paper ledger account", **overrides) -> dict:
    payload = {
        "name": name,
        #: ``paper`` is a *mode*, not a broker: the row is a normal registration
        #: whose engine trades the ledger adapter instead of a broker session.
        "broker": "mt5",
        "environment": "demo",
        "execution_mode": "paper",
        "symbols": [SYMBOL],
        "timeframes": [TIMEFRAME],
    }
    payload.update(overrides)
    return AccountService().create_account(payload)


def _store_candles(closes: list[float], *, start: datetime | None = None) -> None:
    """Store a run of closed bars ending "now" so settlement can see them."""

    begin = start or (datetime.now(timezone.utc) - timedelta(hours=len(closes)))
    frame = pd.DataFrame(
        {
            "timestamp": [
                begin + timedelta(hours=index) for index in range(len(closes))
            ],
            "open": closes,
            "high": [close + 0.0005 for close in closes],
            "low": [close - 0.0005 for close in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
        }
    )
    with SessionLocal() as session:
        upsert_candles(session, frame, SYMBOL, TIMEFRAME, source="synthetic-test")
        session.commit()


def _request(*, side: OrderSide = OrderSide.BUY, stop: float, target: float | None):
    return OrderRequest(
        client_order_id="paper-ledger-test",
        signal_id="paper-ledger-signal",
        symbol=SYMBOL,
        side=side,
        volume=0.1,
        stop_price=stop,
        target_price=target,
        reference_price=1.1000,
    )


def _ledger(account: dict) -> PaperLedger:
    return PaperLedger(SessionLocal(), account, settings)


def test_each_account_gets_its_own_ledger_seeded_from_configuration(clean_db):
    first = _ledger(_account("First paper"))
    second = _ledger(_account("Second paper"))

    assert first.row().id != second.row().id
    # The starting balance is the deployment's, not a literal in the ledger.
    assert first.balance() == pytest.approx(float(settings.paper_starting_balance))
    assert first.row().currency == settings.account_currency
    assert first.trading_account_id != second.trading_account_id


def test_a_per_account_setting_can_size_the_ledger(clean_db):
    account = _account("Sized paper", settings={"paper_starting_balance": 1234.5})

    assert _ledger(account).balance() == pytest.approx(1234.5)


def test_the_sandbox_and_an_account_never_share_a_row(clean_db):
    account = _account()
    ledger = _ledger(account)

    with SessionLocal() as session:
        sandbox = PaperTradingService(session, settings).get_account()

    assert sandbox.trading_account_id is None
    assert ledger.row().trading_account_id == account["id"]
    assert sandbox.id != ledger.row().id



def test_a_fill_records_a_position_at_the_quoted_price(clean_db):
    _store_candles([1.1000] * 6)
    ledger = _ledger(_account("Fill paper"))
    request = _request(side=OrderSide.BUY, stop=1.0950, target=1.1100)

    bid, ask = ledger.quote(SYMBOL, TIMEFRAME)
    position = ledger.open_from(
        request,
        timeframe=TIMEFRAME,
        strategy="fake",
        risk_amount=50.0,
        bar_time=datetime.now(timezone.utc) - timedelta(hours=1),
        entry_price=ask,
    )

    assert len(ledger.positions()) == 1
    # A buy fills at the ask: the close plus half of the *configured* spread.
    half = settings.backtest_spread_pips * 0.0001 / 2.0
    assert position.entry_price == pytest.approx(1.1000 + half, abs=1e-6)
    assert position.entry_price == pytest.approx(ask, abs=1e-6)
    assert position.stop_price == pytest.approx(1.0950)
    assert position.target_price == pytest.approx(1.1100)
    assert ledger.balance() == pytest.approx(float(settings.paper_starting_balance))


def test_a_target_closes_the_trade_and_moves_the_balance(clean_db):
    account = _account("Target paper")
    bar_time = datetime.now(timezone.utc) - timedelta(hours=3)
    _store_candles([1.1000, 1.1000], start=bar_time)
    position = _ledger(account).open_from(
        _request(side=OrderSide.BUY, stop=1.0950, target=1.1100),
        timeframe=TIMEFRAME,
        strategy="fake",
        risk_amount=50.0,
        bar_time=bar_time,
        entry_price=1.1000,
    )
    starting = _ledger(account).balance()
    # A later bar takes out the target.
    _store_candles([1.1000, 1.1000, 1.1200], start=bar_time)

    closed = _ledger(account).settle()

    # The backtester's own vocabulary, so the paper ledger and a backtest
    # name the same exit the same way.
    assert closed[0].exit_reason in ("TAKE_PROFIT", "TAKE_PROFIT_GAP")
    assert closed[0].position_id == position.id
    assert closed[0].pnl > 0
    assert _ledger(account).balance() == pytest.approx(starting + closed[0].pnl)
    assert _ledger(account).positions() == []


def test_a_stop_closes_the_trade_at_a_loss(clean_db):
    account = _account("Stop paper")
    bar_time = datetime.now(timezone.utc) - timedelta(hours=3)
    _store_candles([1.1000, 1.1000], start=bar_time)
    _ledger(account).open_from(
        _request(side=OrderSide.BUY, stop=1.0950, target=1.1100),
        timeframe=TIMEFRAME,
        strategy="fake",
        risk_amount=50.0,
        bar_time=bar_time,
        entry_price=1.1000,
    )
    _store_candles([1.1000, 1.1000, 1.0900], start=bar_time)

    closed = _ledger(account).settle()

    assert closed[0].exit_reason in ("STOP_LOSS", "STOP_LOSS_GAP")
    assert closed[0].pnl < 0


def test_a_missing_candle_is_refused_rather_than_priced(clean_db):
    ledger = _ledger(_account("No data paper"))

    with pytest.raises(LedgerError) as refused:
        ledger.quote(SYMBOL, TIMEFRAME)
    assert refused.value.code == "NO_MARKET_DATA"


def test_a_partial_close_is_refused_not_approximated(clean_db):
    _store_candles([1.1000] * 6)
    account = _account("Full close paper")
    position = _ledger(account).open_from(
        _request(side=OrderSide.BUY, stop=1.0950, target=1.1100),
        timeframe=TIMEFRAME,
        strategy="fake",
        risk_amount=50.0,
        bar_time=datetime.now(timezone.utc) - timedelta(hours=1),
        entry_price=1.1000,
    )

    with pytest.raises(LedgerError) as refused:
        _ledger(account).close_position(position.id, volume=0.05)
    assert refused.value.code == "PARTIAL_CLOSE_UNSUPPORTED"

    trade = _ledger(account).close_position(position.id)
    assert trade.lots == pytest.approx(position.lots)


def test_publishing_writes_the_ledger_money_onto_the_registry_row(clean_db):
    _store_candles([1.1000] * 6)
    account = _account("Publishing paper")
    ledger = _ledger(account)
    ledger.open_from(
        _request(side=OrderSide.BUY, stop=1.0950, target=1.1100),
        timeframe=TIMEFRAME,
        strategy="fake",
        risk_amount=50.0,
        bar_time=datetime.now(timezone.utc) - timedelta(hours=1),
        entry_price=1.1000,
    )
    ledger.publish()

    with SessionLocal() as session:
        row = session.get(TradingAccount, account["id"])
        assert row.last_balance == pytest.approx(ledger.balance())
        assert row.last_snapshot_at is not None
        assert "PAPER ledger" in row.last_snapshot_note


def test_reset_restores_the_starting_balance(clean_db):
    _store_candles([1.1000] * 6)
    account = _account("Reset paper")
    ledger = _ledger(account)
    position = ledger.open_from(
        _request(side=OrderSide.BUY, stop=1.0950, target=1.1100),
        timeframe=TIMEFRAME,
        strategy="fake",
        risk_amount=50.0,
        bar_time=datetime.now(timezone.utc) - timedelta(hours=1),
        entry_price=1.1000,
    )
    ledger.record_close(position, 1.2000, "TARGET")

    summary = _ledger(account).reset()

    assert summary["balance"] == pytest.approx(float(settings.paper_starting_balance))
    assert _ledger(account).positions() == []
    assert _ledger(account).trades() == []
