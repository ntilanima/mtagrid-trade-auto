"""M7 — the cycle supervisor: order, timeouts, single flight, sole issuer.

Three properties are the whole point:

1. **Order.** Stages run in a fixed sequence and a refusal at any of them stops the
   cycle, so no later stage can override an earlier refusal.
2. **One at a time.** A second cycle for the same account is refused while the first is
   in flight — the cheap way to prevent a duplicated order.
3. **One issuer.** The supervisor is the only component that mints an
   ``ExecutionAuthorisationToken``, and it issues it **after** the portfolio guard, so
   the token binds the volume that will actually be sent.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.execution.authorisation_token import (
    AuthorisationExpectation,
    ExecutionAuthorisationAuthority,
    verify_authorisation,
)
from app.execution.supervisor import (
    CYCLE_STAGES,
    CycleRequest,
    TradingCycleSupervisor,
)

ACCOUNT = "11111111-2222-3333-4444-555555555555"


def authority() -> ExecutionAuthorisationAuthority:
    return ExecutionAuthorisationAuthority(
        private_key=Ed25519PrivateKey.from_private_bytes(b"\x05" * 32)
    )


def request(**overrides) -> CycleRequest:
    values = dict(
        account_id=ACCOUNT,
        broker="ctrader",
        environment="demo",
        instrument="EURUSD",
        direction="BUY",
        volume=0.10,
        client_order_id="coid-cycle-1",
        stop_price=1.08320,
        target_price=1.09110,
        planned_loss=25.0,
    )
    values.update(overrides)
    return CycleRequest(**values)


class Recorder:
    """Records the order stages ran in, and keeps the token the executor was handed."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.token = None

    def data(self):
        self.calls.append("data")
        return None

    def proposal(self, _request):
        self.calls.append("proposal")
        return {"symbol": "EURUSD", "direction": "BUY"}

    def risk(self, _proposal):
        self.calls.append("risk")
        return {"ok": True, "approved": True, "lots": 0.10}

    def execute(self, _proposal, token):
        self.calls.append("execution")
        self.token = token
        return {"status": "submitted"}


# --- 1: order --------------------------------------------------------------
def test_stages_run_in_the_documented_order():
    rec = Recorder()
    supervisor = TradingCycleSupervisor(authority())

    outcome = supervisor.run(
        request(),
        data=rec.data,
        proposal=rec.proposal,
        risk=rec.risk,
        execute=rec.execute,
    )

    assert outcome.status == "executed"
    assert rec.calls == ["data", "proposal", "risk", "execution"]
    assert [row.stage for row in outcome.stages] == list(CYCLE_STAGES)
    assert CYCLE_STAGES == (
        "data",
        "proposal",
        "risk",
        "portfolio",
        "authorisation",
        "execution",
    )


@pytest.mark.parametrize(
    "stage,overrides",
    [
        ("data", {"data": lambda: ("DATA_STALE", "the feed is stale")}),
        ("proposal", {"proposal": lambda _r: ("NO_PROPOSAL", "no setup on this bar")}),
        ("risk", {"risk": lambda _p: {"ok": False, "code": "MAX_TRADE_RISK"}}),
    ],
)
def test_a_refusal_at_a_stage_stops_the_cycle_there(stage, overrides):
    rec = Recorder()
    supervisor = TradingCycleSupervisor(authority())
    stages = dict(
        data=rec.data, proposal=rec.proposal, risk=rec.risk, execute=rec.execute
    )
    stages.update(overrides)

    outcome = supervisor.run(request(), **stages)

    assert outcome.status == "blocked"
    assert outcome.stage == stage
    assert "execution" not in rec.calls
    assert rec.token is None, "no authorisation may be minted for a refused cycle"


def test_a_missing_stage_is_a_refusal_not_a_skip():
    supervisor = TradingCycleSupervisor(authority())

    outcome = supervisor.run(request(), data=lambda: None)

    assert outcome.status == "blocked"
    assert outcome.stage == "proposal"
    assert outcome.code == "STAGE_MISSING"


