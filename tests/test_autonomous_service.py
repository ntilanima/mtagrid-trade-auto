"""Tests for the persistent autonomous trading service.

The service turns a registered, enabled account into a running supervised
engine worker, keeps it running across failures and process restarts, and halts
it when the operator disables autonomous trading.

A fake supervisor stands in for the real one so these tests stay fast and
deterministic; the real supervisor is covered by tests/test_engine_supervisor.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.autonomous.service import AutonomousTradingService
from app.engines.service import EngineService
from app.engines.state import EngineState
from app.engines.supervisor import SupervisorError
from app.engines.wiring import BLOCKED_START_PREFIX


@dataclass
class FakeSupervisor:
    """A minimal stand-in for EngineSupervisor, recording every call."""

    alive: dict[str, bool] = field(default_factory=dict)
    started: list[str] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)
    restarted: list[str] = field(default_factory=list)
    fail_start: str | None = None
    fail_stop: str | None = None
    fail_restart: str | None = None
    #: Whether ``fail_start`` means a configuration block or a real failure.
    block_start: bool = False

    def live(self, engine_id: str) -> bool:
        return bool(self.alive.get(engine_id, False))

    def start_engine(self, engine_id: str) -> None:
        if self.fail_start == engine_id:
            raise SupervisorError(
                "the engine cannot start: cTrader execution is disabled",
                code="CTRADER_EXECUTION_DISABLED",
                blocked=self.block_start,
            )
        self.started.append(engine_id)
        self.alive[engine_id] = True

    def stop_engine(self, engine_id: str, *, reason: str = "operator") -> None:
        if self.fail_stop == engine_id:
            raise RuntimeError(f"cannot stop {engine_id}")
        self.stopped.append(engine_id)
        self.alive[engine_id] = False

    def restart_engine(self, engine_id: str) -> None:
        if self.fail_restart == engine_id:
            raise RuntimeError(f"cannot restart {engine_id}")
        self.restarted.append(engine_id)
        self.alive[engine_id] = True

    def status(self) -> dict:
        return {
            "engines": [],
            "running": len([v for v in self.alive.values() if v]),
            "errors": 0,
            "stale": 0,
            "generated_at": "2026-01-01T00:00:00+00:00",
        }


def _make_service(supervisor: FakeSupervisor | None = None) -> AutonomousTradingService:
    service = AutonomousTradingService(
        supervisor=supervisor or FakeSupervisor(), service=EngineService()
    )
    return service

def _register_engine(
    service: AutonomousTradingService,
    account_id: str,
    *,
    execution_mode: str = "demo",
    account_enabled: bool = True,
    desired_state: str = EngineState.STOPPED,
) -> str:
    from app.accounts import AccountService

    accounts = AccountService()
    account = accounts.create_account(
        {
            "name": f"account {account_id}",
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": execution_mode,
            "is_enabled": account_enabled,
            "symbols": ["EURUSD"],
            "timeframes": ["H1"],
        }
    )
    engine = accounts.register_engine(account["id"])
    if desired_state != EngineState.STOPPED:
        service.service.set_desired(engine["engine_id"], desired_state)
    return engine["engine_id"]



def test_reconcile_starts_every_enabled_engine(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)

    report = service.reconcile()

    assert len(report["started"]) == 1, report
    assert report["started"][0]["engine_id"] == engine_id
    assert engine_id in supervisor.started
    assert supervisor.live(engine_id)


def test_reconcile_is_idempotent_and_does_not_restart_live_engines(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)

    service.reconcile()
    service.reconcile()

    assert supervisor.started == [engine_id], supervisor.started


def test_reconcile_skips_accounts_without_autonomous_enablement(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    _register_engine(service, "acc-1", desired_state=EngineState.STOPPED)

    report = service.reconcile()

    assert report["started"] == []
    assert len(report["skipped"]) == 1
    assert supervisor.started == []


def test_reconcile_skips_disabled_execution_mode(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    _register_engine(
        service, "acc-1", execution_mode="disabled", desired_state=EngineState.RUNNING
    )

    report = service.reconcile()

    assert report["started"] == []
    assert len(report["skipped"]) == 1
    assert "execution mode disabled" in report["skipped"][0]["reason"]


def test_reconcile_skips_disabled_account(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    _register_engine(
        service, "acc-1", account_enabled=False, desired_state=EngineState.RUNNING
    )

    report = service.reconcile()

    assert report["started"] == []
    assert len(report["skipped"]) == 1
    #: Disabling an account also disables its execution mode, so the first
    #: unmet precondition reported is "execution mode disabled".  Either code
    #: correctly says "this account cannot trade".
    assert "disabled" in report["skipped"][0]["reason"]



def test_reconcile_reports_a_configuration_block_separately(clean_db):
    """A missing approval is reported as blocked, never as a service failure."""

    supervisor = FakeSupervisor(block_start=True)
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)
    supervisor.fail_start = engine_id

    report = service.reconcile()

    assert [row["engine_id"] for row in report["blocked"]] == [engine_id]
    assert report["failed"] == []
    assert report["started"] == []
    assert supervisor.started == []


def test_health_check_does_not_retry_a_blocked_engine(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)
    service.service.transition(
        engine_id, EngineState.STARTING, desired=EngineState.RUNNING
    )
    service.service.transition(
        engine_id,
        EngineState.STOPPED,
        desired=EngineState.RUNNING,
        pause_reason=(
            f"{BLOCKED_START_PREFIX}CTRADER_EXECUTION_DISABLED: cTrader execution "
            "is disabled"
        ),
        release_owner=True,
    )

    report = service.health_check()

    assert report["restarted"] == []
    assert [row["engine_id"] for row in report["blocked_left"]] == [engine_id]
    assert supervisor.started == []
    assert supervisor.restarted == []


def test_enable_account_starts_the_engine(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.STOPPED)
    account_id = service.service.get(engine_id)["account_id"]

    result = service.enable_account(account_id)

    assert result["desired_state"] == EngineState.RUNNING
    assert engine_id in supervisor.started
    assert supervisor.live(engine_id)


def test_enable_account_survives_a_restart(clean_db):
    """desired_state=RUNNING persists; reconcile re-arms the engine after restart."""
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)

    # Simulate a restart: the worker is gone but desired_state survives.
    supervisor.alive[engine_id] = False

    report = service.reconcile()

    assert len(report["started"]) == 1
    assert engine_id in supervisor.started


def test_disable_account_stops_the_engine(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)
    account_id = service.service.get(engine_id)["account_id"]
    service.reconcile()  # start it

    result = service.disable_account(account_id)

    assert result["desired_state"] == EngineState.STOPPED
    assert engine_id in supervisor.stopped
    assert not supervisor.live(engine_id)


def test_health_check_restarts_failed_engine_with_running_intent(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)

    # Drive the durable record to RUNNING then ERROR without touching intent
    # (the fake supervisor does not model the DB, so we do it here).
    service.service.transition(
        engine_id, EngineState.STARTING, desired=EngineState.RUNNING
    )
    service.service.transition(engine_id, EngineState.RUNNING)
    service.service.transition(engine_id, EngineState.ERROR)  # intent preserved

    report = service.health_check()

    assert len(report["restarted"]) == 1, report
    assert report["restarted"][0]["engine_id"] == engine_id
    assert engine_id in supervisor.restarted


def test_health_check_leaves_healthy_waiting_engine_alone(clean_db):
    """Waiting is not failure: an engine with no setup is left running."""
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)
    service.reconcile()

    report = service.health_check()

    assert report["restarted"] == []
    assert report["failed_left"] == []
    assert supervisor.live(engine_id)


def test_health_check_does_not_restart_stopped_intent(clean_db):
    """An account the operator stopped must not be re-armed by recovery."""
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    _register_engine(service, "acc-1", desired_state=EngineState.STOPPED)

    report = service.health_check()

    assert report["restarted"] == []
    assert supervisor.started == []


def test_multiple_accounts_are_started_independently(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    first = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)
    second = _register_engine(service, "acc-2", desired_state=EngineState.RUNNING)

    report = service.reconcile()

    assert len(report["started"]) == 2
    assert set(supervisor.started) == {first, second}


def test_status_reports_per_engine_state(clean_db):
    supervisor = FakeSupervisor()
    service = _make_service(supervisor)
    engine_id = _register_engine(service, "acc-1", desired_state=EngineState.RUNNING)
    service.reconcile()

    status = service.status()

    assert status["enabled"] is True
    assert len(status["engines"]) == 1
    assert status["engines"][0]["engine_id"] == engine_id
    assert status["engines"][0]["desired_state"] == EngineState.RUNNING
    assert status["engines"][0]["live"] is True
    #: Per-engine liveness, independent of whether the monitor task has started.
    assert status["running_count"] == 1

