"""The supervisor: control, isolation, duplicates and emergency stop."""

from __future__ import annotations

import threading

import pytest

from app.accounts import AccountService
from app.broker.errors import BrokerNotConfigured
from app.engines.service import EngineService
from app.engines.state import EngineState
from app.engines.supervisor import EngineSupervisor, SupervisorError
from app.engines.wiring import BLOCKED_START_PREFIX


class ManualThread:
    """A thread that is 'alive' until joined, so tests own all concurrency."""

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


class FakeWorker:
    def __init__(self, engine, account, service=None) -> None:
        self.engine = engine
        self.account = account
        self.service = service
        self.startups = 0
        self.shutdowns = 0
        self.ticks = 0
        self.fail_tick: Exception | None = None
        self.fail_startup: Exception | None = None
        self.position_closes = 0
        self.policy_stop: dict | None = None

    def startup(self):
        self.startups += 1
        if self.fail_startup is not None:
            raise self.fail_startup
        return {
            "engine_id": self.engine["engine_id"],
            "started": True,
            "reconcile_status": "reconciled: 0 position(s)",
            "entries_blocked": False,
        }

    def tick(self):
        self.ticks += 1
        if self.fail_tick is not None:
            raise self.fail_tick
        if self.service is not None:
            # Mimic EngineWorker: a tick is a heartbeat.
            self.service.heartbeat(self.engine["engine_id"], tick=True)
        return {
            "engine_id": self.engine["engine_id"],
            "ticks": self.ticks,
            "policy_stop": self.policy_stop,
        }

    def shutdown(self):
        self.shutdowns += 1


class Workers:
    def __init__(self) -> None:
        self.created: list[FakeWorker] = []
        self.fail_startup: Exception | None = None

    def __call__(self, engine, account, service):
        worker = FakeWorker(engine, account, service)
        if self.fail_startup is not None:
            worker.fail_startup = self.fail_startup
        self.created.append(worker)
        return worker


def _engine(name="Engine", mode="paper") -> dict:
    accounts = AccountService()
    account = accounts.create_account(
        {"name": name, "broker": "ctrader", "environment": "demo", "execution_mode": mode}
    )
    return accounts.register_engine(account["id"])


def _supervisor(factory=None) -> EngineSupervisor:
    return EngineSupervisor(
        EngineService(owner="test:1"),
        worker_factory=factory or Workers(),
        tick_interval_seconds=3600,
        thread_factory=ManualThread,
    )


def test_start_claims_transitions_and_runs_one_worker(clean_db):
    engine = _engine()
    factory = Workers()
    supervisor = _supervisor(factory)

    record = supervisor.start_engine(engine["engine_id"])

    assert record["state"] == EngineState.RUNNING
    assert record["desired_state"] == "RUNNING"
    assert record["owner"] == "test:1"
    assert record["started_at"]
    assert record["startup"]["started"] is True
    assert factory.created[0].startups == 1
    assert supervisor.live(engine["engine_id"]) is True


def test_a_second_start_is_refused(clean_db):
    engine = _engine()
    supervisor = _supervisor()
    supervisor.start_engine(engine["engine_id"])

    with pytest.raises(SupervisorError) as excinfo:
        supervisor.start_engine(engine["engine_id"])
    assert excinfo.value.code == "ENGINE_ALREADY_RUNNING"


def test_a_disabled_account_is_never_started(clean_db):
    engine = _engine(name="Disabled", mode="disabled")
    factory = Workers()
    with pytest.raises(SupervisorError) as excinfo:
        _supervisor(factory).start_engine(engine["engine_id"])
    assert excinfo.value.code == "ENGINE_DISABLED"
    assert factory.created == []


def test_a_failed_startup_leaves_error_and_no_thread(clean_db):
    engine = _engine()
    factory = Workers()
    factory.fail_startup = RuntimeError("the gateway is down")
    supervisor = _supervisor(factory)

    with pytest.raises(SupervisorError):
        supervisor.start_engine(engine["engine_id"])

    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.ERROR
    assert "the gateway is down" in record["last_error"]
    assert supervisor.live(engine["engine_id"]) is False