# --- 2: single flight ------------------------------------------------------
def test_a_second_cycle_for_the_same_account_is_refused():
    """The cheap defence against a duplicated order."""

    started = threading.Event()
    release = threading.Event()

    def slow_risk(_proposal):
        started.set()
        release.wait(timeout=5)
        return {"ok": True}

    supervisor = TradingCycleSupervisor(authority(), stage_timeout_seconds=10)
    results: list = []

    def first():
        results.append(
            supervisor.run(
                request(),
                data=lambda: None,
                proposal=lambda _r: {"symbol": "EURUSD"},
                risk=slow_risk,
                execute=lambda _p, _t: {"status": "submitted"},
            )
        )

    thread = threading.Thread(target=first)
    thread.start()
    assert started.wait(timeout=5)
    assert supervisor.in_flight() == [ACCOUNT]

    second = supervisor.run(
        request(),
        data=lambda: None,
        proposal=lambda _r: {"symbol": "EURUSD"},
        risk=lambda _p: {"ok": True},
        execute=lambda _p, _t: {"status": "submitted"},
    )

    assert second.status == "in_progress"
    assert second.code == "CYCLE_IN_PROGRESS"

    release.set()
    thread.join(timeout=5)
    assert results[0].status == "executed"
    assert supervisor.in_flight() == []


# --- 3: timeouts and errors ------------------------------------------------
def test_a_hung_stage_times_out_and_nothing_is_authorised():
    stop = threading.Event()

    def hang():
        stop.wait(timeout=5)

    supervisor = TradingCycleSupervisor(authority(), stage_timeout_seconds=0.15)

    outcome = supervisor.run(request(), data=hang)

    stop.set()
    assert outcome.status == "timeout"
    assert outcome.stage == "data"
    assert outcome.code == "STAGE_TIMEOUT"
    assert outcome.authorisation is None
    # The account is released even though the stage thread was still alive.
    assert supervisor.in_flight() == []


def test_a_raising_stage_becomes_an_error_verdict():
    def boom():
        raise RuntimeError("the feed exploded")

    supervisor = TradingCycleSupervisor(authority())

    outcome = supervisor.run(request(), data=boom)

    assert outcome.status == "error"
    assert outcome.code == "RuntimeError"
    assert "exploded" in outcome.message


# --- 4: it is the only issuer ---------------------------------------------
def test_the_supervisor_issues_the_token_the_executor_would_verify():
    rec = Recorder()
    issuer = authority()
    supervisor = TradingCycleSupervisor(issuer)

    outcome = supervisor.run(
        request(),
        data=rec.data,
        proposal=rec.proposal,
        risk=rec.risk,
        execute=rec.execute,
    )

    assert outcome.status == "executed"
    assert rec.token is not None
    assert rec.token.issued_by == "SUPERVISOR"
    assert rec.token.volume == 0.10

    verdict = verify_authorisation(
        rec.token,
        AuthorisationExpectation(
            account_id=ACCOUNT,
            broker="ctrader",
            environment="demo",
            instrument="EURUSD",
            direction="BUY",
            volume=0.10,
            client_order_id="coid-cycle-1",
            stop_price=1.08320,
            target_price=1.09110,
        ),
        public_key=issuer.public_key,
        now=datetime.now(timezone.utc),
    )
    assert verdict.ok is True, verdict.code


def test_a_token_from_this_supervisor_is_refused_by_a_different_deployment():
    """The signature is what makes "the supervisor authorised it" checkable."""

    rec = Recorder()
    supervisor = TradingCycleSupervisor(authority())
    supervisor.run(
        request(),
        data=rec.data,
        proposal=rec.proposal,
        risk=rec.risk,
        execute=rec.execute,
    )

    stranger = ExecutionAuthorisationAuthority(
        private_key=Ed25519PrivateKey.from_private_bytes(b"\x06" * 32)
    )
    verdict = verify_authorisation(
        rec.token,
        AuthorisationExpectation(
            account_id=ACCOUNT,
            broker="ctrader",
            environment="demo",
            instrument="EURUSD",
            direction="BUY",
            volume=0.10,
            client_order_id="coid-cycle-1",
            stop_price=1.08320,
            target_price=1.09110,
        ),
        public_key=stranger.public_key,
        now=datetime.now(timezone.utc),
    )

    assert verdict.code == "AUTHORISATION_BAD_SIGNATURE"



