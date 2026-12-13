"""The durable event stream and the Live Trading Room read models."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from app.accounts import AccountService
from app.broker.models import OrderRequest, OrderSide
from app.config import settings
from app.db.database import SessionLocal
from app.db.models import LiveEventRecord
from app.live.events import (
    EVENT_TYPES,
    latest_event_at,
    publish_event,
    query_events,
)
from app.live.service import (
    LiveRoomError,
    account_snapshot,
    monitored_accounts,
)
from app.market_data.storage import upsert_candles
from app.paper.ledger import PaperLedger

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


def _paper_account(name: str = "Live room paper", capital: float = 5_000) -> dict:
    return AccountService().create_account(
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


def _store_candles(closes: list[float]) -> None:
    begin = datetime.now(UTC) - timedelta(hours=len(closes))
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
        upsert_candles(session, frame, SYMBOL, TIMEFRAME, source="ctrader")
        session.commit()


def test_an_event_is_persisted_with_a_cursor_and_scrubbed_detail(clean_db):
    account = _paper_account()
    cursor = publish_event(
        "ORDER_FILLED",
        account_id=account["id"],
        engine_id="engine-1",
        symbol=SYMBOL,
        timeframe=TIMEFRAME,
        source="EXECUTOR",
        message="filled",
        order_id="order-1",
        detail={"price": 1.1, "password": "hunter2", "token": "abc", "note": "x"},
    )

    assert isinstance(cursor, int) and cursor > 0
    with SessionLocal() as session:
        row = session.get(LiveEventRecord, cursor)
        assert row.event_type == "ORDER_FILLED"
        assert row.severity == "info"
        assert row.account_id == account["id"]
        assert row.engine_id == "engine-1"
        assert row.symbol == SYMBOL
        assert row.detail["password"] == "***REDACTED***"
        assert row.detail["token"] == "***REDACTED***"
        assert row.detail["price"] == 1.1


def test_events_are_scoped_by_account_and_cursor(clean_db):
    first = _paper_account("Stream one")
    second = _paper_account("Stream two")
    a1 = publish_event("SIGNAL_GENERATED", account_id=first["id"], symbol=SYMBOL)
    a2 = publish_event("RISK_APPROVED", account_id=first["id"], symbol=SYMBOL)
    b1 = publish_event("SIGNAL_GENERATED", account_id=second["id"], symbol=SYMBOL)

    rows = query_events(account_ids=[first["id"]], since_id=0)
    assert [row.id for row in rows] == [a1, a2]
    after = query_events(account_ids=[first["id"]], since_id=a1)
    assert [row.id for row in after] == [a2]
    assert b1 not in {row.id for row in rows}
    assert query_events(account_ids=[], since_id=0) == []


def test_events_can_be_filtered_by_type_and_symbol(clean_db):
    account = _paper_account()
    publish_event("SIGNAL_GENERATED", account_id=account["id"], symbol="EURUSD")
    publish_event("SIGNAL_REJECTED", account_id=account["id"], symbol="GBPUSD")
    publish_event("RISK_APPROVED", account_id=account["id"], symbol="EURUSD")

    generated = query_events(
        account_ids=[account["id"]], event_types=["SIGNAL_GENERATED"]
    )
    assert len(generated) == 1
    eurusd = query_events(account_ids=[account["id"]], symbol="EURUSD")
    assert {row.event_type for row in eurusd} == {"SIGNAL_GENERATED", "RISK_APPROVED"}


def test_a_room_snapshot_is_account_scoped_and_has_no_invented_data(clean_db):
    account = _paper_account(capital=6_000)
    publish_event(
        "ENGINE_STARTED",
        account_id=account["id"],
        engine_id="engine-1",
        source="ENGINE",
        message="started",
    )
    publish_event(
        "MARKET_SCAN_COMPLETED",
        account_id=account["id"],
        engine_id="engine-1",
        source="ENGINE",
        symbol=SYMBOL,
        detail={"ticks": 1, "signals": 0},
    )

    snapshot = account_snapshot(account["id"])

    assert snapshot["account"]["id"] == account["id"]
    assert snapshot["account"]["account_type"] == "PAPER"
    assert snapshot["money"]["balance"] == pytest.approx(6_000)
    assert snapshot["money"]["equity"] == pytest.approx(6_000)
    assert snapshot["counts"]["open_positions"] == 0
    assert snapshot["counts"]["monitored_instruments"] == 1
    assert snapshot["events"]
    assert snapshot["cursor"] == max(event["id"] for event in snapshot["events"])
    assert snapshot["agents"]["LOGGER"]["persisted_events"] >= 2
    assert snapshot["status"]["engine"]["desired_state"] in ("NOT_SET", "STOPPED")
    assert snapshot["status"]["execution"]["mode"] == "paper"
    assert snapshot["status"]["execution"]["available"] is True
    assert snapshot["status"]["market_data"]["connectivity"] in (
        "stored_historical",
        "unavailable",
    )
    assert snapshot["status"]["market_data"]["threshold_minutes"]["EURUSD"] == 60
    assert snapshot["execution_tape"] == []
    assert snapshot["positions"] == []
    # A symbol with no stored candle is reported unavailable, not priced.
    monitor = snapshot["market_monitor"][0]
    assert monitor["symbol"] == SYMBOL
    assert monitor["price"] is None
    assert monitor["data_source"] == "unavailable"


def test_the_market_monitor_uses_stored_candles_and_marks_them(clean_db):
    account = _paper_account()
    _store_candles([1.1000] * 6)
    snapshot = account_snapshot(account["id"])

    monitor = snapshot["market_monitor"][0]
    assert monitor["price"] == pytest.approx(1.1000)
    assert monitor["bid"] < monitor["price"] < monitor["ask"]
    assert monitor["data_source"] == "ctrader"
    assert monitor["data_class"] == "historical"
    assert monitor["source_timestamp"]
    assert monitor["bar_close_at"]
    assert monitor["received_at"]
    assert monitor["freshness_threshold_minutes"] == 60
    #: The source is a stored candle, so its price basis is a close ± spread,
    #: never a live quote.
    assert "last closed bar" in monitor["price_basis"]
    assert monitor["spread_pips"] == pytest.approx(settings.backtest_spread_pips)


def test_a_paper_position_appears_with_price_risk_and_holding_time(clean_db):
    account = _paper_account()
    _store_candles([1.1000] * 6)
    with SessionLocal() as session:
        ledger = PaperLedger(session, account, settings)
        ledger.open_from(
            OrderRequest(
                client_order_id="live-position",
                signal_id="live-signal",
                symbol=SYMBOL,
                side=OrderSide.BUY,
                volume=0.1,
                stop_price=1.0950,
                target_price=1.1100,
                reference_price=1.1000,
            ),
            timeframe=TIMEFRAME,
            strategy="ema_trend_rsi_adx",
            risk_amount=50.0,
            bar_time=datetime.now(UTC) - timedelta(hours=1),
            entry_price=1.1000,
        )

    snapshot = account_snapshot(account["id"])
    assert len(snapshot["positions"]) == 1
    position = snapshot["positions"][0]
    assert position["symbol"] == SYMBOL
    assert position["strategy"] == "ema_trend_rsi_adx"
    assert position["current_price"] == pytest.approx(1.1000)
    assert position["current_risk"] == pytest.approx(50.0, abs=0.01)
    assert position["holding_seconds"] >= 0
    assert snapshot["counts"]["open_positions"] == 1
    assert snapshot["performance"]["total_trades"] == 0


def test_only_paper_and_demo_accounts_are_offered(clean_db):
    paper = _paper_account()
    live = AccountService().create_account(
        {
            "name": "Live not monitored",
            "broker": "mt5",
            "environment": "live",
            "execution_mode": "disabled",
            "currency": "USD",
        }
    )
    ids = {row["id"] for row in monitored_accounts()}
    assert paper["id"] in ids
    assert live["id"] not in ids
    with pytest.raises(LiveRoomError) as refused:
        account_snapshot(live["id"])
    assert refused.value.code == "ACCOUNT_NOT_MONITORED"


def test_a_missing_account_is_refused(clean_db):
    with pytest.raises(LiveRoomError) as refused:
        account_snapshot("does-not-exist")
    assert refused.value.code == "ACCOUNT_NOT_FOUND"


def test_agent_events_are_associated_with_the_selected_account_and_role(clean_db):
    first = _paper_account("Agent A")
    second = _paper_account("Agent B")
    publish_event(
        "ANALYST_APPROVED",
        account_id=first["id"],
        engine_id="engine-a",
        source="ANALYST",
        plan_id="cycle-a",
        signal_id="signal-a",
        detail={"output": {"entry_price": 1.1}, "run": {"code": "OK"}},
    )
    publish_event(
        "RISK_APPROVED",
        account_id=first["id"],
        engine_id="engine-a",
        source="ENGINE",
        plan_id="cycle-a",
        signal_id="signal-a",
        detail={"decision": {"approved": True}},
    )

    snapshot = account_snapshot(first["id"])
    assert snapshot["agents"]["ANALYST"]["last_event"]["event_type"] == "ANALYST_APPROVED"
    assert snapshot["agents"]["RISK"]["last_event"]["event_type"] == "RISK_APPROVED"
    assert snapshot["agents"]["RISK"]["engine_id"] == "engine-a"
    other = account_snapshot(second["id"])
    assert other["agents"]["ANALYST"]["last_event"] is None
    assert other["agents"]["RISK"]["last_event"] is None


def test_a_paper_account_with_no_positions_reports_zero_exposure(clean_db):
    account = _paper_account()
    snapshot = account_snapshot(account["id"])
    assert snapshot["performance"]["exposure"] == 0.0
    assert snapshot["performance"]["metric_states"]["exposure"] == "measured"
    assert snapshot["money"]["metric_states"]["free_margin"] == "measured"


def test_a_healthy_engine_with_no_opportunity_reads_as_waiting():
    from app.live.service import _autonomous_state

    assert (
        _autonomous_state(
            {"desired_state": "RUNNING", "state": "RUNNING", "live": True}, 0, []
        )
        == "AUTONOMOUS — WAITING"
    )
    assert (
        _autonomous_state(
            {"desired_state": "RUNNING", "state": "RUNNING", "live": True}, 1, []
        )
        == "AUTONOMOUS — ACTIVE"
    )
    assert (
        _autonomous_state(
            {"desired_state": "STOPPED", "state": "STOPPED", "live": False}, 0, []
        )
        == "DISABLED"
    )


def test_the_event_catalogue_contains_every_required_lifecycle_type():
    required = {
        "MARKET_SCAN_STARTED",
        "MARKET_SCAN_COMPLETED",
        "MARKET_CONDITION_DETECTED",
        "STRATEGY_SELECTED",
        "SIGNAL_GENERATED",
        "SIGNAL_REJECTED",
        "ANALYST_APPROVED",
        "SKEPTIC_VETOED",
        "RISK_APPROVED",
        "RISK_REJECTED",
        "ORDER_SUBMITTED",
        "ORDER_ACCEPTED",
        "ORDER_FILLED",
        "ORDER_REJECTED",
        "POSITION_OPENED",
        "POSITION_UPDATED",
        "STOP_LOSS_UPDATED",
        "TAKE_PROFIT_UPDATED",
        "POSITION_PARTIALLY_CLOSED",
        "POSITION_CLOSED",
        "ENGINE_STARTED",
        "ENGINE_STOPPED",
        "ENGINE_RECOVERED",
        "BROKER_DISCONNECTED",
        "BROKER_RECONNECTED",
        "MARKET_DATA_STALE",
    }
    assert required <= set(EVENT_TYPES)
    assert latest_event_at(account_ids=[]) is None

