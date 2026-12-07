"""M7 wiring — a worker tick that goes through the supervisor, and the token it carries.

The supervisor is only worth having if the *live* path uses it. These tests drive
`EngineWorker.tick()` with a supervisor installed and assert three things:

1. a signal becomes an order, and the order carries a token the executor verified;
2. the token binds the size the risk gate produced (and the portfolio stage's
   reduction, when there is one);
3. a supervisor that refuses at any stage stops the order, with **no** broker call.

Everything here uses the fake adapter from `tests/test_engine_worker.py`; no session is
opened and no broker is contacted.
"""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.execution.account_engine import AccountExecutionEngine
from app.execution.authorisation_token import ExecutionAuthorisationAuthority
from app.execution.control import InMemoryExecutionControl
from app.execution.state import InMemoryExecutionStore
from app.execution.supervisor import TradingCycleSupervisor

from test_engine_worker import FakeAdapter, FakeStrategy, _engine, _worker, settings, signal


def authority(config=None) -> ExecutionAuthorisationAuthority:
    """The same key derivation the factory uses.

    Issuer and verifier must share a key: in production both read the deployment
    secret, and with no secret at all they share one process-stable ephemeral key.
    A bespoke test key would test the signature check, not the wiring.
    """

    return ExecutionAuthorisationAuthority(config or settings())


def build(mode: str = "demo", *, supervisor=None, strategy=None):
    """A demo worker with a real execution engine and a fake adapter."""

    bundle = _engine(mode=mode)
    adapter = FakeAdapter()
    config = settings()
    execution = AccountExecutionEngine(
        adapter,
        bundle["account"]["id"],
        store=InMemoryExecutionStore(),
        control=InMemoryExecutionControl(),
        config=config,
    )
    supervisor = supervisor or TradingCycleSupervisor(authority(config))
    worker = _worker(
        bundle,
        adapter=adapter,
        execution=execution,
        strategy=strategy or FakeStrategy(),
    )
    worker.cycle_supervisor = supervisor
    adapter.connect()
    return worker, adapter, execution, supervisor


def test_a_supervised_tick_submits_through_the_cycle(clean_db):
    worker, adapter, _execution, _supervisor = build()

    result = worker.tick()

    assert result["signals"] == 1
    outcome = result["outcomes"][0]
    # On success the execution status is primary and the cycle rides alongside it.
    assert outcome["status"] in {"filled", "submitted", "placed"}, outcome
    assert outcome["cycle"]["status"] == "executed"
    # The order really reached the adapter, exactly once.
    assert len(adapter.submitted) == 1
    assert result["submitted"] == 1
    # And the cycle reported every stage it ran, in order.
    assert [row["stage"] for row in outcome["cycle"]["stages"]] == [
        "data",
        "proposal",
        "risk",
        "portfolio",
        "authorisation",
        "execution",
    ]
    assert outcome["cycle"]["authorisation"]["issued_by"] == "SUPERVISOR"


def test_the_token_binds_the_volume_the_gate_sized(clean_db):
    """The authorised size and the submitted size are the same number, by test."""

    worker, adapter, _execution, _supervisor = build()

    outcome = worker.tick()["outcomes"][0]

    submitted = adapter.submitted[0]
    assert submitted.volume == pytest.approx(outcome["cycle"]["volume"])
    assert submitted.volume > 0


def test_a_supervisor_refusal_stops_the_order_and_calls_no_broker(clean_db):
    class RefusingPortfolio:
        def evaluate(self, **_kwargs):
            from app.risk.portfolio import PortfolioVerdict

            return PortfolioVerdict(
                ok=False,
                codes=("PORTFOLIO_GROSS_EXPOSURE",),
                reasons=("total portfolio notional would exceed its cap",),
            )

    worker, adapter, _execution, _supervisor = build(
        supervisor=TradingCycleSupervisor(
            authority(), portfolio=RefusingPortfolio()
        )
    )

    result = worker.tick()

    outcome = result["outcomes"][0]
    assert outcome["status"] == "blocked"
    assert outcome["stage"] == "portfolio"
    assert outcome["code"] == "PORTFOLIO_GROSS_EXPOSURE"
    assert adapter.submitted == [], "a refused cycle must reach no broker"
    assert result["submitted"] == 0


def test_a_risk_refusal_never_reaches_the_supervisor(clean_db):
    """The gate is evaluated once; a refusal returns before a cycle is even claimed."""

    good = signal()
    bad = type(good)(
        strategy=good.strategy,
        symbol=good.symbol,
        timeframe=good.timeframe,
        direction=good.direction,
        bar_time=good.bar_time,
        entry_price=1.1,
        stop_price=1.0999,    # one pip of risk
        target_price=1.1001,  # one pip of reward — below min_reward_risk (1.5)
        atr=0.0012,
        rsi=57.0,
        adx=28.0,
    )

    worker, adapter, _execution, supervisor = build(strategy=FakeStrategy(bad))

    outcome = worker.tick()["outcomes"][0]

    assert outcome["status"] == "blocked"
    assert outcome["code"] == "REWARD_RISK"
    assert adapter.submitted == []
    # No cycle was claimed, so the supervisor is free for the next tick.
    assert supervisor.in_flight() == []


def test_without_a_supervisor_the_direct_path_is_unchanged(clean_db):
    """Enabling the switch is the only thing that changes behaviour."""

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
    assert worker.cycle_supervisor is None
    adapter.connect()

    outcome = worker.tick()["outcomes"][0]

    # The direct path reports the execution outcome's own vocabulary (a simulated
    # terminal fills immediately) and carries no cycle stages.
    assert outcome["status"] in {"submitted", "filled"}
    assert "stages" not in outcome
    assert len(adapter.submitted) == 1



def test_the_same_bar_cannot_be_submitted_twice(clean_db):
    """Idempotency survives the wiring: the ledger key is still the bar."""

    worker, adapter, _execution, _supervisor = build()

    worker.tick()
    second = worker.tick()

    assert len(adapter.submitted) == 1, "the second tick must not duplicate the order"
    outcome = second["outcomes"][0]
    # The duplicate is reported, not silently re-submitted.
    assert outcome["status"] in {"blocked", "executed", "duplicate"}, outcome
    assert len(adapter.submitted) == 1

