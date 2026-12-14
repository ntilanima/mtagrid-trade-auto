"""Process-per-engine: the spawner, the child runner and the supervisor wiring."""

from __future__ import annotations

import threading

import pytest

from app.accounts import AccountService
from app.broker.errors import BrokerNotConfigured
from app.engines import runner
from app.engines.process import ProcessHandle
from app.engines.service import EngineService
from app.engines.state import EngineState
from app.engines.supervisor import EngineSupervisor, SupervisorError


class FakeProcess:
    """A process that is alive until it is terminated."""

    def __init__(self) -> None:
        self.pid = 4321
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self._done = threading.Event()

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int | None:
        if self.returncode is not None:
            return self.returncode
        finished = self._done.wait(timeout)
        return self.returncode if finished else None

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0
        self._done.set()

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self._done.set()

    def exit_on_its_own(self, code: int = 1) -> None:
        self.returncode = code
        self._done.set()


class FakeProcessRunner:
    def __init__(self, *, fail_on_start: Exception | None = None) -> None:
        self.started: list[str] = []
        self.stopped: list[ProcessHandle] = []
        self.processes: dict[str, FakeProcess] = {}
        self.fail_on_start = fail_on_start

    def start(self, engine_id: str) -> ProcessHandle:
        if self.fail_on_start is not None:
            raise self.fail_on_start
        self.started.append(engine_id)
        process = FakeProcess()
        self.processes[engine_id] = process
        return ProcessHandle(engine_id=engine_id, process=process)

    def stop(self, handle: ProcessHandle, *, timeout: float = 10.0) -> int | None:
        self.stopped.append(handle)
        handle.process.terminate()
        return handle.process.poll()

    def alive(self, handle: ProcessHandle) -> bool:
        return handle.process.poll() is None


class ManualThread:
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


def _engine(mode="paper", name="Process account") -> dict:
    accounts = AccountService()
    account = accounts.create_account(
        {
            "name": name,
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": mode,
        }
    )
    return accounts.register_engine(account["id"])


def _supervisor(processes: FakeProcessRunner | None = None) -> EngineSupervisor:
    return EngineSupervisor(
        EngineService(owner="api:1"),
        runner="process",
        process_runner=processes or FakeProcessRunner(),
        thread_factory=ManualThread,
        process_stop_seconds=1,
    )



def test_process_start_spawns_and_hands_the_record_to_the_child(clean_db):
    engine = _engine()
    processes = FakeProcessRunner()
    supervisor = _supervisor(processes)

    record = supervisor.start_engine(engine["engine_id"])

    assert processes.started == [engine["engine_id"]]
    assert record["state"] == EngineState.STARTING
    assert record["desired_state"] == "RUNNING"
    # The API process must not hold the claim: the child does.
    assert record["owner"] == ""
    assert record["startup"]["runner"] == "process"
    assert supervisor.live(engine["engine_id"]) is True


def test_a_disabled_account_is_refused_before_any_process(clean_db):
    engine = _engine(mode="disabled")
    processes = FakeProcessRunner()

    with pytest.raises(SupervisorError) as excinfo:
        _supervisor(processes).start_engine(engine["engine_id"])

    assert excinfo.value.code == "ENGINE_DISABLED"
    assert processes.started == []


def test_a_failed_spawn_leaves_error_and_no_handle(clean_db):
    engine = _engine()
    processes = FakeProcessRunner(fail_on_start=OSError("no such executable"))
    supervisor = _supervisor(processes)

    with pytest.raises(SupervisorError) as excinfo:
        supervisor.start_engine(engine["engine_id"])

    assert excinfo.value.code == "ENGINE_PROCESS_START_FAILED"
    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.ERROR
    assert "no such executable" in record["last_error"]
    assert supervisor.live(engine["engine_id"]) is False


