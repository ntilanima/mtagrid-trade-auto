"""One controlled, fully evidenced demo cycle.

The market rarely hands a live feed a textbook setup on demand, so this test
drives the *real* pipeline with deterministic candles that a registered
strategy genuinely evaluates: market data → strategy → signal → SCOUT →
ANALYST → SKEPTIC → risk → authorisation → execution → ledger → signal history.

The adapter is the in-process fake from ``test_engine_worker``: no broker is
contacted.  That makes this **simulated success**, not broker-confirmed success,
and the assertions say so.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_engine_worker import SYMBOL, FakeAdapter, _engine, settings

from app.broker.models import Quote
from app.db.database import SessionLocal
from app.db.models import SignalRecord
from app.engines.service import EngineService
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

    start = datetime.now(UTC).replace(
        minute=0, second=0, microsecond=0
    ) - timedelta(hours=count - 1)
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


def test_a_real_strategy_completes_a_simulated_demo_cycle(clean_db):
    bundle = _engine(mode="demo")
    class TrendAdapter(FakeAdapter):
        def quotes(self, symbols):
            #: The executable quote sits at the crafted trend's last close, so the
            #: slippage rule measures the plan against a realistic fill instead of
            #: refusing a test fixture for a 300-pip "gap".
            return {SYMBOL: Quote(symbol=SYMBOL, bid=1.13365, ask=1.13375)}

    adapter = TrendAdapter()
    #: A deliberately small risk budget: the point is the pipeline, not a large
    #: position that would (correctly) hit the separate exposure cap.
    config = settings(risk_per_trade_pct=0.1)
    execution = AccountExecutionEngine(
        adapter,
        bundle["account"]["id"],
        store=InMemoryExecutionStore(),
        control=InMemoryExecutionControl(),
        config=config,
    )
    strategy = registry.get("macd_momentum").build({})
    worker = EngineWorker(
        engine=bundle["engine"],
        account=bundle["account"],
        strategy=strategy,
        market_data=lambda symbol, timeframe, limit: trending_rows(),
        service=EngineService(),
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
    adapter.connect()

    result = worker.tick()

    assert result["signals"] == 1, result
    outcome = result["outcomes"][0]
    assert outcome["cycle"]["status"] == "executed", outcome
    assert [row["stage"] for row in outcome["cycle"]["stages"]] == [
        "data",
        "proposal",
        "scout",
        "analyst",
        "skeptic",
        "risk",
        "portfolio",
        "authorisation",
        "execution",
    ]
    # Provenance: identity, account and validity window are no longer blank.
    assert outcome["signal"]["signal_id"].startswith("macd_momentum:EURUSD:H1:")
    assert outcome["signal"]["account_id"] == bundle["account"]["id"]
    assert outcome["signal"]["expires_at"]

    # The order really reached the adapter, exactly once.
    assert len(adapter.submitted) == 1
    assert result["submitted"] == 1

    # LOGGER: the ledger and the signal history both carry the decision.
    entry = execution.store.recent(1)[0]
    assert entry.status in {"submitted", "filled"}
    assert entry.account_id == bundle["account"]["id"]
    with SessionLocal() as session:
        rows = list(session.execute(select(SignalRecord)).scalars())
    assert len(rows) == 1
    assert rows[0].strategy == "macd_momentum"
    assert rows[0].strategy_version
    assert rows[0].direction == "BUY"
    assert rows[0].reasons
