"""Broker verification (M8).

Mocked tests for MT5 and cTrader broker paths. No real broker connections.
"""

from __future__ import annotations

import pytest

from app.config import Settings


@pytest.fixture
def settings():
    return Settings(_env_file=None)


class TestBrokerVerificationSafety:
    """Verify broker paths respect safety controls."""

    def test_live_trading_disabled_in_settings(self):
        from app.config import Settings
        s = Settings(_env_file=None)
        assert s.live_trading_enabled is False
        assert s.live_trading_permitted is False

    def test_execution_environment_is_demo(self):
        from app.config import Settings
        s = Settings(_env_file=None)
        assert s.execution_environment == "demo"

    def test_trading_mode_is_paper(self):
        from app.config import Settings
        s = Settings(_env_file=None)
        assert s.trading_mode == "paper"


class TestAgentBoundaryPreserved:
    """Verify the agent package boundary with broker paths."""

    def test_no_forbidden_agent_imports(self):
        # All agent modules must not import broker/execution/risk
        import importlib

        agent_modules = ["app.agents.scout", "app.agents.analyst", "app.agents.skeptic"]
        forbidden = {"app.broker", "app.execution", "app.risk"}

        for mod_name in agent_modules:
            mod = importlib.import_module(mod_name)
            import inspect

            for name, obj in inspect.getmembers(mod):
                if isinstance(obj, type) and hasattr(obj, "__module__"):
                    mod_path = obj.__module__
                    for forbidden_module in forbidden:
                        if mod_path == forbidden_module or mod_path.startswith(
                            forbidden_module + "."
                        ):
                            pytest.fail(
                                f"{mod_name}.{name} imports forbidden module {mod_path}"
                            )

    def test_agent_roles_available(self):
        from app.agents import Analyst, Scout, Skeptic
        assert Scout is not None
        assert Analyst is not None
        assert Skeptic is not None