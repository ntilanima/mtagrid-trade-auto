"""Paper-versus-broker comparison for validating demo execution."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.db.models import PaperAccount, PaperPosition, PaperTrade
from app.execution.validation import compare_paper_and_broker

BAR = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = factory()
    yield db
    db.close()


def _account(session, balance: float = 10_000.0) -> PaperAccount:
    account = PaperAccount(
        currency="USD",
        starting_balance=balance,
        balance=balance,
        label="PAPER",
    )
    session.add(account)
    session.commit()
    return account


def _position(session, account, **overrides) -> PaperPosition:
    values = dict(
        account_id=account.id,
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        lots=0.10,
        entry_price=1.10000,
        stop_price=1.09500,
        target_price=1.10900,
        risk_amount=50.0,
        bar_time=BAR,
        opened_at=BAR,
        status="OPEN",
        label="PAPER",
    )
    values.update(overrides)
    position = PaperPosition(**values)
    session.add(position)
    session.commit()
    return position


class BrokerPosition:
    def __init__(self, **kwargs):
        self.symbol = kwargs["symbol"]
        self.side = kwargs["side"]
        self.volume = kwargs["volume"]
        self.entry_price = kwargs["entry_price"]


class TestCompare:
    def test_identical_positions_are_consistent(self, session):
        account = _account(session)
        _position(session, account)

        broker = [
            BrokerPosition(symbol="EURUSD", side="BUY", volume=0.10, entry_price=1.10000)
        ]

        result = compare_paper_and_broker(session, broker_positions=broker)

        assert result["available"] is True
        assert result["consistent"] is True
        assert result["diff"]["matched_positions"] == 1
        assert result["diff"]["paper_only"] == []
        assert result["diff"]["broker_only"] == []
        assert result["diff"]["volume_mismatch"] == []
        assert result["diff"]["entry_mismatch"] == []

    def test_a_paper_only_position_is_flagged(self, session):
        account = _account(session)
        _position(session, account)

        result = compare_paper_and_broker(session, broker_positions=[])

        assert result["consistent"] is False
        assert result["diff"]["paper_only"] == [
            {"symbol": "EURUSD", "side": "BUY", "volume": 0.1, "entry_price": 1.1}
        ]
        assert result["diff"]["matched_positions"] == 0

    def test_a_broker_only_position_is_flagged(self, session):
        _account(session)

        broker = [
            BrokerPosition(symbol="GBPUSD", side="SELL", volume=0.20, entry_price=1.25000)
        ]

        result = compare_paper_and_broker(session, broker_positions=broker)

        assert result["consistent"] is False
        assert result["diff"]["broker_only"] == [
            {"symbol": "GBPUSD", "side": "SELL", "volume": 0.2, "entry_price": 1.25}
        ]

    def test_a_volume_mismatch_is_not_a_match(self, session):
        account = _account(session)
        _position(session, account, lots=0.10)

        broker = [
            BrokerPosition(symbol="EURUSD", side="BUY", volume=0.20, entry_price=1.10000)
        ]

        result = compare_paper_and_broker(session, broker_positions=broker)

        assert result["consistent"] is False
        assert result["diff"]["matched_positions"] == 0
        assert result["diff"]["volume_mismatch"] == [
            {
                "symbol": "EURUSD",
                "side": "BUY",
                "paper_volume": 0.1,
                "broker_volume": 0.2,
            }
        ]

    def test_an_entry_mismatch_is_not_a_match(self, session):
        account = _account(session)
        _position(session, account, entry_price=1.10000)

        broker = [
            BrokerPosition(symbol="EURUSD", side="BUY", volume=0.10, entry_price=1.10200)
        ]

        result = compare_paper_and_broker(session, broker_positions=broker)

        assert result["consistent"] is False
        assert result["diff"]["entry_mismatch"] == [
            {
                "symbol": "EURUSD",
                "side": "BUY",
                "paper_entry": 1.1,
                "broker_entry": 1.102,
            }
        ]

    def test_realised_pnl_diff_is_reported(self, session):
        account = _account(session)

        result = compare_paper_and_broker(
            session, broker_positions=[], broker_daily={"realised_pnl": -40.0}
        )

        assert result["paper"]["realised_pnl_today"] == pytest.approx(0.0)
        assert result["broker"]["realised_pnl_today"] == pytest.approx(-40.0)
        assert result["diff"]["realised_pnl_diff"] == pytest.approx(40.0)

    def test_trade_counts_are_compared(self, session):
        account = _account(session)

        result = compare_paper_and_broker(
            session, broker_positions=[], broker_trades_today=3
        )

        assert result["paper"]["trades_today"] == 0
        assert result["broker"]["trades_today"] == 3
        assert result["diff"]["trades_today_diff"] == -3

    def test_missing_paper_tables_are_not_a_crash(self, session, monkeypatch):
        # Simulate a session whose paper tables are unreachable.
        def broken(*args, **kwargs):
            raise RuntimeError("no paper tables")

        monkeypatch.setattr(
            "app.execution.validation.PaperTradingService.get_account", broken
        )
        result = compare_paper_and_broker(session, broker_positions=[])
        assert result["available"] is False
        assert "reason" in result


def test_a_sandbox_ledger_is_reported_as_a_separate_book(session):
    _account(session)

    result = compare_paper_and_broker(session, broker_positions=[])

    assert result["comparable"] is False
    assert result["basis"] == "independent_ledgers"
