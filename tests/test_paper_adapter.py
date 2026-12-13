"""The paper adapter is a ledger, and says so — with nothing hardcoded.

Each test asks the same question the code asks: *where does this value come
from?* The answer must be the registry row, the instrument table or settings —
never a literal in the adapter. A paper account that quietly assumed a currency,
a lot grid or a starting balance would be the same class of defect as the
``123456`` account id the cTrader simulator used to stamp on fills.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.accounts import AccountService
from app.broker.errors import BrokerRejected
from app.broker.models import OrderRequest, OrderSide, OrderStatus, OrderType
from app.config import settings
from app.db.database import SessionLocal
from app.db.models import TradingAccount
from app.market_data.instruments import get_instrument
from app.market_data.storage import upsert_candles
from app.paper.adapter import PaperExecutionAdapter
from app.paper.ledger import PaperLedger

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


def _account(name: str = "Adapter paper account", **overrides) -> dict:
    payload = {
        "name": name,
        "broker": "mt5",
        "environment": "demo",
        "execution_mode": "paper",
        "symbols": [SYMBOL],
        "timeframes": [TIMEFRAME],
        "leverage": 100,
    }
    payload.update(overrides)
    return AccountService().create_account(payload)


def _store(closes: list[float]) -> None:
    begin = datetime.now(timezone.utc) - timedelta(hours=len(closes))
    frame = pd.DataFrame(
        {
            "timestamp": [begin + timedelta(hours=i) for i in range(len(closes))],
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


def _request(**overrides) -> OrderRequest:
    payload = dict(
        client_order_id="adapter-paper-1",
        signal_id="adapter-signal",
        symbol=SYMBOL,
        side=OrderSide.BUY,
        volume=0.1,
        stop_price=1.0950,
        target_price=1.1100,
        reference_price=1.1000,
    )
    payload.update(overrides)
    return OrderRequest(**payload)


def _adapter(account: dict | None = None) -> PaperExecutionAdapter:
    return PaperExecutionAdapter(account or _account(), settings)


def test_the_account_identity_comes_from_the_registry_row(clean_db):
    account = _account("Identity paper", leverage=30)
    adapter = _adapter(account)
    adapter.connect()

    info = adapter.account_info()

    assert info.account_id == account["id"]  # not a literal, not a mask
    assert info.currency == account["currency"]
    assert info.leverage == pytest.approx(30.0)
    assert info.server == "paper ledger"
    # Margin is simulated from this ledger's own book and leverage, not borrowed
    # from a broker and not a fabricated zero.
    assert info.margin_available == pytest.approx(info.equity)
    assert info.margin_used == pytest.approx(0.0)


def test_the_specs_come_from_the_instrument_table_and_settings(clean_db):
    adapter = _adapter()

    spec = adapter.instruments()[SYMBOL]
    instrument = get_instrument(SYMBOL)

    assert spec.digits == instrument.digits
    assert spec.pip_size == pytest.approx(instrument.pip_size)
    assert spec.contract_size == pytest.approx(float(settings.contract_size))
    assert spec.volume_min == pytest.approx(float(settings.min_lot_size))
    assert spec.volume_max == pytest.approx(float(settings.max_lot_size))
    assert spec.volume_step == pytest.approx(float(settings.lot_step))


def test_a_quote_is_the_stored_close_plus_half_the_configured_spread(clean_db):
    _store([1.1000] * 6)
    adapter = _adapter()

    quote = adapter.quote(SYMBOL)
    half = float(settings.backtest_spread_pips) * get_instrument(SYMBOL).pip_size / 2.0

    assert quote.bid == pytest.approx(1.1000 - half, abs=1e-6)
    assert quote.ask == pytest.approx(1.1000 + half, abs=1e-6)


def test_a_market_buy_fills_at_the_ask_and_lands_in_the_ledger(clean_db):
    _store([1.1000] * 6)
    account = _account("Fill paper")
    adapter = _adapter(account)
    adapter.connect()
    adapter.attach_order_context(
        timeframe=TIMEFRAME,
        strategy="fake",
        risk_amount=50.0,
        bar_time=datetime.now(timezone.utc) - timedelta(hours=1),
    )

    result = adapter.submit_market_order(_request())
    ledger = PaperLedger(SessionLocal(), account, settings)
    positions = ledger.positions()

    assert result.status is OrderStatus.FILLED
    assert result.accepted is True
    assert result.code == "PAPER_FILL"
    assert len(positions) == 1
    # Filled at the ask, which is above the mid — a cost, not a gift.
    assert result.average_price == pytest.approx(positions[0].entry_price)
    assert positions[0].entry_price > 1.1000
    assert positions[0].timeframe == TIMEFRAME
    assert positions[0].strategy == "fake"
    assert positions[0].risk_amount == pytest.approx(50.0)


def test_the_registry_row_reports_the_ledger_money_after_a_fill(clean_db):
    _store([1.1000] * 6)
    account = _account("Reported paper")
    adapter = _adapter(account)
    adapter.connect()
    adapter.submit_market_order(_request())

    info = adapter.refresh_account()

    with SessionLocal() as session:
        row = session.get(TradingAccount, account["id"])
        assert row.last_balance == pytest.approx(info.balance)
        assert row.last_equity == pytest.approx(info.equity)
        assert "PAPER ledger" in row.last_snapshot_note


def test_closing_through_the_adapter_records_the_realised_result(clean_db):
    _store([1.1000] * 6)
    account = _account("Close paper")
    adapter = _adapter(account)
    adapter.connect()
    opened = adapter.submit_market_order(_request())
    position_id = opened.broker_order_id

    closed = adapter.close_position(position_id)

    assert closed.status is OrderStatus.FILLED
    assert closed.code == "PAPER_CLOSE"
    assert closed.profit is not None
    assert closed.commission is not None
    assert adapter.positions() == []
    assert len(adapter.trade_history(days=1)) == 1
    assert adapter.trade_history(days=1)[0].closed is True


def test_a_partial_close_is_recorded_by_the_adapter(clean_db):
    _store([1.1000] * 6)
    adapter = _adapter()
    adapter.connect()
    opened = adapter.submit_market_order(_request())

    closed = adapter.close_position(opened.broker_order_id, volume=0.05)

    assert closed.status is OrderStatus.PARTIAL
    assert closed.code == "PAPER_PARTIAL_CLOSE"
    assert closed.filled_volume == pytest.approx(0.05)
    positions = adapter.positions()
    assert len(positions) == 1
    assert positions[0].volume == pytest.approx(0.05)


def test_a_pending_order_is_placed_on_the_ledger_book(clean_db):
    _store([1.1000] * 6)
    adapter = _adapter()
    adapter.connect()
    request = _request(
        order_type=OrderType.LIMIT,
        price=1.0990,
    )

    result = adapter.submit_pending_order(request)

    assert result.status is OrderStatus.SUBMITTED
    assert result.code == "PAPER_PENDING"
    pending = adapter.pending_orders()
    assert len(pending) == 1
    assert pending[0].price == pytest.approx(1.0990)
    assert adapter.order_result(request.client_order_id).code == "PAPER_PENDING"
    cancelled = adapter.cancel_order(pending[0].order_id)
    assert cancelled.status is OrderStatus.CANCELLED
    assert adapter.pending_orders() == []


def test_health_reports_a_ledger_and_never_a_broker(clean_db):
    adapter = _adapter()
    adapter.connect()

    health = adapter.health()

    assert health["broker"] == "paper"
    assert health["simulated"] is True
    assert health["state"] == "simulated"
    assert "paper ledger" in health["detail"]
    assert "no broker is contacted" in health["detail"]


def test_no_candle_means_no_quote_even_for_the_adapter(clean_db):
    adapter = _adapter(_account("No data adapter"))

    with pytest.raises(BrokerRejected) as refused:
        adapter.quote(SYMBOL)
    assert refused.value.code == "NO_MARKET_DATA"
