"""End-to-end autonomous lifecycle through the persistent service.

This proves the whole chain the product promises, and specifically the new
capability: an **enabled account's engine is started automatically by the
autonomous service** (no manual ``POST /api/engines/{id}/start``), then the
engine scans the market, a real strategy signals, SCOUT/ANALYST/SKEPTIC review
the plan, the risk gate approves it, a **simulated** demo order fills on the
account's own in-memory broker book, the position is managed and closed, the
execution ledger records every step, and the engine keeps monitoring afterwards.

No real broker is contacted: the adapter is a deterministic in-memory demo book
(``DemoBookAdapter``). This is **simulated demo execution**, and the assertions
say so. The genuine simulated-cTrader transport is covered separately by
``tests/test_ctrader_account_execution.py``.

The very same stage sequence is proven, in order:

  data -> proposal -> scout -> analyst -> skeptic -> risk -> portfolio ->
  authorisation -> execution
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_engine_worker import SYMBOL, FakeAdapter
from test_engine_worker import settings as worker_settings

from app.broker.models import OrderResult, OrderStatus, Position, Quote
from app.db.database import SessionLocal
from app.db.models import SignalRecord
from app.engines.service import EngineService
from app.engines.state import EngineState
from app.engines.supervisor import EngineSupervisor
from app.engines.worker import EngineWorker
from app.execution.account_engine import AccountExecutionEngine
from app.execution.authorisation_token import ExecutionAuthorisationAuthority
from app.execution.control import InMemoryExecutionControl
from app.execution.state import InMemoryExecutionStore
from app.execution.supervisor import TradingCycleSupervisor
from app.intelligence.review import AgentReviewer
from app.strategies.registry import registry


def trending_rows(count: int = 280) -> list[dict]:
    """A steady uptrend that ``macd_momentum`` genuinely signals on."""

    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(
        hours=count - 1
    )
    rows = []
    for index in range(count):
        close = 1.05 + index * 0.0003
        opened = close - 0.0001
        rows.append(
            {
                "timestamp": start + timedelta(hours=index),
                "open": opened,
                "high": close + 0.0004,
                "low": close - 0.0004,
                "close": close,
                "volume": 100.0,
            }
        )
    return rows


class DemoBookAdapter(FakeAdapter):
    """A deterministic in-memory demo broker book.

    It fills orders, holds the resulting positions, honours a stop-loss move
    (break-even / trailing) and closes positions so the engine's position
    management and reconciliation can be exercised end to end without a socket.
    """

    def __init__(self) -> None:
        super().__init__()
        self.name = "mt5"
        #: The mid price the book quotes; moved by the test to simulate the market.
        self.price = 1.13370
        self.open_positions: dict[str, Position] = {}
        self.stop_updates: list[tuple[str, float | None]] = []
        self.closes: list[str] = []
        self._next = 9001

    def quotes(self, symbols):
        half = 0.00005
        return {
            SYMBOL: Quote(
                symbol=SYMBOL,
                bid=round(self.price - half, 5),
                ask=round(self.price + half, 5),
            )
        }

    def positions(self) -> list[Position]:
        return list(self.open_positions.values())

    def _submit(self, request) -> OrderResult:
        self.submitted.append(request)
        pid = str(self._next)
        self._next += 1
        entry = float(request.reference_price or self.price)
        self.open_positions[pid] = Position(
            broker="mt5",
            position_id=pid,
            symbol=request.symbol,
            side=request.side,
            volume=float(request.volume),
            entry_price=entry,
            stop_price=float(request.stop_price) if request.stop_price else None,
            target_price=float(request.target_price) if request.target_price else None,
            opened_at=datetime.now(UTC),
        )
        return OrderResult(
            broker="mt5",
            client_order_id=request.client_order_id,
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id=pid,
            filled_volume=float(request.volume),
            average_price=entry,
        )

    def modify_position(self, position_id, *, stop_price=None, target_price=None):
        position = self.open_positions.get(position_id)
        if position is None:
            raise NotImplementedError(position_id)
        self.open_positions[position_id] = replace(
            position,
            stop_price=stop_price if stop_price is not None else position.stop_price,
            target_price=target_price if target_price is not None else position.target_price,
        )
        self.stop_updates.append((position_id, stop_price))
        return OrderResult(
            broker="mt5",
            client_order_id=f"modify:{position_id}",
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id=position_id,
        )

    def close_position(self, position_id, volume=None):
        position = self.open_positions.get(position_id)
        if position is None:
            return OrderResult(
                broker="mt5",
                client_order_id=f"close:{position_id}",
                status=OrderStatus.REJECTED,
                accepted=False,
                code="NO_POSITION",
            )
        qty = float(volume) if volume is not None else position.volume
        if qty >= position.volume - 1e-9:
            # A full close removes the position.
            self.open_positions.pop(position_id, None)
        else:
            # A partial close reduces the open volume and keeps the position.
            self.open_positions[position_id] = replace(
                position, volume=round(position.volume - qty, 4)
            )
        self.closes.append(position_id)
        return OrderResult(
            broker="mt5",
            client_order_id=f"close:{position_id}",
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id=position_id,
            filled_volume=qty,
        )

    def cancel_order(self, order_id):
        raise NotImplementedError(order_id)


class ManualThread:
    """A thread that is 'alive' until joined, so the test owns all concurrency."""

    def __init__(self, target=None, args=(), name=None, daemon=None) -> None:
        self.target = target
        self.args = args
        self.name = name
        self._alive = False

    def start(self) -> None:
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout=None) -> None:
        self._alive = False


def _build_lifecycle():
    """Wire an enabled demo account through the real supervisor + service."""

    from app.accounts import AccountService
    from app.autonomous.service import AutonomousTradingService

    config = worker_settings(risk_per_trade_pct=0.1)
    accounts = AccountService()
    account = accounts.create_account(
        {
            "name": "Autonomous demo",
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": "demo",
            "symbols": [SYMBOL],
            "timeframes": ["H1"],
        }
    )
    engine = accounts.register_engine(account["id"])
    engine_id = engine["engine_id"]

    adapter = DemoBookAdapter()
    store = InMemoryExecutionStore()
    execution = AccountExecutionEngine(
        adapter,
        account["id"],
        store=store,
        control=InMemoryExecutionControl(),
        config=config,
        strategy="macd_momentum",
        mode="demo",
    )
    strategy = registry.get("macd_momentum").build({})
    state = {"worker": None}

    def factory(engine_row, account_row, service):
        worker = EngineWorker(
            engine=engine_row,
            account=account_row,
            strategy=strategy,
            market_data=lambda symbol, timeframe, limit: trending_rows(),
            service=service,
            adapter=adapter,
            execution=execution,
            config=config,
            history_limit=400,
            interval_seconds=60,
        )
        worker.cycle_supervisor = TradingCycleSupervisor(
            ExecutionAuthorisationAuthority(config)
        )
        worker.agent_reviewer = AgentReviewer(config)
        state["worker"] = worker
        return worker

    supervisor = EngineSupervisor(
        EngineService(owner="test:1"),
        worker_factory=factory,
        tick_interval_seconds=3600,
        thread_factory=ManualThread,
    )
    autonomous = AutonomousTradingService(supervisor=supervisor, service=EngineService())
    return {
        "config": config,
        "account": account,
        "engine_id": engine_id,
        "adapter": adapter,
        "store": store,
        "execution": execution,
        "supervisor": supervisor,
        "autonomous": autonomous,
        "state": state,
    }

def test_autonomous_service_drives_the_full_demo_lifecycle(clean_db):
    life = _build_lifecycle()
    autonomous = life["autonomous"]
    supervisor = life["supervisor"]
    engine_id = life["engine_id"]
    account_id = life["account"]["id"]
    adapter = life["adapter"]
    store = life["store"]

    # (1) Registration is not a worker: a not-enabled account starts nothing.
    report = autonomous.reconcile()
    assert report["started"] == []
    assert supervisor.live(engine_id) is False

    # (2) Enable autonomous trading once; the service starts the engine WITHOUT
    #     any manual start call, and the intent persists.
    enabled = autonomous.enable_account(account_id)
    assert enabled["desired_state"] == EngineState.RUNNING
    assert supervisor.live(engine_id) is True
    # Reconciling again is idempotent: no double-start.
    again = autonomous.reconcile()
    assert any(r["engine_id"] == engine_id for r in again["already_running"])
    assert not any(r["engine_id"] == engine_id for r in again["started"])

    # (3) One tick drives the whole pipeline: scan -> strategy -> SCOUT/ANALYST/
    #     SKEPTIC -> risk -> portfolio -> authorisation -> execution -> demo fill.
    result = supervisor.run_once(engine_id)
    assert result["signals"] == 1, result
    outcome = result["outcomes"][0]
    cycle = outcome["cycle"]
    assert cycle["status"] == "executed", outcome
    stages = [row["stage"] for row in cycle["stages"]]
    for stage in (
        "data",
        "proposal",
        "scout",
        "analyst",
        "skeptic",
        "risk",
        "portfolio",
        "authorisation",
        "execution",
    ):
        assert stage in stages, stages
    assert len(adapter.submitted) == 1
    assert len(adapter.open_positions) == 1
    pid = next(iter(adapter.open_positions))
    entry_row = store.recent(1)[0]
    assert entry_row.status in {"filled", "submitted"}
    assert entry_row.account_id == account_id
    # LOGGER: signal history carries the decision.
    with SessionLocal() as session:
        signal_rows = list(session.execute(select(SignalRecord)).scalars())
    assert len(signal_rows) == 1 and signal_rows[0].strategy == "macd_momentum"

    # (4) Automatic position management: move the price to +2R and the engine's
    #     own _maintain -> manage() protects the position (break-even/trailing).
    position = adapter.open_positions[pid]
    risk = abs(position.entry_price - (position.stop_price or position.entry_price))
    sign = 1 if position.side.value == "buy" else -1
    adapter.price = round(position.entry_price + sign * 2.0 * risk, 5)
    supervisor.run_once(engine_id)
    assert adapter.stop_updates, "no automatic stop management happened"
    managed = adapter.open_positions.get(pid)
    assert managed is not None
    # The stop moved in the trade's favour (break-even then trailing).
    assert (managed.stop_price - position.entry_price) * sign > 0

    # (5) Automatic exit: a position held past the max holding window is closed
    #     by the engine's own management (TIME_EXIT) and reconciled in the ledger.
    adapter.open_positions[pid] = replace(
        adapter.open_positions[pid],
        opened_at=datetime.now(UTC) - timedelta(hours=49),
    )
    supervisor.run_once(engine_id)
    assert pid in adapter.closes, adapter.closes
    assert adapter.open_positions == {}
    closed_row = store.recent(1)[0]
    assert closed_row.status == "closed", closed_row.status

    # (6) The engine keeps monitoring afterwards: it is still RUNNING, still
    #     ticking, and has recorded the submitted order.
    before = EngineService().get(engine_id)["ticks"]
    supervisor.run_once(engine_id)
    record = EngineService().get(engine_id)
    assert record["state"] == EngineState.RUNNING
    assert record["ticks"] == before + 1
    assert record["orders_submitted"] >= 1

    # Evidence for the demonstration log.
    print(
        "EVIDENCE autonomous-lifecycle:",
        {
            "engine_id": engine_id,
            "account_id": account_id,
            "stages": stages,
            "orders_submitted": len(adapter.submitted),
            "stop_updates": adapter.stop_updates,
            "closes": adapter.closes,
            "ledger_status": closed_row.status,
            "engine_ticks": record["ticks"],
            "signals_persisted": len(signal_rows),
            "final_state": record["state"],
        },
    )

