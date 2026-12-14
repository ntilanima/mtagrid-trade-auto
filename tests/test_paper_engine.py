"""End to end: a paper account's *engine* fills, exactly like a demo account.

The unit tests cover the ledger and the adapter. This one takes the path the
supervisor takes — ``factory.build_worker`` for a registered account whose
``execution_mode`` is ``paper`` — and asserts the outcome an operator cares
about: a signal becomes a position in that account's ledger, the account row
carries the money, and no broker adapter, credential or socket is involved.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.accounts import AccountService
from app.config import settings
from app.db.database import SessionLocal
from app.db.models import PaperAccount, PaperPosition, TradingAccount
from app.engines import factory
from app.engines.service import EngineService
from app.market_data.storage import load_candles
from app.paper.adapter import PaperExecutionAdapter
from app.paper.ledger import PaperLedger
from app.strategies.base import Strategy, TradeSignal

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


class AlwaysLong(Strategy):
    """A strategy with a setup on every bar, so the fill path is what is tested."""

    name = "always_long"
    required_history = 3

    def prepare(self, frame):
        return frame

    def evaluate(self, prepared, index: int = -1):
        close = float(prepared["close"].iloc[index])
        return TradeSignal(
            strategy=self.name,
            symbol=SYMBOL,
            timeframe=TIMEFRAME,
            direction="BUY",
            #: The signal belongs to the bar it was evaluated on, like every real
            #: strategy. A wall-clock time here gives the position no later bars.
            bar_time=prepared["timestamp"].iloc[index].to_pydatetime(),
            entry_price=close,
            stop_price=round(close - 0.0050, 5),
            target_price=round(close + 0.0100, 5),
            atr=0.0012,
            rsi=55.0,
            adx=30.0,
        )


def _paper_account() -> dict:
    accounts = AccountService()
    account = accounts.create_account(
        {
            "name": "Paper engine account",
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": "paper",
            "symbols": [SYMBOL],
            "timeframes": [TIMEFRAME],
        }
    )
    engine = accounts.register_engine(account["id"])
    return {
        "account": accounts.get_account(account["id"]),
        "engine": EngineService().get(engine["engine_id"]),
    }



def test_the_factory_builds_a_paper_engine_that_fills_its_own_ledger(clean_db, monkeypatch):
    monkeypatch.setattr(factory, "_strategy", lambda resolved, key=None: AlwaysLong())
    bundle = _paper_account()

    worker = factory.build_worker(bundle["engine"], bundle["account"], EngineService())

    assert isinstance(worker.adapter, PaperExecutionAdapter)
    assert worker.execution is not None
    assert worker.reaches_broker is False

    worker.startup()
    first = worker.tick()
    second = worker.tick()  # the same bar again: the deterministic id refuses it

    assert first["signals"] == 1
    outcome = first["outcomes"][0]
    assert outcome["status"] in ("filled", "submitted", "placed")
    assert outcome["code"] != "NO_EXECUTION"
    order = outcome["order"] or {}
    assert order.get("code") == "PAPER_FILL"
    # The same bar is never filled twice. Which guard stops it is not the point:
    # the risk gate refuses a second position on the symbol first, and the
    # ledger's deterministic client id refuses it too. Either way: no fill.
    again = second["outcomes"][0]
    assert again["status"] == "blocked"
    assert again["code"] in ("DUPLICATE_ORDER", "MAX_POSITIONS_PER_SYMBOL")
    assert again.get("order") is None

    with SessionLocal() as session:
        ledger = PaperLedger(session, bundle["account"], settings)
        positions = ledger.positions()
        assert len(positions) == 1
        position = positions[0]
        assert position.symbol == SYMBOL
        assert position.direction == "BUY"
        assert position.stop_price < position.entry_price < position.target_price
        assert position.risk_amount > 0

        # The price is a real quote: the stored close plus the configured spread.
        frame = load_candles(session, SYMBOL, TIMEFRAME, limit=1)
        close = float(frame["close"].iloc[-1])
        half = float(settings.backtest_spread_pips) * 0.0001 / 2.0
        assert position.entry_price == pytest.approx(close + half, abs=1e-4)

        row = session.get(PaperAccount, ledger.row().id)
        assert row.trading_account_id == bundle["account"]["id"]
        registry_row = session.get(TradingAccount, bundle["account"]["id"])
        assert registry_row.last_balance == pytest.approx(float(row.balance))
        assert registry_row.last_snapshot_at is not None


def test_the_engine_manages_the_position_it_opened(clean_db, monkeypatch):
    """A stop is not a number on a row: settlement closes the trade."""

    monkeypatch.setattr(factory, "_strategy", lambda resolved, key=None: AlwaysLong())
    bundle = _paper_account()
    worker = factory.build_worker(bundle["engine"], bundle["account"], EngineService())
    worker.startup()
    worker.tick()

    with SessionLocal() as session:
        ledger = PaperLedger(session, bundle["account"], settings)
        position = ledger.positions()[0]
        position_id = position.id
        # The setup is on the newest bar, so there is no *later* bar to settle
        # against yet. Backdate the signal bar to give the settler two bars, then
        # move the stop above the market: the next read must close the trade.
        #: Backdate against the bar grid, not the wall clock: a weekend has no
        #: bar after "now - 2h", so settlement would have nothing to read.
        position.bar_time = position.bar_time - timedelta(hours=2)
        ledger.session.commit()
        ledger.modify_position(
            position_id, stop_price=round(float(position.entry_price) + 0.0100, 6)
        )

    with SessionLocal() as session:
        ledger = PaperLedger(session, bundle["account"], settings)
        closed = ledger.settle()
        assert closed, "a stop through the market must close the position"
        assert closed[0].exit_reason.startswith("STOP_LOSS")
        assert ledger.positions() == []
        assert session.get(PaperPosition, position_id).status == "CLOSED"
        assert ledger.trades(limit=10)[0].note.startswith("Simulated fill")


def test_a_paper_engine_needs_no_credentials_or_broker_session(clean_db, monkeypatch):
    """The factory builds the ledger adapter with nothing but the registry row."""

    monkeypatch.setattr(factory, "_strategy", lambda resolved, key=None: AlwaysLong())
    bundle = _paper_account()
    assert bundle["account"]["credentials"]["present"] is False

    worker = factory.build_worker(bundle["engine"], bundle["account"], EngineService())

    assert worker.adapter is not None
    worker.adapter.connect()
    health = worker.adapter.health()
    assert health["simulated"] is True
    assert health["bridge_configured"] is False
    assert "no broker" in health["detail"]
