"""M4 — agent contracts and run records.

The contract is the safety feature. An agent's *opinion* cannot be reviewed, but its
output shape can be refused, its record can be read, and its imports can be checked. This
file pins all three:

1. the schemas refuse malformed plans, unsupported claims and unknown fields;
2. the runner turns every failure into a status (``SKIPPED``/``ERROR``/``TIMEOUT``),
   never into an approval;
3. **no module under ``app/agents/`` imports a broker, execution or risk module** — the
   boundary that makes "an agent cannot approve or execute" a property, not a promise.
"""

from __future__ import annotations

import ast
import pathlib
import threading

import pytest
from pydantic import ValidationError

from app.agents import (
    AGENT_ROLES,
    RUN_STATUSES,
    AgentContext,
    AgentRun,
    Challenge,
    EvidenceRef,
    InMemoryAgentRunStore,
    Proposal,
    Veto,
    run_agent,
)

AGENTS_DIR = pathlib.Path(__file__).resolve().parent.parent / "app" / "agents"


def evidence(ref: str = "ema20@2026-12-07T10:00Z") -> EvidenceRef:
    return EvidenceRef(source="indicators", ref=ref)


def context(**overrides) -> AgentContext:
    values = dict(
        cycle_id="cycle-1",
        account_id="acc-1",
        broker="mt5",
        environment="demo",
        instrument="EURUSD",
        timeframe="H1",
        evidence=(evidence(),),
    )
    values.update(overrides)
    return AgentContext(**values)


def proposal(**overrides) -> Proposal:
    values = dict(
        instrument="EURUSD",
        timeframe="H1",
        direction="BUY",
        entry_price=1.1000,
        stop_price=1.0950,
        target_price=1.1100,
        strategy="ema_trend_rsi_adx",
        confidence=0.7,
        reasons=("pullback reclaimed",),
        evidence=(evidence(),),
    )
    values.update(overrides)
    return Proposal(**values)


# --- contracts --------------------------------------------------------------
def test_a_coherent_proposal_is_accepted_and_reports_its_reward():
    plan = proposal()

    assert plan.instrument == "EURUSD"
    assert plan.risk_per_unit == pytest.approx(0.005)
    assert plan.reward_risk == pytest.approx(2.0)
    assert plan.to_dict()["reward_risk"] == 2.0


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"stop_price": 1.1050}, "stop above entry on a BUY"),
        ({"target_price": 1.0900}, "target below entry on a BUY"),
        (
            {"direction": "SELL", "stop_price": 1.0950, "target_price": 1.0900},
            "stop below entry on a SELL",
        ),
        ({"confidence": 1.5}, "confidence above 1"),
        ({"confidence": -0.1}, "confidence below 0"),
        ({"entry_price": 0}, "non-positive entry"),
    ],
)
def test_an_incoherent_plan_is_refused_at_construction(overrides, reason):
    with pytest.raises(ValidationError):
        proposal(**overrides)


def test_a_proposal_without_evidence_is_refused():
    with pytest.raises(ValidationError) as caught:
        proposal(evidence=())

    assert "evidence" in str(caught.value)


def test_an_unknown_field_is_refused_rather_than_ignored():
    """A schema that ignores ``approved: true`` will one day look like agreement."""

    with pytest.raises(ValidationError):
        proposal(approved=True)


def test_a_blank_evidence_reference_is_refused():
    with pytest.raises(ValidationError):
        EvidenceRef(source="indicators", ref="   ")


def test_the_context_uppercases_the_instrument_and_refuses_unknowns():
    assert context(instrument="eurusd").instrument == "EURUSD"
    with pytest.raises(ValidationError):
        context(something_else=1)


def test_a_challenge_must_say_something():
    with pytest.raises(ValidationError):
        Challenge(codes=(), reasons=("x",))
    with pytest.raises(ValidationError):
        Challenge(codes=("A",), reasons=("  ",))


def test_a_veto_without_evidence_is_refused_but_a_warning_is_allowed():
    with pytest.raises(ValidationError) as caught:
        Challenge(codes=("CONTRADICTION",), reasons=("RSI diverges",), veto=True)
    assert "evidence" in str(caught.value)

    warning = Challenge(codes=("WEAK_STRUCTURE",), reasons=("thin volume",), veto=False)
    assert warning.veto is False


def test_a_veto_must_wrap_a_vetoing_challenge():
    challenge = Challenge(
        codes=("CONTRADICTION",),
        reasons=("RSI diverges from price",),
        veto=True,
        evidence=(evidence(),),
    )
    assert Veto(challenge=challenge, reason="structure is against the plan").reason
    with pytest.raises(ValidationError):
        Veto(challenge=Challenge(codes=("A",), reasons=("b",)), reason="not really a veto")


# --- the runner -------------------------------------------------------------
class Analyst:
    role = "ANALYST"

    def __init__(self, value=None) -> None:
        self.value = value if value is not None else ("plan",)

    def evaluate(self, ctx):
        if self.value == ("plan",):
            return proposal(instrument=ctx.instrument, timeframe=ctx.timeframe,
                            evidence=ctx.evidence)
        return self.value


