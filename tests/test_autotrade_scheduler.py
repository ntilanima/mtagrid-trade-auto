"""The autotrade scheduler: a clock that bypasses no check.

The properties under test:

* it is **off** unless enabled, and enabling it does not trade on its own —
  readiness is re-evaluated every tick;
* a refusal is a normal outcome, a failure is contained, and neither ends the
  loop silently;
* the loop actually runs and actually stops.

Nothing here contacts a broker: the tick is injected, and the readiness path is
exercised through the same function the console chip reads.
"""

from __future__ import annotations

import asyncio

from app.config import Settings
from app.execution import scheduler as scheduler_module
from app.execution.scheduler import AutotradeScheduler, run_scheduled_cycle

from tests.test_autotrade import FakeEngine


def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        execution_layer_enabled=True,
        execution_environment="demo",
        broker_routing="hybrid",
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_credentials_present=True,
        ctrader_execution_simulated=True,
        ctrader_demo_autotrade_enabled=True,
    )
    values.update(overrides)
    return Settings(**values)


def test_the_scheduler_is_off_by_default(monkeypatch):
    monkeypatch.setattr(scheduler_module.settings, "autotrade_scheduler_enabled", False)
    idle = AutotradeScheduler(tick=lambda: {"reason": "NO_SIGNAL"}, interval_seconds=60)

    asyncio.run(idle.start())

    assert idle.enabled is False
    assert idle.running is False
    assert idle.status()["enabled"] is False


def test_a_tick_records_what_happened():
    scheduler = AutotradeScheduler(
        tick=lambda: {"executed": True, "orders_submitted": 1, "reason": "SUBMITTED"},
        interval_seconds=60,
        enabled=True,
    )

    scheduler.run_once()

    status = scheduler.status()
    assert status["ticks"] == 1
    assert status["last_reason"] == "SUBMITTED"
    assert status["last_orders"] == 1
    assert status["last_error"] is None
    assert status["last_run_at"]


def test_a_refusal_is_not_an_error():
    """A cycle that simply had nothing to do must not look like a failure."""

    scheduler = AutotradeScheduler(
        tick=lambda: {"executed": False, "orders_submitted": 0, "reason": "NO_SIGNAL"},
        enabled=True,
    )

    scheduler.run_once()

    assert scheduler.status()["failures"] == 0
    assert scheduler.status()["last_error"] is None


def test_a_failing_tick_is_contained_and_recorded():
    calls = {"n": 0}

    def explode():
        calls["n"] += 1
        raise RuntimeError("broker socket closed")

    scheduler = AutotradeScheduler(tick=explode, enabled=True)

    scheduler.run_once()
    scheduler.run_once()  # the loop survives the first failure

    status = scheduler.status()
    assert calls["n"] == 2
    assert status["ticks"] == 2
    assert status["failures"] == 2
    assert status["last_reason"] == "ERROR"
    assert "broker socket closed" in status["last_error"]


def test_the_loop_runs_then_stops():
    ticks = {"n": 0}

    def tick():
        ticks["n"] += 1
        return {"executed": False, "orders_submitted": 0, "reason": "NO_SIGNAL"}

    scheduler = AutotradeScheduler(tick=tick, interval_seconds=10, enabled=True)

    async def run_briefly():
        await scheduler.start()
        assert scheduler.running is True
        await asyncio.sleep(0.05)
        await scheduler.stop()
        return scheduler.running

    assert asyncio.run(run_briefly()) is False
    assert ticks["n"] >= 1


def test_a_scheduled_cycle_refuses_without_a_session(monkeypatch):
    """Readiness gates the loop, so no engine means no cycle attempt."""

    monkeypatch.setattr(scheduler_module.RUNTIME, "engine", None)

    result = run_scheduled_cycle(config())

    assert result["executed"] is False
    assert result["orders_submitted"] == 0
    assert result["reason"].startswith("NOT_READY")
    assert "NO_BROKER_SESSION" in result["reasons"]


def test_a_scheduled_cycle_targets_the_ready_broker(monkeypatch):
    """The tick names a broker, so it works on a hybrid deployment."""

    engine = FakeEngine()
    engine.adapters = {"ctrader": engine.adapters["ctrader"]}
    engine.adapters["ctrader"].environment = type("E", (), {"value": "demo"})()
    monkeypatch.setattr(scheduler_module.RUNTIME, "engine", engine)

    called = {}

    def fake_cycle(engine_arg, session, *, broker=None, config=None):
        called["broker"] = broker
        return {"executed": False, "orders_submitted": 0, "reason": "NO_SIGNAL"}

    monkeypatch.setattr(scheduler_module, "run_cycle", fake_cycle)
    # The readiness path reads the runtime's session state; give it one.
    monkeypatch.setattr(
        scheduler_module,
        "engine_state",
        lambda: {"connected": True, "environments": {"ctrader": "demo"}, "accounts": {}},
    )

    result = run_scheduled_cycle(config(broker_routing="ctrader_only"))

    assert called["broker"] == "ctrader"
    assert result["reason"] == "NO_SIGNAL"


def test_every_tick_maintains_open_positions(monkeypatch):
    """Break-even/trailing/time exits run on the clock, not on a manual call."""

    engine = FakeEngine()
    calls: list[tuple[str, str]] = []

    class Action:
        def to_dict(self):
            return {"broker": "ctrader", "action": "BREAK_EVEN"}

    def manage(broker, rules=None, *, now=None):
        calls.append(("manage", broker))
        return [Action()]

    def reconcile(broker, local_positions=None):
        calls.append(("reconcile", broker))

    engine.manage = manage
    engine.reconcile = reconcile
    monkeypatch.setattr(scheduler_module.RUNTIME, "engine", engine)
    monkeypatch.setattr(
        scheduler_module,
        "run_cycle",
        lambda *a, **k: {"executed": False, "orders_submitted": 0, "reason": "NO_SIGNAL"},
    )
    monkeypatch.setattr(
        scheduler_module,
        "engine_state",
        lambda: {"connected": True, "environments": {"ctrader": "demo"}, "accounts": {}},
    )

    run_scheduled_cycle(config(broker_routing="ctrader_only"))

    assert calls == [("manage", "ctrader"), ("reconcile", "ctrader")]