# --- 5: the portfolio guard runs before issuance --------------------------
class ReducingGuard:
    """A portfolio guard that always halves the size and says so."""

    def evaluate(self, **kwargs):
        from app.risk.portfolio import PortfolioVerdict

        return PortfolioVerdict(
            ok=True,
            codes=("PORTFOLIO_SYMBOL_CONCENTRATION",),
            reasons=("reduced to 0.05 lots to stay inside the portfolio caps",),
            checks={},
            volume=0.05,
            reduced=True,
        )


class RefusingGuard:
    def evaluate(self, **kwargs):
        from app.risk.portfolio import PortfolioVerdict

        return PortfolioVerdict(
            ok=False,
            codes=("PORTFOLIO_GROSS_EXPOSURE",),
            reasons=("total portfolio notional would exceed its cap",),
        )


def test_a_portfolio_reduction_lands_in_the_token_not_just_the_request():
    """A token bound to the pre-reduction size would be a false authorisation."""

    rec = Recorder()
    supervisor = TradingCycleSupervisor(authority(), portfolio=ReducingGuard())

    outcome = supervisor.run(
        request(),
        data=rec.data,
        proposal=rec.proposal,
        risk=rec.risk,
        execute=rec.execute,
    )

    assert outcome.status == "executed"
    assert outcome.volume == 0.05
    assert rec.token is not None and rec.token.volume == 0.05
    assert rec.token.evidence["portfolio_reduced_from"] == 0.10


def test_data_and_portfolio_verdicts_are_written_to_the_lifecycle_log():
    from app.execution.events import InMemoryExecutionEventStore

    rec = Recorder()
    store = InMemoryExecutionEventStore()
    supervisor = TradingCycleSupervisor(
        authority(), portfolio=ReducingGuard(), events=store
    )

    outcome = supervisor.run(
        request(),
        data=rec.data,
        proposal=rec.proposal,
        risk=rec.risk,
        execute=rec.execute,
    )

    assert outcome.status == "executed"
    events = store.recent(10)
    assert [(event.stage, event.outcome) for event in events] == [
        ("data", "ok"),
        ("portfolio", "ok"),
    ]
    assert events[0].code == "DATA_APPROVED"
    assert events[1].code == "PORTFOLIO_APPROVED"
    assert events[1].detail["volume"] == 0.05
    assert events[1].detail["reduced"] is True


def test_a_portfolio_refusal_stops_before_authorisation():
    rec = Recorder()
    supervisor = TradingCycleSupervisor(authority(), portfolio=RefusingGuard())

    outcome = supervisor.run(
        request(),
        data=rec.data,
        proposal=rec.proposal,
        risk=rec.risk,
        execute=rec.execute,
    )

    assert outcome.status == "blocked"
    assert outcome.stage == "portfolio"
    assert outcome.code == "PORTFOLIO_GROSS_EXPOSURE"
    assert rec.token is None
    assert "execution" not in rec.calls


def test_without_a_portfolio_guard_the_stage_is_skipped_not_failed():
    rec = Recorder()
    supervisor = TradingCycleSupervisor(authority())

    outcome = supervisor.run(
        request(),
        data=rec.data,
        proposal=rec.proposal,
        risk=rec.risk,
        execute=rec.execute,
    )

    portfolio = [row for row in outcome.stages if row.stage == "portfolio"][0]
    assert portfolio.status == "ok"
    assert portfolio.code == "SKIPPED"


def test_an_executor_refusal_is_reported_as_a_blocked_cycle():
    """The executor re-verifies, so its refusal must surface with its own code."""

    rec = Recorder()
    supervisor = TradingCycleSupervisor(authority())

    outcome = supervisor.run(
        request(),
        data=rec.data,
        proposal=rec.proposal,
        risk=rec.risk,
        execute=lambda _p, _t: ("AUTHORISATION_ALREADY_CONSUMED", "token already used"),
    )

    assert outcome.status == "blocked"
    assert outcome.stage == "execution"
    assert outcome.code == "AUTHORISATION_ALREADY_CONSUMED"
    # The token it was refused with is still reported, so the audit can show both.
    assert outcome.authorisation is not None