class Silent:
    role = "SCOUT"

    def evaluate(self, _ctx):
        return None


class Exploding:
    role = "SKEPTIC"

    def evaluate(self, _ctx):
        raise RuntimeError("the feed went away")


class Slow:
    role = "SKEPTIC"

    def evaluate(self, _ctx):
        threading.Event().wait(2)


def test_a_valid_output_is_recorded_with_its_evidence():
    store = InMemoryAgentRunStore()

    run = run_agent(Analyst(), context(), output_model=Proposal, store=store)

    assert run.status == "OK"
    assert run.blocked is False
    assert run.agent == "ANALYST"
    assert run.cycle_id == "cycle-1"
    assert run.output["instrument"] == "EURUSD"
    assert run.evidence, "the proposal's evidence must travel with the run"
    assert run.deterministic is True
    assert run.model is None
    assert run.duration_ms >= 0
    assert store.by_cycle("cycle-1") == [run]


def test_no_opinion_is_skipped_not_approved():
    run = run_agent(Silent(), context())

    assert run.status == "SKIPPED"
    assert run.code == "NO_OPINION"
    assert run.output is None
    # A skip is not a block, and it is emphatically not an OK.
    assert run.blocked is False
    assert run.status != "OK"


def test_an_exception_becomes_an_error_naming_the_cause():
    run = run_agent(Exploding(), context())

    assert run.status == "ERROR"
    assert run.blocked is True
    assert run.code == "RuntimeError"
    assert "the feed went away" in run.error


def test_a_hung_agent_times_out_and_blocks():
    run = run_agent(Slow(), context(), timeout_seconds=0.1)

    assert run.status == "TIMEOUT"
    assert run.timed_out is True
    assert run.blocked is True


def test_an_output_that_fails_its_contract_is_an_error_not_a_plan():
    class Sloppy:
        role = "ANALYST"

        def evaluate(self, _ctx):
            return {"direction": "BUY", "entry_price": 1.1}  # no stop, no target, no evidence

    run = run_agent(Sloppy(), context(), output_model=Proposal)

    assert run.status == "ERROR"
    assert run.code == "AGENT_OUTPUT_INVALID"
    assert run.output is None


def test_a_non_mapping_output_is_refused():
    run = run_agent(Analyst(value="buy eurusd now"), context(), output_model=Proposal)

    assert run.status == "ERROR"
    assert run.code == "AGENT_OUTPUT_INVALID"


def test_ai_metadata_is_recorded_when_a_model_produced_the_output():
    run = run_agent(
        Analyst(), context(), output_model=Proposal, model="local-llm", prompt_hash="abc123"
    )

    assert run.deterministic is False
    assert run.model == "local-llm"
    assert run.prompt_hash == "abc123"


def test_a_vetoing_output_is_recorded_as_blocked():
    class Skeptic:
        role = "SKEPTIC"

        def evaluate(self, _ctx):
            return Challenge(
                codes=("CONTRADICTORY_RSI",),
                reasons=("RSI diverges from price",),
                veto=True,
                severity="critical",
                evidence=(evidence(),),
            )

    run = run_agent(Skeptic(), context(), output_model=Challenge)

    assert run.status == "BLOCKED"
    assert run.code == "CONTRADICTORY_RSI"
    assert run.blocked is True


# --- run-record invariants --------------------------------------------------
def test_a_timeout_record_must_say_it_timed_out():
    with pytest.raises(ValidationError):
        AgentRun(agent="SCOUT", cycle_id="c", status="TIMEOUT")


def test_an_error_record_must_say_what_failed():
    with pytest.raises(ValidationError):
        AgentRun(agent="SCOUT", cycle_id="c", status="ERROR")


def test_a_record_cannot_name_a_model_and_claim_determinism():
    with pytest.raises(ValidationError):
        AgentRun(agent="ANALYST", cycle_id="c", status="OK", model="x", deterministic=True)


def test_the_status_and_role_vocabularies_are_fixed():
    assert AGENT_ROLES == ("SCOUT", "ANALYST", "SKEPTIC")
    assert RUN_STATUSES == ("OK", "BLOCKED", "SKIPPED", "ERROR", "TIMEOUT")


# --- the boundary that makes the package safe -------------------------------
FORBIDDEN = ("app.broker", "app.execution", "app.risk")


def _imports(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_no_agent_module_can_reach_a_broker_an_executor_or_the_risk_gate():
    """A11: the boundary is a property of the package, so a test can hold it."""

    offenders: list[str] = []
    for path in sorted(AGENTS_DIR.glob("*.py")):
        for module in _imports(path):
            if any(module == forbidden or module.startswith(forbidden + ".") for forbidden in FORBIDDEN):
                offenders.append(f"{path.name} imports {module}")

    assert not offenders, "agents must not be able to act or approve: " + "; ".join(offenders)


def test_the_package_exposes_contracts_and_the_runner_but_no_actions():
    import app.agents as package

    for name in ("Proposal", "Challenge", "Veto", "AgentRun", "run_agent"):
        assert hasattr(package, name)
    for forbidden in ("submit", "execute", "approve", "place_order"):
        assert not hasattr(package, forbidden)

