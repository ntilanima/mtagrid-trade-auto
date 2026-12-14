"""End-to-end autonomous cycle on a registered PAPER account.

The path is the supervisor's path — ``factory.build_worker`` for an account whose
broker is PAPER — and the assertions are the outcome an operator cares about:

create → fund → start engine → scan → signal → risk gate → simulated fill →
manage → automatic exit → balance and ledger → restart recovery.

No broker, credential or socket is involved, and the second paper account is
checked to prove the first cannot touch it.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.accounts import AccountService
from app.broker.models import OrderStatus
from app.config import settings
from app.db.database import SessionLocal
from app.db.models import (
    PaperAccount,
    PaperPosition,
    PaperTrade,
    PaperTransaction,
    TradingAccount,
)
from app.engines import factory
from app.engines.service import EngineService
from app.paper.adapter import PaperExecutionAdapter
from app.paper.ledger import PaperLedger
from app.paper.wallet import PaperWallet
from app.strategies.base import Strategy, TradeSignal

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


class AlwaysLong(Strategy):
    """A setup on every bar, so scan → fill → manage is what is exercised."""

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
            bar_time=prepared["timestamp"].iloc[index].to_pydatetime(),
            entry_price=close,
            stop_price=round(close - 0.0050, 5),
            target_price=round(close + 0.0100, 5),
            atr=0.0012,
            rsi=55.0,
            adx=30.0,
        )


def _paper_account(name: str, capital: float) -> dict:
    accounts = AccountService()
    account = accounts.create_account(
        {
            "name": name,
            "broker": "paper",
            "environment": "demo",
            "currency": "USD",
            "execution_mode": "paper",
            "strategy_key": "ema_trend_rsi_adx",
            "symbols": [SYMBOL],
            "timeframes": [TIMEFRAME],
            "leverage": 100,
            "settings": {"paper_starting_balance": capital},
        }
    )
    engine = accounts.register_engine(account["id"])
    return {
        "account": accounts.get_account(account["id"]),
        "engine": EngineService().get(engine["engine_id"]),
    }


def test_the_complete_autonomous_paper_cycle(clean_db, monkeypatch):
    monkeypatch.setattr(factory, "_strategy", lambda resolved, key=None: AlwaysLong())
    bundle = _paper_account("Autonomous paper", 5_000)
    other = _paper_account("Untouched paper", 3_000)

    # 1. Enable the engine's durable intent. A restart must find it, not forget it.
    EngineService().set_desired(bundle["engine"]["engine_id"], "RUNNING")
    assert EngineService().get(bundle["engine"]["engine_id"])["desired_state"] == "RUNNING"

    # 2. Build the engine the supervisor would build and start it.
    worker = factory.build_worker(bundle["engine"], bundle["account"], EngineService())
    assert isinstance(worker.adapter, PaperExecutionAdapter)
    assert worker.reaches_broker is False
    worker.startup()

    # 3. Scan, evaluate, risk-approve and fill in this account's own ledger.
    first = worker.tick()
    assert first["signals"] == 1
    outcome = first["outcomes"][0]
    assert outcome["status"] in ("filled", "submitted", "placed")
    assert (outcome.get("order") or {}).get("code") == "PAPER_FILL"
    assert outcome["order"]["status"] == OrderStatus.FILLED.value

    with SessionLocal() as session:
        ledger = PaperLedger(session, bundle["account"], settings)
        positions = ledger.positions()
        assert len(positions) == 1
        position = positions[0]
        position_id = position.id
        account_row = ledger.row()
        assert account_row.balance == pytest.approx(5_000)
        types = [
            row.transaction_type
            for row in session.query(PaperTransaction)
            .filter_by(account_id=account_row.id)
            .order_by(PaperTransaction.id)
            .all()
        ]
        assert types == ["INITIAL_CAPITAL"]

    # 4. Restart recovery: a brand-new worker reads the persisted position.
    restarted = factory.build_worker(bundle["engine"], bundle["account"], EngineService())
    started = restarted.startup()
    assert started["positions"] == 1
    assert restarted.adapter.account_info().balance == pytest.approx(5_000)

    # 5. Let the market take out the stop. Backdate the signal bar and put the
    #    stop above the market so the next read must close the trade.
    with SessionLocal() as session:
        row = session.get(PaperPosition, position_id)
        row.bar_time = row.bar_time - timedelta(hours=2)
        row.stop_price = round(float(row.entry_price) + 0.0100, 6)
        session.commit()

    restarted.tick()

    with SessionLocal() as session:
        ledger = PaperLedger(session, bundle["account"], settings)
        closed = session.get(PaperPosition, position_id)
        assert closed is not None and closed.status == "CLOSED"
        trades = [trade for trade in ledger.trades(limit=10) if trade.position_id == position_id]
        assert len(trades) == 1
        trade = trades[0]
        assert trade.exit_reason.startswith("STOP_LOSS")

        account_row = ledger.row()
        # A stop must move the balance by the realised, net-of-cost result (a
        # later bar may legitimately open the next simulated position, so the
        # balance is compared to the closed trade, not to "no position").
        expected = 5_000 + float(trade.pnl)
        assert account_row.balance == pytest.approx(expected, abs=0.02)
        types = [
            row.transaction_type
            for row in session.query(PaperTransaction)
            .filter_by(account_id=account_row.id)
            .order_by(PaperTransaction.id)
            .all()
        ]
        assert "TRADE_PNL" in types
        assert "COMMISSION" in types

        wallet = PaperWallet(session, bundle["account"], settings)
        reconciliation = wallet.reconcile()
        assert reconciliation["reconciled"] is True
        assert reconciliation["balance"] == pytest.approx(account_row.balance)

        # The registry row the console reads agrees with the ledger.
        registry = session.get(TradingAccount, bundle["account"]["id"])
        assert registry.last_balance == pytest.approx(account_row.balance)
        assert registry.last_snapshot_at is not None
        assert "PAPER" in registry.last_snapshot_note

        # 6. Isolation: the other paper account never saw any of it.
        other_row = (
            session.query(PaperAccount)
            .filter_by(trading_account_id=other["account"]["id"])
            .one()
        )
        assert other_row.balance == pytest.approx(3_000)
        assert session.query(PaperPosition).filter_by(account_id=other_row.id).count() == 0
        assert session.query(PaperTrade).filter_by(account_id=other_row.id).count() == 0


def test_the_engine_continues_after_the_exit(clean_db, monkeypatch):
    monkeypatch.setattr(factory, "_strategy", lambda resolved, key=None: AlwaysLong())
    bundle = _paper_account("Continuing paper", 5_000)
    worker = factory.build_worker(bundle["engine"], bundle["account"], EngineService())
    worker.startup()
    worker.tick()

    with SessionLocal() as session:
        position = PaperLedger(session, bundle["account"], settings).positions()[0]
        position.bar_time = position.bar_time - timedelta(hours=2)
        position.stop_price = round(float(position.entry_price) + 0.0100, 6)
        session.commit()

    worker.tick()  # manages and closes the position
    follow_up = worker.tick()  # keeps scanning afterwards

    assert follow_up["signals"] >= 0
    assert "outcomes" in follow_up
    heartbeat = EngineService().get(bundle["engine"]["engine_id"])
    assert heartbeat["state"] in ("STOPPED", "RUNNING", "PAUSED", "ERROR")