def test_a_configuration_refusal_leaves_the_engine_stopped_and_blocked(clean_db):
    """A missing approval is not a crash and must not consume the retry budget.

    ``CTRADER_EXECUTION_ENABLED=false`` is the deployment's default: a demo
    cTrader engine whose adapter cannot be built is *blocked*, not broken.  The
    record keeps the operator's intent, names the reason, and releases the claim
    so a corrected deployment can start it.
    """

    engine = _engine(mode="demo")
    factory = Workers()
    factory.fail_startup = BrokerNotConfigured(
        "cTrader execution is disabled. It needs a separate Spotware approval "
        "for the orders scope and CTRADER_EXECUTION_ENABLED=true.",
        code="CTRADER_EXECUTION_DISABLED",
    )
    supervisor = _supervisor(factory)

    with pytest.raises(SupervisorError) as excinfo:
        supervisor.start_engine(engine["engine_id"])

    assert excinfo.value.code == "CTRADER_EXECUTION_DISABLED"
    assert excinfo.value.blocked is True
    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.STOPPED
    assert record["desired_state"] == EngineState.RUNNING
    assert record["pause_reason"].startswith(
        f"{BLOCKED_START_PREFIX}CTRADER_EXECUTION_DISABLED:"
    )
    assert "cTrader execution is disabled" in record["pause_reason"]
    assert "cTrader execution is disabled" in record["last_error"]
    assert record["owner"] == ""
    assert supervisor.live(engine["engine_id"]) is False


def test_a_deliberate_start_clears_a_previous_block(clean_db):
    engine = _engine(mode="demo")
    factory = Workers()
    supervisor = _supervisor(factory)
    factory.fail_startup = BrokerNotConfigured(
        "the MT5 bridge is not configured", code="BROKER_NOT_CONFIGURED"
    )
    with pytest.raises(SupervisorError):
        supervisor.start_engine(engine["engine_id"])

    factory.fail_startup = None
    started = supervisor.start_engine(engine["engine_id"])

    assert started["state"] == EngineState.RUNNING
    assert started["pause_reason"] == ""
    assert started["last_error"] == ""


def test_pause_stops_the_loop_and_resume_starts_a_fresh_one(clean_db):
    engine = _engine()
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(engine["engine_id"])

    paused = supervisor.pause_engine(engine["engine_id"], reason="operator")
    assert paused["state"] == EngineState.PAUSED
    assert paused["desired_state"] == "PAUSED"
    assert supervisor.live(engine["engine_id"]) is False
    assert factory.created[0].shutdowns == 0  # pausing keeps the worker for resume

    resumed = supervisor.resume_engine(engine["engine_id"])
    assert resumed["state"] == EngineState.RUNNING
    # The worker was dropped on pause, so resume reconnects and reconciles: the
    # honest recovery path rather than a stale session.
    assert len(factory.created) == 2
    assert factory.created[1].startups == 1


def test_stop_closes_the_worker_and_never_a_position(clean_db):
    engine = _engine()
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(engine["engine_id"])

    stopped = supervisor.stop_engine(engine["engine_id"], reason="operator")

    assert stopped["state"] == EngineState.STOPPED
    assert stopped["owner"] == ""
    assert stopped["stopped_at"]
    worker = factory.created[0]
    assert worker.shutdowns == 1
    assert worker.position_closes == 0


def test_a_policy_stop_pauses_the_engine_and_halts_its_account(clean_db):
    engine = _engine()
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(engine["engine_id"])
    factory.created[0].policy_stop = {
        "code": "DAILY_LOSS_LIMIT",
        "message": "realised -120.00 today against a 100.00 limit",
    }

    supervisor.run_once(engine["engine_id"])

    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.PAUSED
    assert record["desired_state"] == "PAUSED"
    assert record["pause_reason"].startswith("DAILY_LOSS_LIMIT")

    from app.execution.control import DatabaseExecutionControl

    halted = DatabaseExecutionControl().load(f"account:{engine['account_id']}")
    assert halted.halted is True
    assert "DAILY_LOSS_LIMIT" in halted.halt_reason


def test_a_policy_pause_can_be_resumed_by_an_operator(clean_db):
    engine = _engine()
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(engine["engine_id"])
    factory.created[0].policy_stop = {"code": "MAX_DRAWDOWN", "message": "below floor"}
    supervisor.run_once(engine["engine_id"])

    # Resuming is allowed; the account halt is released separately, so a resume
    # cannot quietly re-enable orders.
    resumed = supervisor.resume_engine(engine["engine_id"])
    assert resumed["state"] == EngineState.RUNNING
    from app.execution.control import DatabaseExecutionControl

    assert DatabaseExecutionControl().load(f"account:{engine['account_id']}").halted is True


