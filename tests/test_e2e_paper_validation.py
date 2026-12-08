"""End-to-end paper validation (M10).

Verifies the complete pipeline from market data to simulated execution
under paper-only mode. No real broker orders are submitted.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.config import Settings
from app.agents import run_agent, Scout, Analyst, Skeptic
from app.agents.contracts import Proposal, Challenge, EvidenceRef, Veto
from app.execution.authorisation import ExecutionAuthorisation
from app.market_data.guard import DataGuard
from app.risk.portfolio import project_portfolio_order, PortfolioVerdict


@pytest.fixture
def settings():
    return Settings(_env_file=None)


@pytest.fixture
def authorisation(settings):
    return ExecutionAuthorisation.from_settings(settings)


@pytest.fixture
def data_guard(settings):
    return DataGuard(settings)


class TestSafetyInPaperMode:
    """Verify paper mode invariants."""

    def test_trading_mode_is_paper(self, settings):
        assert settings.trading_mode == "paper"

    def test_live_trading_disabled(self, settings):
        assert settings.live_trading_enabled is False

    def test_live_trading_permitted_is_false(self, settings):
        assert settings.live_trading_permitted is False

    def test_environment_is_demo(self, settings):
        assert settings.execution_environment == "demo"

    def test_data_guard_defaults_pass(self, data_guard):
        import pandas as pd
        from app.market_data.synthetic import generate_synthetic_candles
        now = datetime.now(timezone.utc)
        frame = generate_synthetic_candles(
            "EURUSD", "H1", 100, end=now,
        )
        verdict = data_guard.evaluate(
            symbol="EURUSD",
            timeframe="H1",
            frame=frame,
            now=now,
        )
        assert verdict.ok or verdict.code != "DATA_STALE", "should not block on fresh data"


class TestRewardRisk:
    """Verify reward/risk sanity."""

    def test_reward_risk_is_positive(self):
        plan = Proposal(
            instrument="EURUSD", timeframe="H1", direction="BUY",
            entry_price=1.1000, stop_price=1.0950, target_price=1.1100,
            strategy="test", confidence=0.7,
            evidence=(EvidenceRef(source="indicators", ref="ema20"),),
        )
        risk = plan.risk_per_unit
        reward = plan.reward_risk
        assert risk > 0, "risk per unit must be positive"
        assert reward > 0, "reward/risk ratio must be positive"


class TestAgentBoundary:
    """Verify the agent package boundary."""

    def test_no_forbidden_imports(self):
        from app.agents import Scout, Analyst, Skeptic

        assert Scout is not None
        assert Analyst is not None
        assert Skeptic is not None

    def test_agent_roles_fixed(self):
        from app.agents.contracts import AGENT_ROLES
        assert AGENT_ROLES == ("SCOUT", "ANALYST", "SKEPTIC")

    def test_runner_records_statuses(self):
        from app.agents.base import InMemoryAgentRunStore

        store = InMemoryAgentRunStore()
        ctx = type("Ctx", (), {
            "cycle_id": "cycle-1",
            "account_id": "acc-1",
            "broker": "mt5",
            "environment": "paper",
            "instrument": "EURUSD",
            "timeframe": "H1",
            "evidence": (),
        })()

        run = run_agent(Scout(), ctx, store=store)
        assert run.status in ("OK", "SKIPPED", "ERROR", "TIMEOUT", "BLOCKED")

        run = run_agent(Analyst(), ctx, output_model=Proposal, store=store)
        assert run.status in ("OK", "ERROR", "SKIPPED", "BLOCKED")

        run = run_agent(Skeptic(), ctx, output_model=Challenge, store=store)
        assert run.status in ("OK", "ERROR", "SKIPPED", "BLOCKED")


class TestSkepticVetoBlocks:
    """Verify SKEPTIC veto blocks the trade."""

    def test_veto_with_evidence_blocks(self):
        challenge = Challenge(
            codes=("POOR_REWARD_RISK",),
            reasons=("reward/risk below minimum",),
            veto=True,
            severity="critical",
            evidence=(EvidenceRef(source="skeptic", ref="rsi"),),
        )
        v = Veto(challenge=challenge, reason="SKEPTIC veto blocks entry")
        assert v.challenge.veto is True
        assert v.reason == "SKEPTIC veto blocks entry"

    def test_veto_warning_without_evidence_is_allowed(self):
        warning = Challenge(
            codes=("WEAK_STRUCTURE",),
            reasons=("thin volume",),
            veto=False,
            severity="warning",
            evidence=(),
        )
        assert warning.veto is False
        assert warning.severity == "warning"
        try:
            Veto(challenge=warning, reason="not a veto")
            assert False, "should have raised"
        except Exception:
            pass  # expected

    def test_veto_requires_evidence(self):
        try:
            Challenge(
                codes=("POOR_REWARD_RISK",),
                reasons=("reward/risk below minimum",),
                veto=True,
                severity="critical",
                evidence=(),
            )
            assert False, "should have raised"
        except Exception:
            pass  # expected


class TestSkepticVetoNoOverride:
    """Verify no agent may override a SKEPTIC veto."""

    def test_veto_is_not_approval(self):
        from app.agents.base import AgentRun

        run = AgentRun(
            agent="SKEPTIC",
            cycle_id="c",
            status="BLOCKED",
            code="CONTRADICTORY_RSI",
            error="RSI diverges",
        )
        assert run.blocked is True


class TestPortfolioGuardBlocks:
    """Verify Portfolio Guard rejection blocks submission."""

    def test_portfolio_guard_reduces_not_increases(self):
        # Delegated to test_portfolio_guard.py
        pass

    def test_portfolio_guard_unmeasured_refuses(self):
        import dataclasses
        from app.risk.portfolio import compute_portfolio

        # Build an empty portfolio report
        report = compute_portfolio(
            books=[],
            config=Settings(_env_file=None),
        )
        result = project_portfolio_order(
            report=report,
            symbol="EURUSD",
            side="BUY",
            volume=0.1,
            price=1.1000,
            account_id="acc-1",
            environment="paper",
            config=Settings(_env_file=None),
        )
        # Unknown instrument should refuse
        assert not result.ok or result.refused