def test_pause_writes_the_intent_then_stops_the_child(clean_db):
    engine = _engine()
    processes = FakeProcessRunner()
    supervisor = _supervisor(processes)
    supervisor.start_engine(engine["engine_id"])
    # The child reports itself RUNNING in production; emulate that here.
    EngineService().transition(engine["engine_id"], EngineState.RUNNING)

    paused = supervisor.pause_engine(engine["engine_id"], reason="operator")

    assert paused["state"] == EngineState.PAUSED
    assert paused["desired_state"] == "PAUSED"
    assert paused["pause_reason"] == "operator"
    assert processes.stopped and processes.stopped[0].engine_id == engine["engine_id"]
    assert supervisor.live(engine["engine_id"]) is False


def test_resume_spawns_a_fresh_process(clean_db):
    engine = _engine()
    processes = FakeProcessRunner()
    supervisor = _supervisor(processes)
    supervisor.start_engine(engine["engine_id"])
    EngineService().transition(engine["engine_id"], EngineState.RUNNING)
    supervisor.pause_engine(engine["engine_id"])

    resumed = supervisor.resume_engine(engine["engine_id"])

    assert resumed["state"] == EngineState.STARTING
    assert len(processes.started) == 2


def test_stop_terminates_and_releases_the_record(clean_db):
    engine = _engine()
    processes = FakeProcessRunner()
    supervisor = _supervisor(processes)
    supervisor.start_engine(engine["engine_id"])

    stopped = supervisor.stop_engine(engine["engine_id"], reason="operator")

    assert stopped["state"] == EngineState.STOPPED
    assert stopped["owner"] == ""
    assert processes.processes[engine["engine_id"]].terminated is True


def test_a_child_that_exits_on_its_own_becomes_error(clean_db):
    engine = _engine()
    processes = FakeProcessRunner()
    supervisor = _supervisor(processes)
    supervisor.start_engine(engine["engine_id"])
    handle = ProcessHandle(
        engine_id=engine["engine_id"], process=processes.processes[engine["engine_id"]]
    )
    processes.processes[engine["engine_id"]].exit_on_its_own(1)

    supervisor._watch_process(engine["engine_id"], handle)  # noqa: SLF001

    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.ERROR
    assert "exited unexpectedly" in record["last_error"]
    assert "code 1" in record["last_error"]


def test_ticking_in_the_api_process_is_refused(clean_db):
    engine = _engine()
    supervisor = _supervisor()
    supervisor.start_engine(engine["engine_id"])

    with pytest.raises(SupervisorError) as excinfo:
        supervisor.run_once(engine["engine_id"])
    assert excinfo.value.code == "ENGINE_PROCESS_MODE"

    with pytest.raises(SupervisorError) as excinfo:
        supervisor.reconcile_engine(engine["engine_id"])
    assert excinfo.value.code == "ENGINE_PROCESS_MODE"


def test_shutdown_stops_every_child(clean_db):
    first = _engine()
    second = _engine(name="Second process account")
    processes = FakeProcessRunner()
    supervisor = _supervisor(processes)
    supervisor.start_engine(first["engine_id"])
    supervisor.start_engine(second["engine_id"])

    supervisor.shutdown()

    assert len(processes.stopped) == 2
    assert EngineService().get(first["engine_id"])["state"] == EngineState.STOPPED
    assert EngineService().get(second["engine_id"])["state"] == EngineState.STOPPED


def test_status_reports_process_mode(clean_db):
    engine = _engine()
    supervisor = _supervisor()
    supervisor.start_engine(engine["engine_id"])

    status = supervisor.status()

    assert status["runner"] == "process-per-engine"
    entry = status["engines"][0]
    assert entry["thread_alive"] is True
    assert entry["worker_alive"] is True



# --- the child runner -----------------------------------------------------


class Worker:
    def __init__(self, *, fail: bool = False, policy: dict | None = None) -> None:
        self.fail = fail
        self.policy = policy
        self.ticks = 0
        self.shutdowns = 0
        self.startups = 0

    def startup(self):
        self.startups += 1
        return {"entries_blocked": False}

    def tick(self):
        if self.fail:
            raise RuntimeError("data provider died")
        self.ticks += 1
        return {"policy_stop": self.policy}

    def shutdown(self):
        self.shutdowns += 1


