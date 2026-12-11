"""M6 — the intelligence agents as supervised cycle stages.

The properties under test are the ones that make adding agents *safe*:

1. SCOUT observes measured facts and cannot describe an order (no prices).
2. ANALYST validates the strategy's plan or says nothing; it never invents one.
3. SKEPTIC challenges the real proposal and can veto.
4. A veto, agent error or agent timeout stops the cycle **before** the risk gate and
   before any authorisation token is minted.
5. With agents disabled, the six-stage cycle is unchanged.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.agents import Analyst, Discovery, Proposal, Scout, Skeptic
from app.agents.base import run_agent
from app.agents.contracts import Challenge, EvidenceRef
from app.execution.authorisation_token import ExecutionAuthorisationAuthority
from app.execution.supervisor import AGENT_STAGES, CYCLE_STAGES, CycleRequest, TradingCycleSupervisor
from app.intelligence.review import AgentReviewer
from app.market_data.events import SyntheticEconomicEventsProvider

ACCOUNT = "11111111-2222-3333-4444-555555555555"
EVIDENCE = (EvidenceRef(source="strategy", ref="EURUSD:H1"),)


def make_reviewer():
    """A reviewer whose calendar is synthetic and empty: deterministic, no network."""

    return AgentReviewer(
        events_provider=SyntheticEconomicEventsProvider(seed=False)
    )


def authority() -> ExecutionAuthorisationAuthority:
    return ExecutionAuthorisationAuthority(
        private_key=Ed25519PrivateKey.from_private_bytes(b"\x07" * 32)
    )


def request(**overrides) -> CycleRequest:
    values = dict(
        account_id=ACCOUNT,
        broker="ctrader",
        environment="demo",
        instrument="EURUSD",
        direction="BUY",
        volume=0.10,
        client_order_id="coid-agent-1",
        stop_price=1.095,
        target_price=1.110,
        reference_price=1.100,
        planned_loss=20.0,
    )
    values.update(overrides)
    return CycleRequest(**values)


def plan(**overrides) -> dict:
    values = dict(
        instrument="EURUSD",
        timeframe="H1",
        direction="BUY",
        entry_price=1.1000,
        stop_price=1.0950,
        target_price=1.1100,
        strategy="fake",
        confidence=0.6,
        reasons=["pullback"],
        invalidations=["close below EMA50"],
        evidence=[ref.model_dump(mode="json") for ref in EVIDENCE],
    )
    values.update(overrides)
    return values


def context(reviewer: AgentReviewer, **overrides):
    values = dict(
        cycle_id="cycle-1",
        account_id=ACCOUNT,
        broker="ctrader",
        environment="demo",
        instrument="EURUSD",
        timeframe="H1",
        observations={"events": []},
        proposal=plan(),
        evidence=EVIDENCE,
        generated_at=datetime(2026, 1, 5, 10, tzinfo=timezone.utc),
    )
    values.update(overrides)
    return reviewer.context(**values)


# --- SCOUT -----------------------------------------------------------------
def test_scout_reports_measured_conditions_and_no_prices():
    reviewer = make_reviewer()
    ctx = context(
        reviewer,
        observations={
            "spread_pips": 1.0,
            "max_spread_pips": 2.0,
            "atr": 0.0020,
            "atr_baseline": 0.0010,
            "session_open": True,
            "history_bars": 200,
            "events": [],
        },
    )

    run = run_agent(Scout(), ctx, output_model=Discovery)

    assert run.status == "OK", run.message
    assert "VOLATILITY_EXPANSION" in run.observations
    discovery = Discovery.model_validate(run.output)
    assert discovery.candidate is True
    # A discovery cannot describe an order.
    assert not hasattr(discovery, "entry_price")
    assert not hasattr(discovery, "stop_price")
    assert "entry_price" not in run.output


def test_scout_says_nothing_when_nothing_was_measured():
    reviewer = make_reviewer()
    ctx = context(reviewer, observations={}, evidence=(), proposal=None)

    run = run_agent(Scout(), ctx, output_model=Discovery)

    assert run.status == "SKIPPED"
    assert Scout().evaluate(ctx) is None


# --- ANALYST ---------------------------------------------------------------
def test_analyst_forwards_the_strategy_plan():
    reviewer = make_reviewer()
    ctx = context(reviewer)

    run = run_agent(Analyst(), ctx, output_model=Proposal)

    assert run.status == "OK", run.message
    proposal = Proposal.model_validate(run.output)
    assert proposal.entry_price == 1.1000
    assert proposal.reward_risk == pytest.approx(2.0)


def test_analyst_refuses_a_plan_whose_stop_is_on_the_wrong_side():
    reviewer = make_reviewer()
    ctx = context(reviewer, proposal=plan(stop_price=1.1050))

    run = run_agent(Analyst(), ctx, output_model=Proposal)

    assert run.status == "ERROR"
    assert run.error


def test_analyst_does_not_invent_a_plan():
    reviewer = make_reviewer()
    ctx = context(reviewer, proposal=None)

    assert Analyst().evaluate(ctx) is None
    run = run_agent(Analyst(), ctx, output_model=Proposal)
    assert run.status == "SKIPPED"


# --- SKEPTIC ---------------------------------------------------------------
def test_skeptic_passes_a_coherent_plan():
    reviewer = make_reviewer()
    ctx = context(reviewer)

    run = run_agent(Skeptic(), ctx, output_model=Challenge)

    assert run.status == "OK", run.message
    challenge = Challenge.model_validate(run.output)
    assert challenge.veto is False
    assert challenge.codes == ("NO_OBJECTION",)


def test_skeptic_vetoes_poor_reward_risk():
    reviewer = make_reviewer()
    ctx = context(reviewer, proposal=plan(target_price=1.1030))

    run = run_agent(Skeptic(), ctx, output_model=Challenge)

    assert run.status == "BLOCKED"
    assert "POOR_REWARD_RISK" in run.output["codes"]
    assert run.output["veto"] is True


def test_skeptic_vetoes_a_stale_or_wide_quote():
    reviewer = make_reviewer()
    ctx = context(
        reviewer,
        observations={
            "spread_pips": 5.0,
            "max_spread_pips": 2.0,
            "quote_age_minutes": 12.0,
            "events": [],
        },
    )

    challenge = Challenge.model_validate(Skeptic().evaluate(ctx))

    assert challenge.veto is True
    assert "SPREAD_TOO_WIDE" in challenge.codes
    assert "STALE_DATA" in challenge.codes


def test_skeptic_vetoes_a_high_impact_event():
    reviewer = make_reviewer()
    ctx = context(
        reviewer,
        observations={
            "events": [
                {"currency": "USD", "impact": "high", "title": "US Non-Farm Payrolls"}
            ]
        },
    )

    challenge = Challenge.model_validate(Skeptic().evaluate(ctx))

    assert challenge.veto is True
    assert "HIGH_IMPACT_EVENT" in challenge.codes


def test_skeptic_has_nothing_to_say_without_a_proposal():
    reviewer = make_reviewer()
    ctx = context(reviewer, proposal=None)

    assert Skeptic().evaluate(ctx) is None


# --- supervisor integration -----------------------------------------------
def test_agent_stages_run_between_proposal_and_risk():
    calls: list[str] = []

    def stage(name):
        def call(_request):
            calls.append(name)
            return None

        return call

    def execute(_proposal, _token):
        calls.append("execution")
        return {"status": "submitted"}

    supervisor = TradingCycleSupervisor(authority())
    outcome = supervisor.run(
        request(),
        data=lambda: None,
        proposal=lambda _r: {"symbol": "EURUSD"},
        scout=stage("scout"),
        analyst=stage("analyst"),
        skeptic=stage("skeptic"),
        risk=lambda _p: {"ok": True, "approved": True},
        execute=execute,
    )

    assert outcome.status == "executed", outcome.message
    assert calls == ["scout", "analyst", "skeptic", "execution"]
    assert [row.stage for row in outcome.stages] == [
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
    assert AGENT_STAGES == ("scout", "analyst", "skeptic")


def test_a_skeptic_veto_stops_the_cycle_before_authorisation():
    called = {"execute": False, "risk": False}

    def execute(_proposal, _token):
        called["execute"] = True
        return {"status": "submitted"}

    def risk(_proposal):
        called["risk"] = True
        return {"ok": True, "approved": True}

    supervisor = TradingCycleSupervisor(authority())
    outcome = supervisor.run(
        request(),
        data=lambda: None,
        proposal=lambda _r: {"symbol": "EURUSD"},
        analyst=lambda _r: None,
        skeptic=lambda _r: {
            "ok": False,
            "code": "POOR_REWARD_RISK",
            "message": "reward/risk below minimum",
        },
        risk=risk,
        execute=execute,
    )

    assert outcome.status == "blocked"
    assert outcome.stage == "skeptic"
    assert outcome.code == "POOR_REWARD_RISK"
    assert outcome.authorisation is None
    assert called == {"execute": False, "risk": False}


def test_an_agent_timeout_stops_the_cycle_before_authorisation():
    def slow(_request):
        time.sleep(0.2)
        return None

    supervisor = TradingCycleSupervisor(authority(), stage_timeout_seconds=0.05)
    outcome = supervisor.run(
        request(),
        data=lambda: None,
        proposal=lambda _r: {"symbol": "EURUSD"},
        skeptic=slow,
        risk=lambda _p: {"ok": True, "approved": True},
        execute=lambda _p, _t: {"status": "submitted"},
    )

    assert outcome.status == "timeout"
    assert outcome.stage == "skeptic"
    assert outcome.authorisation is None


def test_without_agent_stages_the_cycle_is_unchanged():
    supervisor = TradingCycleSupervisor(authority())
    outcome = supervisor.run(
        request(),
        data=lambda: None,
        proposal=lambda _r: {"symbol": "EURUSD"},
        risk=lambda _p: {"ok": True, "approved": True},
        execute=lambda _p, _t: {"status": "submitted"},
    )

    assert outcome.status == "executed"
    assert [row.stage for row in outcome.stages] == list(CYCLE_STAGES)


# --- reviewer verdicts ----------------------------------------------------
def test_reviewer_blocks_when_the_analyst_has_no_proposal():
    reviewer = make_reviewer()
    ctx = context(reviewer, proposal=None)

    result = reviewer.analyst_stage(ctx)

    assert result.blocked is True
    assert result.code == "ANALYST_NO_OPINION"


def test_reviewer_blocks_when_the_skeptic_has_no_opinion():
    reviewer = make_reviewer()
    ctx = context(
        reviewer,
        proposal=None,
        observations={"events": []},
    )

    result = reviewer.skeptic_stage(ctx)

    assert result.blocked is True
    assert result.code == "SKEPTIC_NO_OPINION"


def test_reviewer_lets_scout_discover_nothing_without_blocking():
    reviewer = make_reviewer()
    ctx = context(reviewer, observations={}, evidence=(), proposal=None)

    result = reviewer.scout_stage(ctx)

    assert result.blocked is False
    assert result.run.status == "SKIPPED"


def test_reviewer_records_every_run():
    reviewer = make_reviewer()
    ctx = context(reviewer)

    reviewer.run_all(ctx)

    assert [run["agent"] for run in reviewer.latest()] == [
        "SCOUT",
        "ANALYST",
        "SKEPTIC",
    ]


def test_a_worker_tick_runs_the_agents_and_still_submits(clean_db):
    """The wired path: proposal → SCOUT → ANALYST → SKEPTIC → risk → order."""

    from test_supervised_worker import build

    worker, adapter, _execution, _supervisor = build()
    worker.agent_reviewer = AgentReviewer(worker.config)

    result = worker.tick()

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
    assert len(adapter.submitted) == 1


def test_a_worker_skeptic_veto_prevents_the_order(clean_db):
    """A veto must stop the tick with no broker call, even with everything else green."""

    from test_supervised_worker import build

    from datetime import timedelta

    from app.market_data.events import EconomicEvent, get_default_provider

    worker, adapter, _execution, _supervisor = build()
    worker.agent_reviewer = AgentReviewer(worker.config)

    #: A high-impact event on the instrument's currency is a SKEPTIC veto. The risk
    #: gate does not price news, so this exercises the agent layer on its own.
    provider = get_default_provider()
    event = EconomicEvent(
        id="test-eur-event",
        title="ECB emergency decision",
        currency="EUR",
        impact="high",
        scheduled_at=datetime.now(timezone.utc).replace(microsecond=0)
        + timedelta(hours=1),
    )
    provider.add_event(event)
    try:
        result = worker.tick()
    finally:
        provider._events = [e for e in provider._events if e.id != event.id]

    outcome = result["outcomes"][0]
    assert outcome["cycle"]["status"] == "blocked"
    assert outcome["cycle"]["stage"] == "skeptic"
    assert outcome["cycle"]["code"] == "HIGH_IMPACT_EVENT"
    assert adapter.submitted == []


def test_review_module_respects_the_agent_boundary():
    """The integration layer must not gain a path to the broker or executor."""

    source = (
        __import__("pathlib").Path("app/intelligence/review.py").read_text(encoding="utf-8")
    )
    for forbidden in (
        "app.broker",
        "app.execution",
        "app.risk",
    ):
        assert f"import {forbidden}" not in source
