"""The automation readiness chip.

The guarantee under test: the chip is derived from the broker account scopes,
not from the kill switch alone and never from the paper ledger. A deployment
with paper enabled and no broker session is ``idle``, and a demo session never
makes a live scope ready.
"""

from __future__ import annotations

from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE, Settings
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.readiness import automation_readiness


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        execution_layer_enabled=True,
        execution_environment="demo",
        broker_routing="hybrid",
        hybrid_dual_execution=False,
        mt5_simulated=True,
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_credentials_present=True,
        ctrader_execution_simulated=True,
        live_trading_acknowledgement="",
    )
    values.update(overrides)
    return Settings(**values)


def live_config(**overrides) -> Settings:
    """A config forged into the full live conjunction, for readiness tests.

    ``model_copy`` is used deliberately: the subject here is ``readiness()``,
    not configuration validation (which has its own suite), and a production
    ``Settings`` would drag in PostgreSQL and host list requirements that have
    nothing to do with this unit.
    """

    from pydantic import SecretStr

    base = make_config(
        execution_environment="live",
        live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE,
    )
    values = dict(
        live_trading_enabled=True,
        app_env="production",
        api_auth_enabled=True,
        api_key=SecretStr("k" * 32),
    )
    values.update(overrides)
    return base.model_copy(update=values)


def readiness(config: Settings | None = None, **kwargs) -> dict:
    policy = ExecutionAuthorisation.from_settings(config or make_config())
    arguments = dict(
        authorisation=policy,
        halted=False,
        engine_connected=True,
        cycle_enabled=True,
        session_environments={"ctrader": "demo", "mt5": "demo"},
    )
    arguments.update(kwargs)
    return automation_readiness(**arguments)


def test_a_released_kill_switch_with_no_session_is_idle_not_ready():
    """The old chip said READY here, because it only read the kill switch."""

    result = readiness(engine_connected=False, session_environments={})

    assert result["state"] == "idle"
    assert result["label"] == "AUTOMATION IDLE"
    assert "NO_BROKER_SESSION" in result["reasons"]
    assert "NO_ROUTED_ACCOUNT" in result["reasons"]
    assert result["accounts"]["ready"] == []


def test_the_autotrade_opt_in_is_a_prerequisite():
    result = readiness(cycle_enabled=False)

    assert result["state"] == "idle"
    assert "AUTOTRADE_DISABLED" in result["reasons"]
    # The accounts are reachable; it is the opt-in that is missing.
    assert result["accounts"]["ready"] == ["ctrader_demo", "mt5_demo"]


def test_ready_names_the_accounts_that_can_actually_take_an_order():
    result = readiness()

    assert result["state"] == "ready"
    assert result["label"] == "AUTOMATION READY"
    assert result["accounts"]["ready"] == ["ctrader_demo", "mt5_demo"]
    assert "ctrader_demo" in result["detail"]
    assert result["paper_included"] is False


def test_paper_is_never_part_of_the_decision():
    """Paper availability cannot make automation ready, with or without a halt."""

    # Layer disabled: no broker scope can trade, but the paper ledger still is
    # available in the deployment. That must not read as readiness.
    result = readiness(make_config(execution_layer_enabled=False))

    assert result["state"] == "idle"
    assert result["accounts"]["ready"] == []
    assert "paper" not in result["accounts"]["ready"]
    assert "paper" not in result["accounts"]["blocked"]
    assert result["paper_included"] is False


def test_a_demo_session_never_makes_a_live_scope_ready():
    policy = ExecutionAuthorisation.from_settings(live_config())

    # Live is permitted by policy, but the session in hand is a demo one.
    result = readiness(authorisation=policy, session_environments={"ctrader": "demo"})

    assert result["accounts"]["blocked"]["ctrader_live"] == "NO_SESSION"
    assert "ctrader_live" not in result["accounts"]["ready"]
    assert result["accounts"]["ready"] == ["ctrader_demo"]


def test_a_live_scope_can_be_ready_when_the_session_is_live():
    policy = ExecutionAuthorisation.from_settings(live_config())

    result = readiness(
        authorisation=policy,
        session_environments={"ctrader": "live", "mt5": "live"},
    )

    assert result["state"] == "ready"
    assert result["accounts"]["ready"] == ["ctrader_live", "mt5_live"]


def test_an_unrouted_broker_is_blocked_even_when_permitted():
    result = readiness(make_config(broker_routing="mt5_only"))

    assert result["accounts"]["ready"] == ["mt5_demo"]
    assert result["accounts"]["blocked"]["ctrader_demo"] == "NOT_ROUTED"
    assert result["accounts"]["blocked"]["ctrader_live"] == "NOT_ROUTED"


def test_a_halt_outranks_every_other_condition():
    result = readiness(halted=True)

    assert result["state"] == "halted"
    assert result["label"] == "TRADING HALTED"
    assert result["halted"] is True


def test_a_locked_live_scope_never_reads_as_permitted():
    """A blocked reason must be actionable, not the demo permission echoed back."""

    result = readiness()

    assert result["accounts"]["blocked"]["ctrader_live"] == "LIVE_TRADING_LOCKED"
    assert result["accounts"]["blocked"]["mt5_live"] == "LIVE_TRADING_LOCKED"
    # The demo scope of the same broker is still ready, so the two are judged
    # independently rather than by one broker-wide verdict.
    assert result["accounts"]["ready"] == ["ctrader_demo", "mt5_demo"]


def test_blocked_reasons_are_never_a_permission_string():
    for config in (
        make_config(),
        make_config(broker_routing="mt5_only"),
        make_config(execution_layer_enabled=False),
    ):
        blocked = readiness(config)["accounts"]["blocked"].values()
        assert "PERMITTED" not in set(blocked)
        assert "AVAILABLE" not in set(blocked)
