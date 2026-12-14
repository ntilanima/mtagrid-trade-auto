"""Events published by the real engine, execution and agent paths."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.accounts import AccountService
from app.agents.contracts import AgentContext, AgentRun, EvidenceRef
from app.config import settings
from app.db.database import SessionLocal
from app.engines import factory
from app.engines.service import EngineService
from app.intelligence.review import AgentReviewer
from app.live.events import query_events
from app.live.service import account_snapshot
from app.paper.ledger import PaperLedger
from app.strategies.base import Strategy, TradeSignal

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


class AlwaysLong(Strategy):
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


def _paper_account(name: str = "Event paper", capital: float = 5_000) -> dict:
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


def _types(account_id: str) -> list[str]:
    return [row.event_type for row in query_events(account_ids=[account_id])]


def test_the_engine_publishes_the_real_order_and_position_lifecycle(clean_db, monkeypatch):
    monkeypatch.setattr(factory, "_strategy", lambda resolved, key=None: AlwaysLong())
    bundle = _paper_account()
    worker = factory.build_worker(bundle["engine"], bundle["account"], EngineService())

    worker.startup()
    worker.tick()
    worker.tick()

    published = _types(bundle["account"]["id"])
    for event in (
        "ENGINE_STARTED",
        "MARKET_SCAN_STARTED",
        "MARKET_SCAN_COMPLETED",
        "SIGNAL_GENERATED",
        "RISK_APPROVED",
        "ORDER_SUBMITTED",
        "ORDER_ACCEPTED",
        "ORDER_FILLED",
        "POSITION_OPENED",
        "POSITION_UPDATED",
    ):
        assert event in published, f"{event} was not published: {published}"

    scan = [
        row
        for row in query_events(
            account_ids=[bundle["account"]["id"]],
            event_types=["MARKET_SCAN_COMPLETED"],
        )
    ][-1]
    assert scan.detail.get("quotes")
    assert SYMBOL in scan.detail["quotes"]

    snapshot = account_snapshot(bundle["account"]["id"])
    tape = snapshot["execution_tape"]
    assert tape, "the paper order must appear on the execution tape"
    stages = [row["event_type"] for row in tape[0]["lifecycle"]]
    required = [
        "SIGNAL_GENERATED",
        "RISK_APPROVED",
        "ORDER_PREPARED",
        "ORDER_SUBMITTED",
        "ORDER_ACCEPTED",
        "ORDER_FILLED",
        "POSITION_OPENED",
    ]
    assert set(required) <= set(stages), stages
    stamps = [row["occurred_at"] for row in tape[0]["lifecycle"]]
    assert stamps == sorted(stamps), stamps

    with SessionLocal() as session:
        ledger = PaperLedger(session, bundle["account"], settings)
        position = ledger.positions()[0]
        position_id = position.id
        # The stop move is a real management action, not a UI event.
        ledger.modify_position(position_id, stop_price=position.stop_price)

    position_events = [
        row
        for row in query_events(account_ids=[bundle["account"]["id"]])
        if row.event_type == "STOP_LOSS_UPDATED"
    ]
    assert position_events
    assert position_events[-1].position_id == str(position_id)


def test_an_automatic_exit_publishes_the_actual_reason_and_balance(clean_db, monkeypatch):
    monkeypatch.setattr(factory, "_strategy", lambda resolved, key=None: AlwaysLong())
    bundle = _paper_account()
    worker = factory.build_worker(bundle["engine"], bundle["account"], EngineService())
    worker.startup()
    worker.tick()

    with SessionLocal() as session:
        position = PaperLedger(session, bundle["account"], settings).positions()[0]
        position_id = position.id
        position.bar_time = position.bar_time - timedelta(hours=2)
        position.stop_price = round(float(position.entry_price) + 0.0100, 6)
        session.commit()

    # Reading the book settles the stop through the ledger, which publishes.
    with SessionLocal() as session:
        PaperLedger(session, bundle["account"], settings).settle()

    closed = [
        row
        for row in query_events(
            account_ids=[bundle["account"]["id"]], event_types=["POSITION_CLOSED"]
        )
        if row.position_id == str(position_id)
    ]
    assert closed
    event = closed[-1]
    assert event.detail["exit_reason"].startswith("STOP_LOSS")
    assert "pnl" in event.detail and "balance" in event.detail

    snapshot = account_snapshot(bundle["account"]["id"])
    assert snapshot["counts"]["open_positions"] == 0
    assert snapshot["performance"]["total_trades"] == 1
    assert snapshot["money"]["balance"] == pytest.approx(
        event.detail["balance"], abs=0.01
    )
    assert snapshot["closed_trades"]
    assert snapshot["execution_tape"]


def test_agent_events_carry_the_runs_own_structured_output(clean_db):
    bundle = _paper_account()
    reviewer = AgentReviewer(settings)
    context = AgentContext(
        cycle_id="cycle-live-1",
        account_id=bundle["account"]["id"],
        broker="paper",
        environment="paper",
        instrument=SYMBOL,
        timeframe=TIMEFRAME,
        evidence=(EvidenceRef(source="strategy", ref="EURUSD:H1"),),
    )
    run = AgentRun(
        agent="ANALYST",
        cycle_id="cycle-live-1",
        status="OK",
        code="PLAN_READY",
        message="a valid plan",
        output={"entry_price": 1.1, "stop_price": 1.095, "target_price": 1.11},
        evidence=(EvidenceRef(source="strategy", ref="EURUSD:H1"),),
    )

    reviewer._publish(context, run)

    rows = query_events(
        account_ids=[bundle["account"]["id"]], event_types=["ANALYST_APPROVED"]
    )
    assert rows
    row = rows[-1]
    assert row.source == "ANALYST"
    assert row.symbol == SYMBOL
    assert row.plan_id == "cycle-live-1"
    assert row.detail["output"]["entry_price"] == 1.1
    assert row.detail["run"]["code"] == "PLAN_READY"

