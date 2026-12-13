"""One engine's tick: paper mode, gate path, containment and blocking."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

import pytest

from app.accounts import AccountService
from app.broker.base import BrokerAdapter
from app.broker.models import (
    AccountInfo,
    Environment,
    InstrumentSpec,
    OrderRequest,
    OrderResult,
    OrderSide,
    OrderStatus,
    Position,
    Quote,
)
from app.config import Settings
from app.engines.service import EngineService
from app.engines.worker import EngineWorker
from app.execution.account_engine import AccountExecutionEngine
from app.execution.control import InMemoryExecutionControl
from app.execution.state import InMemoryExecutionStore
from app.strategies.base import Strategy, TradeSignal

SYMBOL = "EURUSD"


def settings(**overrides) -> Settings:
    values = dict(_env_file=None, max_spread_pips=2.0, min_reward_risk=1.5)
    values.update(overrides)
    return Settings(**values)


def rows(count: int = 12) -> list[dict]:
    #: End at the most recent close. The worker now refuses a stale series, so a
    #: fixture pinned to 2026-01-05 would (correctly) produce no signal.
    latest = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start = latest - timedelta(hours=count)
    return [
        {
            "timestamp": start + timedelta(hours=index),
            "open": 1.1 + index * 0.0001,
            "high": 1.1005 + index * 0.0001,
            "low": 1.0995 + index * 0.0001,
            "close": 1.1 + index * 0.0001,
            "volume": 100 + index,
        }
        for index in range(count)
    ]


def signal(*, direction: str = "BUY") -> TradeSignal:
    return TradeSignal(
        strategy="fake",
        symbol=SYMBOL,
        timeframe="H1",
        direction=direction,
        bar_time=datetime.now(timezone.utc).replace(microsecond=0),
        entry_price=1.1,
        stop_price=1.095 if direction == "BUY" else 1.105,
        target_price=1.11 if direction == "BUY" else 1.09,
        atr=0.0012,
        rsi=57.0,
        adx=28.0,
    )


class FakeStrategy(Strategy):
    name = "fake"
    required_history = 5

    def __init__(self, result: TradeSignal | None = None) -> None:
        self.result = result if result is not None else signal()
        self.prepares = 0
        self.evaluations = 0

    def prepare(self, frame):
        self.prepares += 1
        return frame

    def evaluate(self, prepared, index: int = -1):
        self.evaluations += 1
        return self.result



class FakeAdapter(BrokerAdapter):
    name = "mt5"

    def __init__(self) -> None:
        self.connected = False
        self.submitted: list[OrderRequest] = []
        self.disconnects = 0
        self.position_rows: list[Position] = []
        self.history: list = []
        self.history_error: Exception | None = None

    @property
    def environment(self) -> Environment:
        return Environment.DEMO

    @property
    def is_connected(self) -> bool:
        return self.connected

    def connect(self) -> AccountInfo:
        self.connected = True
        return self.account_info()

    def disconnect(self) -> None:
        self.connected = False
        self.disconnects += 1

    def account_info(self) -> AccountInfo:
        return AccountInfo(
            broker="mt5",
            account_id="1234567",
            currency="USD",
            balance=10_000.0,
            equity=10_000.0,
            environment=Environment.DEMO,
            is_demo=True,
        )

    def instruments(self) -> dict[str, InstrumentSpec]:
        return {
            SYMBOL: InstrumentSpec(
                broker="mt5",
                symbol=SYMBOL,
                broker_symbol=SYMBOL,
                digits=5,
                pip_size=0.0001,
                contract_size=100_000.0,
                volume_min=0.01,
                volume_max=50.0,
                volume_step=0.01,
            )
        }

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        return {SYMBOL: Quote(symbol=SYMBOL, bid=1.09995, ask=1.10005)}

    def positions(self) -> list[Position]:
        return list(self.position_rows)

    def pending_orders(self) -> list:
        return []

    def trade_history(self, days: int = 7):
        if self.history_error is not None:
            raise self.history_error
        return list(self.history)

    def _submit(self, request: OrderRequest) -> OrderResult:
        self.submitted.append(request)
        return OrderResult(
            broker="mt5",
            client_order_id=request.client_order_id,
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id="9001",
            filled_volume=request.volume,
        )

    def modify_position(self, position_id, *, stop_price=None, target_price=None):
        raise NotImplementedError

    def close_position(self, position_id, volume=None):
        raise NotImplementedError

    def cancel_order(self, order_id):
        raise NotImplementedError

    def order_result(self, client_order_id):
        return None


def _engine(mode: str = "demo", name: str = "Worker account") -> dict:
    accounts = AccountService()
    account = accounts.create_account(
        {
            "name": name,
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": mode,
            "symbols": [SYMBOL],
            "timeframes": ["H1"],
        }
    )
    engine = accounts.register_engine(account["id"])
    return {"engine": EngineService().get(engine["engine_id"]), "account": account}


def _worker(
    bundle: dict,
    *,
    adapter=None,
    execution=None,
    market_data=None,
    strategy=None,
    session_check=None,
    snapshot=None,
) -> EngineWorker:
    return EngineWorker(
        engine=bundle["engine"],
        account=bundle["account"],
        strategy=strategy or FakeStrategy(),
        market_data=market_data or (lambda symbol, timeframe, limit: rows()),
        service=EngineService(),
        adapter=adapter,
        execution=execution,
        snapshot=snapshot,
        config=settings(),
        session_check=session_check,
    )


def test_a_mode_with_no_execution_path_only_records_the_signal(clean_db):
    """No adapter and no engine is the one case that records and stops.

    ``paper`` used to be that case. It is not any more: a paper account gets
    the ledger adapter and fills, so the honest example of "recorded only" is
    a worker built without an execution path at all.
    """

    bundle = _engine(mode="paper")
    worker = _worker(bundle)

    startup = worker.startup()
    result = worker.tick()

    assert startup["entries_blocked"] is False
    assert result["signals"] == 1
    assert result["outcomes"][0]["status"] == "recorded"
    assert result["outcomes"][0]["code"] == "NO_EXECUTION"
    assert result["submitted"] == 0


def test_a_paper_engine_acts_through_its_execution_engine(clean_db):
    """With an adapter and an execution engine, a paper signal is acted on.

    The adapter here is a fake, because the ledger adapter is covered by
    tests/test_paper_adapter.py; what this pins is the worker: it must not
    short-circuit a paper account before the execution path runs.
    """

    bundle = _engine(mode="paper")
    adapter = FakeAdapter()
    execution = AccountExecutionEngine(
        adapter,
        bundle["account"]["id"],
        store=InMemoryExecutionStore(),
        control=InMemoryExecutionControl(),
    )
    worker = _worker(bundle, adapter=adapter, execution=execution)
    adapter.connect()

    result = worker.tick()

    assert result["signals"] == 1
    assert result["outcomes"][0]["status"] != "recorded"
    assert result["outcomes"][0]["code"] != "NO_EXECUTION"
    record = EngineService().get(bundle["engine"]["engine_id"])
    assert record["ticks"] == 1
    assert record["last_market_data_at"]
    # The fill counted: this is the behaviour the paper account was missing.
    assert record["orders_submitted"] >= 1


def test_demo_mode_submits_through_the_gate(clean_db):
    bundle = _engine(mode="demo")
    adapter = FakeAdapter()
    execution = AccountExecutionEngine(
        adapter,
        bundle["account"]["id"],
        store=InMemoryExecutionStore(),
        control=InMemoryExecutionControl(),
        config=settings(),
    )
    worker = _worker(bundle, adapter=adapter, execution=execution)

    worker.startup()
    result = worker.tick()

    assert result["submitted"] == 1
    assert result["outcomes"][0]["status"] == "filled"
    assert len(adapter.submitted) == 1
    record = EngineService().get(bundle["engine"]["engine_id"])
    assert record["orders_submitted"] == 1
    assert record["last_execution_at"]


def test_an_unprotected_position_blocks_new_entries(clean_db):
    bundle = _engine(mode="demo")
    adapter = FakeAdapter()
    adapter.position_rows = [
        Position(
            broker="mt5",
            position_id="555",
            symbol=SYMBOL,
            side=OrderSide.BUY,
            volume=0.1,
            entry_price=1.1,
        )
    ]
    execution = AccountExecutionEngine(
        adapter,
        bundle["account"]["id"],
        store=InMemoryExecutionStore(),
        control=InMemoryExecutionControl(),
        config=settings(),
    )
    worker = _worker(bundle, adapter=adapter, execution=execution)

    startup = worker.startup()
    result = worker.tick()

    assert startup["entries_blocked"] is True
    assert "without a stop" in startup["reconcile_status"]
    assert result["outcomes"][0]["status"] == "blocked"
    assert result["outcomes"][0]["code"] == "ENTRIES_BLOCKED"
    assert adapter.submitted == []


def test_a_protected_position_allows_entries_and_reports_risk(clean_db):
    bundle = _engine(mode="demo")
    adapter = FakeAdapter()
    adapter.position_rows = [
        Position(
            broker="mt5",
            position_id="555",
            symbol=SYMBOL,
            side=OrderSide.BUY,
            volume=0.1,
            entry_price=1.1,
            stop_price=1.095,
        )
    ]
    execution = AccountExecutionEngine(
        adapter,
        bundle["account"]["id"],
        store=InMemoryExecutionStore(),
        control=InMemoryExecutionControl(),
        config=settings(),
    )
    worker = _worker(bundle, adapter=adapter, execution=execution)

    startup = worker.startup()

    assert startup["entries_blocked"] is False
    assert "risk" in startup["reconcile_status"]


def test_not_enough_history_is_a_note_not_a_signal(clean_db):
    bundle = _engine(mode="paper")
    worker = _worker(bundle, market_data=lambda s, t, l: rows(2))

    worker.startup()
    result = worker.tick()

    assert any("NOT_ENOUGH_HISTORY" in note for note in result["notes"])
    assert result["signals"] == 0


def test_a_market_data_failure_is_contained(clean_db):
    bundle = _engine(mode="paper")

    def boom(symbol, timeframe, limit):
        raise RuntimeError("provider down")

    worker = _worker(bundle, market_data=boom)
    worker.startup()
    result = worker.tick()

    assert any("DATA_ERROR" in note for note in result["notes"])
    assert result["signals"] == 0


def test_the_session_filter_blocks_entries(clean_db):
    bundle = _engine(mode="paper")
    worker = _worker(bundle, session_check=lambda: (False, "weekend"))

    worker.startup()
    result = worker.tick()

    assert result["outcomes"][0]["status"] == "blocked"
    assert result["outcomes"][0]["code"] == "SESSION"


def test_unknown_realised_pnl_blocks_a_demo_entry(clean_db):
    bundle = _engine(mode="demo")
    adapter = FakeAdapter()
    adapter.history_error = RuntimeError("history unavailable")
    execution = AccountExecutionEngine(
        adapter,
        bundle["account"]["id"],
        store=InMemoryExecutionStore(),
        control=InMemoryExecutionControl(),
        config=settings(),
    )
    worker = _worker(bundle, adapter=adapter, execution=execution)

    worker.startup()
    result = worker.tick()

    assert result["outcomes"][0]["code"] == "PNL_UNKNOWN"
    assert adapter.submitted == []


def test_no_instruments_is_reported(clean_db):
    bundle = _engine(mode="paper")
    bundle["engine"]["symbols"] = []
    worker = _worker(bundle)

    worker.startup()
    result = worker.tick()

    assert any("NO_INSTRUMENTS" in note for note in result["notes"])


def test_a_daily_loss_policy_pauses_the_engine(clean_db):
    from app.risk.account_state import AccountDailyStateService

    bundle = _engine(mode="paper")
    worker = _worker(bundle, snapshot=lambda: {"balance": 10_000.0, "equity": 10_000.0})
    worker.startup()
    state = AccountDailyStateService()
    state.record_pnl(
        bundle["account"]["id"],
        realised_pnl=-120.0,
        trades_closed=2,
        consecutive_losses=1,
    )

    result = worker.tick()

    assert result["policy_stop"] is not None
    assert result["policy_stop"]["code"] == "DAILY_LOSS_LIMIT"
    saved = state.policies(bundle["account"]["id"])
    assert "DAILY_LOSS_LIMIT" in saved


def test_a_healthy_tick_reports_no_policy(clean_db):
    bundle = _engine(mode="paper")
    worker = _worker(bundle)
    worker.startup()

    result = worker.tick()

    assert result["policy_stop"] is None


def test_the_tick_keeps_the_trading_day_up_to_date(clean_db):
    from app.risk.account_state import AccountDailyStateService

    bundle = _engine(mode="paper")
    worker = _worker(bundle, snapshot=lambda: {"balance": 10_000.0, "equity": 10_000.0})
    worker.startup()

    state = AccountDailyStateService().read(bundle["account"]["id"])
    assert state is not None
    assert state["opening_balance"] == pytest.approx(10_000.0)
    assert state["high_water_equity"] == pytest.approx(10_000.0)


def test_shutdown_closes_the_session_and_no_position(clean_db):
    bundle = _engine(mode="demo")
    adapter = FakeAdapter()
    worker = _worker(bundle, adapter=adapter)
    worker.startup()

    worker.shutdown()

    assert adapter.disconnects == 1


def test_every_tick_manages_and_reconciles_the_account_book(clean_db):
    """The engine loop, not the global scheduler, must protect and reconcile.

    A runner process has no scheduler tick.  Maintenance therefore belongs to the
    worker's own loop; this pins that both calls happen and that their result is
    written to the engine record.
    """

    bundle = _engine(mode="demo")
    adapter = FakeAdapter()

    class RecordingExecution:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def manage(self, rules=None, *, now=None):
            self.calls.append("manage")
            return []

        def reconcile(self):
            self.calls.append("reconcile")
            return {
                "open_positions": 0,
                "closed_ledger_rows": [],
                "unprotected": [],
            }

    execution = RecordingExecution()
    strategy = FakeStrategy()
    strategy.result = None
    worker = _worker(bundle, adapter=adapter, execution=execution, strategy=strategy)
    adapter.connect()

    result = worker.tick()

    assert execution.calls == ["manage", "reconcile"]
    record = EngineService().get(bundle["engine"]["engine_id"])
    assert record["reconcile_status"] == (
        "reconciled: 0 open position(s), 0 unprotected"
    )


def test_account_engine_closes_only_its_own_gone_ledger_rows(clean_db):
    """Reconciliation is account-scoped, even when two accounts share a broker."""

    from datetime import datetime, timedelta, timezone

    from app.execution.state import LedgerEntry

    bundle = _engine(mode="demo")
    adapter = FakeAdapter()
    store = InMemoryExecutionStore()
    engine = AccountExecutionEngine(
        adapter,
        bundle["account"]["id"],
        store=store,
        control=InMemoryExecutionControl(),
    )
    adapter.connect()
    now = datetime.now(timezone.utc)

    def reserve(client_order_id: str, account_id: str) -> None:
        store.reserve(
            LedgerEntry(
                client_order_id=client_order_id,
                broker="mt5",
                account_id=account_id,
                symbol=SYMBOL,
                status="submitted",
                broker_order_id="9001",
                created_at=now,
                updated_at=now,
            )
        )

    reserve("mine", bundle["account"]["id"])
    reserve("theirs", "another-account")

    closed = engine.reconcile_positions()

    assert closed == ["mine"]
    assert store.get("mt5", "mine").status == "closed"
    assert store.get("mt5", "theirs").status == "submitted"