def _ready_engine(mode="paper") -> dict:
    engine = _engine(mode)
    EngineService().transition(
        engine["engine_id"], EngineState.STARTING, desired=EngineState.RUNNING
    )
    return engine


def test_the_runner_refuses_to_start_without_an_operator_request(clean_db):
    engine = _engine()

    code = runner.run(engine["engine_id"], factory=lambda *a: Worker())

    assert code == runner.EXIT_REFUSED
    assert EngineService().get(engine["engine_id"])["state"] == EngineState.STOPPED


def test_the_runner_refuses_an_engine_owned_elsewhere(clean_db):
    engine = _ready_engine()
    EngineService(owner="other-host:9").claim(engine["engine_id"])

    code = runner.run(
        engine["engine_id"],
        service=EngineService(owner="child:1"),
        factory=lambda *a: Worker(),
    )

    assert code == runner.EXIT_REFUSED


def test_the_runner_ticks_and_stops_when_the_intent_changes(clean_db):
    engine = _ready_engine()
    worker = Worker()
    stop = threading.Event()

    def fake_sleep(_seconds):
        # The operator stops the engine between ticks.
        EngineService().set_desired(engine["engine_id"], "STOPPED")
        stop.set()

    code = runner.run(
        engine["engine_id"],
        service=EngineService(owner="child:1"),
        factory=lambda *a: worker,
        sleep=fake_sleep,
        stop_event=stop,
    )

    assert code == runner.EXIT_OK
    assert worker.ticks == 1
    assert worker.shutdowns == 1


def test_the_runner_pauses_and_halts_the_account_on_a_policy(clean_db):
    engine = _ready_engine()
    worker = Worker(policy={"code": "DAILY_LOSS_LIMIT", "message": "lost 120"})

    code = runner.run(
        engine["engine_id"],
        service=EngineService(owner="child:1"),
        factory=lambda *a: worker,
        max_ticks=1,
    )

    assert code == runner.EXIT_OK
    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.PAUSED
    assert record["pause_reason"].startswith("DAILY_LOSS_LIMIT")
    from app.execution.control import DatabaseExecutionControl

    assert (
        DatabaseExecutionControl().load(f"account:{engine['account_id']}").halted is True
    )


def test_the_runner_marks_error_and_closes_the_session_on_a_failure(clean_db):
    engine = _ready_engine()
    worker = Worker(fail=True)

    code = runner.run(
        engine["engine_id"],
        service=EngineService(owner="child:1"),
        factory=lambda *a: worker,
        max_ticks=1,
    )

    assert code == runner.EXIT_WORKER_FAILED
    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.ERROR
    assert "data provider died" in record["last_error"]
    assert worker.shutdowns == 1


def test_the_runner_leaves_a_configuration_block_stopped_not_errored(clean_db):
    """A missing approval is a configuration answer, not a dead worker.

    The child must not record ``worker failed``: no retry can supply the
    Spotware orders-scope approval, so the record stays STOPPED with the reason
    and the operator's intent, and the API's process watcher sees a clean stop.
    """

    engine = _ready_engine()

    def refusing_factory(*_args):
        raise BrokerNotConfigured(
            "cTrader execution is disabled. It needs a separate Spotware "
            "approval for the orders scope and CTRADER_EXECUTION_ENABLED=true.",
            code="CTRADER_EXECUTION_DISABLED",
        )

    code = runner.run(
        engine["engine_id"],
        service=EngineService(owner="child:1"),
        factory=refusing_factory,
    )

    assert code == runner.EXIT_BLOCKED
    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.STOPPED
    assert record["desired_state"] == EngineState.RUNNING
    assert record["pause_reason"].startswith("blocked: CTRADER_EXECUTION_DISABLED:")
    assert "cTrader execution is disabled" in record["last_error"]
    assert record["owner"] == ""


def test_the_runner_reports_a_missing_record(clean_db):
    assert (
        runner.run("does-not-exist", factory=lambda *a: Worker())
        == runner.EXIT_RECORD_GONE
    )