def test_an_errored_engine_can_be_stopped_and_restarted(clean_db):
    engine = _engine()
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(engine["engine_id"])
    factory.created[0].fail_tick = RuntimeError("boom")
    with pytest.raises(SupervisorError):
        supervisor.run_once(engine["engine_id"])

    stopped = supervisor.stop_engine(engine["engine_id"], reason="operator")
    assert stopped["state"] == EngineState.STOPPED
    assert stopped["owner"] == ""

    restarted = supervisor.start_engine(engine["engine_id"])
    assert restarted["state"] == EngineState.RUNNING
    assert len(factory.created) == 2


def test_restart_stops_then_starts_the_same_identity(clean_db):
    engine = _engine()
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(engine["engine_id"])

    record = supervisor.restart_engine(engine["engine_id"])

    assert record["state"] == EngineState.RUNNING
    assert len(factory.created) == 2
    assert factory.created[0].shutdowns == 1


def test_one_engine_failing_does_not_stop_another(clean_db):
    first = _engine(name="First")
    second = _engine(name="Second")
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(first["engine_id"])
    supervisor.start_engine(second["engine_id"])

    factory.created[0].fail_tick = RuntimeError("boom")
    with pytest.raises(SupervisorError):
        supervisor.run_once(first["engine_id"])

    assert EngineService().get(first["engine_id"])["state"] == EngineState.ERROR
    assert EngineService().get(second["engine_id"])["state"] == EngineState.RUNNING
    assert supervisor.run_once(second["engine_id"])["ticks"] == 1


def test_the_loop_marks_error_and_stops_itself_on_a_failure(clean_db):
    engine = _engine()
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(engine["engine_id"])
    worker = factory.created[0]
    worker.fail_tick = RuntimeError("tick exploded")
    stop = threading.Event()

    supervisor._loop(engine["engine_id"], worker, stop)  # noqa: SLF001

    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.ERROR
    assert "tick exploded" in record["last_error"]
    assert stop.is_set()


def test_emergency_stop_halts_the_switch_and_stops_every_engine(clean_db):
    first = _engine(name="One")
    second = _engine(name="Two")
    supervisor = _supervisor()
    supervisor.start_engine(first["engine_id"])
    supervisor.start_engine(second["engine_id"])

    result = supervisor.emergency_stop("operator pressed the button")

    assert result["halted"] is True
    assert set(result["stopped"]) == {first["engine_id"], second["engine_id"]}
    for engine in (first, second):
        assert EngineService().get(engine["engine_id"])["state"] == EngineState.STOPPED
    from app.execution.control import DatabaseExecutionControl

    assert DatabaseExecutionControl().load().halted is True


def test_emergency_stop_also_clears_a_foreign_running_record(clean_db):
    engine = _engine()
    other = EngineService(owner="host-other:5")
    other.claim(engine["engine_id"])
    other.transition(engine["engine_id"], EngineState.STARTING)
    other.transition(engine["engine_id"], EngineState.RUNNING)

    EngineSupervisor(EngineService(owner="me:1"), worker_factory=Workers()).emergency_stop(
        "stop everything"
    )

    assert EngineService().get(engine["engine_id"])["state"] == EngineState.STOPPED


def test_status_reports_live_threads_and_staleness(clean_db):
    engine = _engine()
    supervisor = _supervisor()
    supervisor.start_engine(engine["engine_id"])
    supervisor.run_once(engine["engine_id"])

    status = supervisor.status()
    assert status["running"] == 1
    entry = next(e for e in status["engines"] if e["engine_id"] == engine["engine_id"])
    assert entry["thread_alive"] is True
    assert entry["ticks"] == 1
    assert "ENGINE_RUNNER=process" in status["runner"]


def test_reconcile_requires_a_live_worker(clean_db):
    engine = _engine()
    with pytest.raises(SupervisorError) as excinfo:
        _supervisor().reconcile_engine(engine["engine_id"])
    assert excinfo.value.code == "ENGINE_NOT_RUNNING"


def test_shutdown_stops_every_worker(clean_db):
    first = _engine(name="Shut one")
    second = _engine(name="Shut two")
    factory = Workers()
    supervisor = _supervisor(factory)
    supervisor.start_engine(first["engine_id"])
    supervisor.start_engine(second["engine_id"])

    supervisor.shutdown()

    assert all(worker.shutdowns == 1 for worker in factory.created)
    assert EngineService().get(first["engine_id"])["state"] == EngineState.STOPPED
