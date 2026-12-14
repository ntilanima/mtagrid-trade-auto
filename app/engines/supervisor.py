"""One supervised worker per trading account.

M4's contract:

* **independence** — each engine has its own worker, state and error boundary;
  a failure is contained to that engine and never stops the others;
* **control** — start, pause, resume, stop, restart and emergency stop, each
  recorded durably before the in-memory thread is touched;
* **no duplicates** — one thread and one worker per engine in this process, and a
  durable ``owner`` claim so a second process refuses to drive the same account;
* **no silent resumption** — a restart marks previously running engines stopped
  (see :meth:`EngineService.recover`), so trading is never re-armed by a reboot;
* **stopping is not flattening** — :meth:`stop_engine` closes the session, never
  the broker's positions.

The runner is a dedicated thread per engine.  Process-level isolation (a systemd
unit or a child process per engine) is M7; this class is the seam for it: the
worker protocol and the control surface do not change.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping  # noqa: F401 - Mapping is used in checks
from datetime import UTC, datetime
from typing import Any

from app.config import settings
from app.engines.process import ProcessEngineRunner, ProcessHandle
from app.engines.service import EngineService
from app.engines.state import (
    EngineState,
    EngineStateError,
    EngineTransitionError,
)
from app.engines.wiring import (
    BLOCKED_START_PREFIX,
    is_configuration_refusal,
)
from app.observability import notifications

__all__ = ["EngineSupervisor", "SupervisorError", "supervisor"]

logger = logging.getLogger(__name__)


class SupervisorError(RuntimeError):
    """A control request cannot be honoured.

    ``blocked`` distinguishes a start refused by the deployment's configuration
    (a missing approval, bridge or credential) from a genuine engine failure.
    The autonomous service must not spend its crash-recovery budget re-trying
    the former: no retry can supply a setting or a stored secret.
    """

    code = "ENGINE_CONTROL_REFUSED"
    status_code = 409

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        blocked: bool = False,
    ) -> None:
        super().__init__(message)
        if code:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.blocked = bool(blocked)


WorkerFactory = Callable[[dict, dict, EngineService], Any]


class _Running:
    def __init__(self, worker: Any, stop: threading.Event, thread: threading.Thread) -> None:
        self.worker = worker
        self.stop = stop
        self.thread = thread
        self.started_at = datetime.now(UTC)


class EngineSupervisor:
    """Own the live workers and expose the control surface."""

    def __init__(
        self,
        service: EngineService | None = None,
        *,
        worker_factory: WorkerFactory | None = None,
        tick_interval_seconds: int | None = None,
        thread_factory: Callable[..., threading.Thread] | None = None,
        runner: str | None = None,
        process_runner: ProcessEngineRunner | None = None,
        process_stop_seconds: float | None = None,
        min_interval_seconds: int = 10,
    ) -> None:
        self.service = service or EngineService()
        self._factory = worker_factory or _default_worker_factory
        self._default_interval = int(tick_interval_seconds or 60)
        self._thread_factory = thread_factory or threading.Thread
        self._running: dict[str, _Running] = {}
        self._lock = threading.RLock()
        #: ``thread`` (default) keeps engines in this process; ``process`` gives
        #: each engine its own child process so a hard crash takes one account.
        chosen = (runner or getattr(settings, "engine_runner", "thread") or "thread").lower()
        self.runner = "process" if chosen == "process" else "thread"
        self._process_runner = process_runner or ProcessEngineRunner()
        self._processes: dict[str, ProcessHandle] = {}
        #: Production floor: an engine that ticks faster than this is almost
        #: certainly a misconfiguration. Drills and the soak harness lower it.
        self._min_interval = max(1, int(min_interval_seconds))
        self._process_stop_seconds = float(
            process_stop_seconds
            if process_stop_seconds is not None
            else getattr(settings, "engine_process_stop_seconds", 10.0)
        )

    @property
    def process_mode(self) -> bool:
        return self.runner == "process"

    # --- introspection -------------------------------------------------
    def live(self, engine_id: str) -> bool:
        if self.process_mode:
            with self._lock:
                handle = self._processes.get(engine_id)
            return bool(handle is not None and self._process_runner.alive(handle))
        with self._lock:
            record = self._running.get(engine_id)
            return bool(record and record.thread.is_alive())

    def status(self) -> dict[str, Any]:
        engines = self.service.list()
        now = datetime.now(UTC)
        for engine in engines:
            if self.process_mode:
                engine["thread_alive"] = self.live(engine["engine_id"])
                engine["worker_alive"] = engine["thread_alive"]
                engine["live_since"] = engine.get("started_at")
            else:
                with self._lock:
                    record = self._running.get(engine["engine_id"])
                engine["thread_alive"] = bool(record and record.thread.is_alive())
                engine["worker_alive"] = engine["thread_alive"]
                engine["live_since"] = (
                    None if record is None else record.started_at.isoformat()
                )
            last = engine.get("last_tick_at") or engine.get("started_at")
            stale_after = max(30, 3 * int(engine.get("interval_seconds") or 60))
            if last:
                try:
                    moment = datetime.fromisoformat(str(last))
                except ValueError:
                    moment = None
                if moment is not None:
                    if moment.tzinfo is None:
                        # SQLite hands back naive timestamps even for
                        # ``DateTime(timezone=True)``; they are UTC by contract.
                        moment = moment.replace(tzinfo=UTC)
                    age = (now - moment).total_seconds()
                    engine["seconds_since_tick"] = round(age, 1)
                    engine["stale"] = bool(
                        engine["thread_alive"] and age > stale_after
                    )
                else:  # pragma: no cover - defensive
                    engine["seconds_since_tick"] = None
                    engine["stale"] = False
            else:
                engine["seconds_since_tick"] = None
                engine["stale"] = False
        return {
            "engines": engines,
            "running": sum(1 for engine in engines if engine.get("thread_alive")),
            "errors": sum(1 for engine in engines if engine["state"] == EngineState.ERROR),
            "stale": sum(1 for engine in engines if engine.get("stale")),
            "owner": self.service.owner,
            "generated_at": now.isoformat(),
            "runner": "process-per-engine"
            if self.process_mode
            else "thread-per-engine (set ENGINE_RUNNER=process for isolation)",
        }

    # --- control -------------------------------------------------------
    def start_engine(self, engine_id: str) -> dict[str, Any]:
        engine = self.service.get(engine_id)
        with self._lock:
            if engine_id in self._running and self._running[engine_id].thread.is_alive():
                raise SupervisorError(
                    "this engine is already running in this process",
                    code="ENGINE_ALREADY_RUNNING",
                )
        account = engine.get("account") or {}
        mode = str(account.get("execution_mode") or "disabled")
        if mode == "disabled":
            raise SupervisorError(
                "the account's execution mode is disabled; set it to paper or demo "
                "in the account registry first",
                code="ENGINE_DISABLED",
            )
        if account.get("is_enabled") is False:  # pragma: no cover - defensive
            raise SupervisorError("the account is disabled", code="ACCOUNT_DISABLED")

        if self.process_mode:
            return self._start_process(engine_id, engine, account, mode)

        self.service.claim(
            engine_id,
            interval_seconds=self._default_interval,
            min_interval=self._min_interval,
        )
        self.service.transition(
            engine_id,
            EngineState.STARTING,
            desired=EngineState.RUNNING,
            touch_started=True,
            #: A deliberate start clears the previous block marker.  If the same
            #: gap is still there, the handler below records it again.
            pause_reason="",
        )
        try:
            worker = self._factory(engine, account, self.service)
            startup = worker.startup()
        except Exception as exc:  # noqa: BLE001 - report, do not leave STARTING
            if is_configuration_refusal(exc):
                #: A missing approval, bridge or credential is not a crash.  No
                #: retry supplies one, so the record is left STOPPED with the
                #: reason and the operator's intent intact -- never ERROR, and
                #: never a notification that reads like a broker outage.
                code = str(getattr(exc, "code", type(exc).__name__))
                self.service.transition(
                    engine_id,
                    EngineState.STOPPED,
                    desired=EngineState.RUNNING,
                    error=str(exc)[:240],
                    pause_reason=f"{BLOCKED_START_PREFIX}{code}: {exc}"[:200],
                    release_owner=True,
                    touch_stopped=True,
                )
                logger.warning(
                    "Engine start blocked by configuration",
                    extra={
                        "event": "engine_start_blocked",
                        "engine": engine_id,
                        "code": code,
                    },
                )
                raise SupervisorError(
                    f"the engine cannot start: {exc}",
                    code=code,
                    blocked=True,
                ) from exc
            self.service.transition(
                engine_id,
                EngineState.ERROR,
                #: Preserve the operator's intent (desired_state) so the autonomous
                #: service can retry a transient failure.  ``state`` is ERROR; the
                #: wish to run is unchanged.  Bounded retries live in the service.
                error=f"startup failed: {type(exc).__name__}: {exc}",
                release_owner=True,
            )
            notifications.notify_async(
                "engine_error",
                f"Engine failed to start: {exc}",
                account=account.get("name") or "",
                engine=engine_id[:8],
            )
            logger.exception(
                "Engine startup failed",
                extra={"event": "engine_start_failed", "engine": engine_id},
            )
            raise SupervisorError(
                f"the engine could not start: {exc}",
                code=str(getattr(exc, "code", "ENGINE_START_FAILED")),
            ) from exc

        stop_event = threading.Event()
        thread = self._thread_factory(
            target=self._loop,
            args=(engine_id, worker, stop_event),
            name=f"engine-{engine_id[:8]}",
            daemon=True,
        )
        with self._lock:
            self._running[engine_id] = _Running(worker, stop_event, thread)
        thread.start()
        self.service.transition(
            engine_id,
            EngineState.RUNNING,
            desired=EngineState.RUNNING,
            #: The engine is healthy again: a stale "blocked" / operator pause
            #: reason must not outlive the state it described.
            pause_reason="",
        )
        logger.info(
            "Engine started",
            extra={"event": "engine_started", "engine": engine_id, "mode": mode},
        )
        notifications.notify_async(
            "engine_started",
            f"Engine started for {account.get('name') or engine_id}",
            account=account.get("name") or "",
            engine=engine_id[:8],
            mode=mode,
        )
        return {
            **self.service.get(engine_id),
            "startup": startup,
        }

    def pause_engine(self, engine_id: str, *, reason: str = "operator") -> dict[str, Any]:
        engine = self.service.get(engine_id)
        if self.process_mode:
            return self._pause_process(engine, reason=reason)
        if engine["state"] != EngineState.RUNNING:
            raise SupervisorError(
                f"only a RUNNING engine can be paused (it is {engine['state']})",
                code="ENGINE_NOT_RUNNING",
            )
        self._stop_thread(engine_id)
        self.service.transition(
            engine_id,
            EngineState.PAUSED,
            desired=EngineState.PAUSED,
            pause_reason=reason,
        )
        logger.info(
            "Engine paused",
            extra={"event": "engine_paused", "engine": engine_id, "reason": reason},
        )
        notifications.notify_async(
            "engine_paused",
            f"Engine paused: {reason}",
            account=(engine.get("account") or {}).get("name", ""),
            engine=engine_id[:8],
        )
        return self.service.get(engine_id)

    def resume_engine(self, engine_id: str) -> dict[str, Any]:
        engine = self.service.get(engine_id)
        if self.process_mode:
            if engine["state"] != EngineState.PAUSED:
                raise SupervisorError(
                    f"only a PAUSED engine can be resumed (it is {engine['state']})",
                    code="ENGINE_NOT_PAUSED",
                )
            return self._start_process(
                engine_id, engine, engine.get("account") or {}, "resume"
            )
        if engine["state"] != EngineState.PAUSED:
            raise SupervisorError(
                f"only a PAUSED engine can be resumed (it is {engine['state']})",
                code="ENGINE_NOT_PAUSED",
            )
        worker = self._worker_for(engine_id)
        if worker is None:
            # The worker was dropped (a pause in another process, or a restart);
            # starting again is the honest recovery path.
            return self.start_engine(engine_id)
        stop_event = threading.Event()
        thread = self._thread_factory(
            target=self._loop,
            args=(engine_id, worker, stop_event),
            name=f"engine-{engine_id[:8]}",
            daemon=True,
        )
        with self._lock:
            self._running[engine_id] = _Running(worker, stop_event, thread)
        thread.start()
        self.service.transition(
            engine_id, EngineState.RUNNING, desired=EngineState.RUNNING, pause_reason=""
        )
        return self.service.get(engine_id)

    def stop_engine(self, engine_id: str, *, reason: str = "operator") -> dict[str, Any]:
        engine = self.service.get(engine_id)
        if self.process_mode:
            return self._stop_process(engine, reason=reason)
        if engine["state"] == EngineState.STOPPED and not self.live(engine_id):
            return engine
        if engine["state"] == EngineState.ERROR and not self.live(engine_id):
            # There is no loop to wind down: an errored engine is already stopped
            # in everything but its label.  ``release`` also clears the owner so
            # another process can start it.
            self.service.release(engine_id, state=EngineState.STOPPED)
            return self.service.get(engine_id)
        self.service.transition(engine_id, EngineState.STOPPING, desired=EngineState.STOPPED)
        worker = self._stop_thread(engine_id)
        if worker is not None:
            try:
                worker.shutdown()
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug(
                    "Engine worker shutdown failed",
                    extra={"event": "engine_shutdown_failed", "engine": engine_id},
                )
        self.service.transition(
            engine_id,
            EngineState.STOPPED,
            desired=EngineState.STOPPED,
            touch_stopped=True,
            release_owner=True,
            pause_reason=reason,
        )
        logger.info(
            "Engine stopped",
            extra={"event": "engine_stopped", "engine": engine_id, "reason": reason},
        )
        notifications.notify_async(
            "engine_stopped",
            f"Engine stopped ({reason}). Positions are untouched.",
            account=(engine.get("account") or {}).get("name", ""),
            engine=engine_id[:8],
        )
        return self.service.get(engine_id)

    def restart_engine(self, engine_id: str) -> dict[str, Any]:
        self.stop_engine(engine_id, reason="restart")
        return self.start_engine(engine_id)

    def emergency_stop(self, reason: str = "operator emergency stop") -> dict[str, Any]:
        """Halt the durable kill switch and stop every engine in this process."""

        from app.execution.control import DatabaseExecutionControl

        halted = False
        try:
            DatabaseExecutionControl().halt("global", reason)
            halted = True
        except Exception:  # noqa: BLE001 - report, never hide the failure
            logger.exception(
                "Emergency stop could not persist the kill switch",
                extra={"event": "emergency_stop_not_persisted"},
            )
        stopped: list[str] = []
        with self._lock:
            engine_ids = sorted(set(self._running) | set(self._processes))
        for engine_id in engine_ids:
            try:
                self.stop_engine(engine_id, reason=f"emergency stop: {reason}")
                stopped.append(engine_id)
            except Exception:  # noqa: BLE001 - keep stopping the rest
                logger.exception(
                    "Engine could not be stopped during an emergency stop",
                    extra={"event": "emergency_stop_engine_failed", "engine": engine_id},
                )
        # Engines that were not live in this process still must not resume on boot.
        for engine in self.service.list():
            if engine["state"] in (
                EngineState.RUNNING,
                EngineState.PAUSED,
                EngineState.STARTING,
                EngineState.RECOVERING,
                EngineState.STOPPING,
            ):
                # ``release`` is deliberate here: the transition table refuses
                # RUNNING -> STOPPED directly, but an emergency stop must not be
                # blocked by bookkeeping.
                self.service.release(
                    engine["engine_id"],
                    error=f"emergency stop: {reason}",
                )
                stopped.append(engine["engine_id"])
        return {"halted": halted, "stopped": sorted(set(stopped)), "reason": reason}

    def universe_report(self, engine_id: str) -> dict[str, Any] | None:
        """The engine's most recent market-universe scan, if it has run one.

        ``None`` when the engine is not running here or is in MANUAL mode (no
        scan). This reads the worker's own last report rather than re-scanning,
        so the answer is exactly what the engine last decided.
        """

        worker = self._worker_for(engine_id)
        report = getattr(worker, "last_universe_report", None) if worker else None
        return None if report is None else report.to_dict()

    def reconcile_engine(self, engine_id: str) -> dict[str, Any]:
        """Re-reconcile the book without restarting the loop."""

        if self.process_mode:
            raise SupervisorError(
                "the worker lives in its own process; restart the engine to "
                "reconcile, or use the account's reconciliation endpoint",
                code="ENGINE_PROCESS_MODE",
            )
        worker = self._worker_for(engine_id)
        if worker is None:
            raise SupervisorError(
                "the engine is not running here, so there is nothing to reconcile; "
                "start it first",
                code="ENGINE_NOT_RUNNING",
            )
        return worker.startup()

    # --- the loop ------------------------------------------------------
    def run_once(self, engine_id: str) -> dict[str, Any]:
        """One tick, with containment: a failure marks the engine ERROR only."""

        if self.process_mode:
            raise SupervisorError(
                "this deployment runs each engine as its own process, so the tick "
                "happens there; see the engine's heartbeat and counters instead",
                code="ENGINE_PROCESS_MODE",
            )
        worker = self._worker_for(engine_id)
        if worker is None:
            raise SupervisorError(
                "the engine has no live worker", code="ENGINE_NOT_RUNNING"
            )
        try:
            result = worker.tick()
            if isinstance(result, Mapping) and result.get("policy_stop"):
                self._apply_policy_stop(engine_id, result["policy_stop"])
            return result
        except Exception as exc:  # noqa: BLE001 - contain the failure
            self.service.transition(
                engine_id,
                EngineState.ERROR,
                #: Preserve intent; the autonomous service retries bounded times.
                error=f"tick failed: {type(exc).__name__}: {exc}",
            )
            self._stop_thread(engine_id)
            notifications.notify_async(
                "engine_error",
                f"Engine tick failed and the engine was stopped: {exc}",
                engine=engine_id[:8],
            )
            logger.exception(
                "Engine tick failed; the engine is now ERROR",
                extra={"event": "engine_tick_failed", "engine": engine_id},
            )
            raise SupervisorError(
                f"the engine failed and was stopped: {exc}", code="ENGINE_TICK_FAILED"
            ) from exc

    def _loop(self, engine_id: str, worker: Any, stop_event: threading.Event) -> None:
        interval = max(self._min_interval, int(self._interval_for(engine_id)))
        try:
            self._tick_until_stopped(engine_id, worker, stop_event, interval)
        finally:
            # The thread owns the worker while it runs: whatever ended the loop
            # (stop, policy, failure) the broker session is closed here.  The
            # worker is then dropped so a resume reconnects and reconciles
            # instead of reusing a closed session.
            try:
                worker.shutdown()
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug(
                    "Engine worker shutdown failed",
                    extra={"event": "engine_shutdown_failed", "engine": engine_id},
                )
            with self._lock:
                record = self._running.get(engine_id)
                if record is not None and record.worker is worker:
                    self._running.pop(engine_id, None)

    def _tick_until_stopped(
        self,
        engine_id: str,
        worker: Any,
        stop_event: threading.Event,
        interval: int,
    ) -> None:
        while not stop_event.is_set():
            try:
                result = worker.tick()
                if isinstance(result, Mapping) and result.get("policy_stop"):
                    self._apply_policy_stop(engine_id, result["policy_stop"])
                    stop_event.set()
                    break
            except Exception as exc:  # noqa: BLE001 - contain the failure
                self.service.transition(
                    engine_id,
                    EngineState.ERROR,
                    #: Preserve intent; the autonomous service retries bounded times.
                    error=f"tick failed: {type(exc).__name__}: {exc}",
                )
                notifications.notify_async(
                    "engine_error",
                    f"Engine loop stopped after a failure: {exc}",
                    engine=engine_id[:8],
                )
                logger.exception(
                    "Engine loop stopped after a failure",
                    extra={"event": "engine_loop_failed", "engine": engine_id},
                )
                stop_event.set()
                break
            if stop_event.wait(interval):
                break

    def shutdown(self) -> None:
        with self._lock:
            engine_ids = sorted(set(self._running) | set(self._processes))
        for engine_id in engine_ids:
            try:
                self.stop_engine(engine_id, reason="shutdown")
            except Exception:  # noqa: BLE001 - keep shutting down
                logger.exception(
                    "Engine could not be stopped during shutdown",
                    extra={"event": "engine_shutdown_failed", "engine": engine_id},
                )

    def _apply_policy_stop(self, engine_id: str, stop: Mapping[str, Any]) -> None:
        """Pause the engine and halt its account scope after a policy fires.

        The durable account halt is deliberate: pausing alone would allow a
        restart to trade again while the loss that triggered the policy still
        stands.  Releasing it is an explicit operator action.
        """

        from app.engines.control import apply_policy_stop

        apply_policy_stop(self.service, engine_id, stop)
        with self._lock:
            record = self._running.get(engine_id)
            if record is not None:
                record.stop.set()

    # --- process mode ---------------------------------------------------
    def _start_process(
        self, engine_id: str, engine: dict, account: dict, mode: str
    ) -> dict[str, Any]:
        """Ask for RUNNING, then let the child claim and report for itself."""

        with self._lock:
            handle = self._processes.get(engine_id)
        if handle is not None and self._process_runner.alive(handle):
            raise SupervisorError(
                "this engine already has a live process",
                code="ENGINE_ALREADY_RUNNING",
            )

        current = engine["state"]
        if current == EngineState.PAUSED:
            self.service.transition(
                engine_id,
                EngineState.STARTING,
                desired=EngineState.RUNNING,
                pause_reason="",
            )
        else:
            self.service.transition(
                engine_id,
                EngineState.STARTING,
                desired=EngineState.RUNNING,
                touch_started=True,
                pause_reason="",
            )
        # The child owns the record; the API process must not hold the claim.
        self.service.clear_owner(engine_id)

        try:
            handle = self._process_runner.start(engine_id)
        except Exception as exc:  # noqa: BLE001 - report, never leave STARTING
            self.service.transition(
                engine_id,
                EngineState.ERROR,
                #: Preserve intent; the autonomous service retries bounded times.
                error=f"could not start the engine process: {type(exc).__name__}: {exc}",
                release_owner=True,
            )
            notifications.notify_async(
                "engine_error",
                f"Engine process could not start: {exc}",
                account=account.get("name") or "",
                engine=engine_id[:8],
            )
            raise SupervisorError(
                f"the engine process could not start: {exc}",
                code="ENGINE_PROCESS_START_FAILED",
            ) from exc

        with self._lock:
            self._processes[engine_id] = handle
        watcher = self._thread_factory(
            target=self._watch_process,
            args=(engine_id, handle),
            name=f"engine-watch-{engine_id[:8]}",
            daemon=True,
        )
        watcher.start()
        notifications.notify_async(
            "engine_started",
            f"Engine started for {account.get('name') or engine_id} (own process)",
            account=account.get("name") or "",
            engine=engine_id[:8],
            mode=mode,
            pid=getattr(handle, "pid", None),
        )
        record = self.service.get(engine_id)
        record["startup"] = {
            "runner": "process",
            "pid": getattr(handle, "pid", None),
            "note": (
                "the child reconciles the book and reports its own heartbeat; "
                "watch ticks and heartbeat_at rather than this response"
            ),
        }
        return record

    def _watch_process(self, engine_id: str, handle: ProcessHandle) -> None:
        """A child that exits on its own is a failure unless we asked it to."""

        try:
            code = handle.wait()
        except Exception:  # noqa: BLE001 - a broken handle is a dead engine
            code = None
        with self._lock:
            if self._processes.get(engine_id) is handle:
                self._processes.pop(engine_id, None)
        try:
            record = self.service.get(engine_id)
        except EngineStateError:  # pragma: no cover - the record was removed
            return
        if (record["state"] or "").upper() in (EngineState.RUNNING, EngineState.STARTING):
            self.service.transition(
                engine_id,
                EngineState.ERROR,
                #: Preserve intent; the autonomous service retries bounded times.
                error=f"engine process exited unexpectedly (code {code})",
                release_owner=True,
            )
            notifications.notify_async(
                "engine_error",
                f"Engine process exited unexpectedly (code {code})",
                engine=engine_id[:8],
            )
            logger.error(
                "Engine process exited unexpectedly",
                extra={
                    "event": "engine_process_exited",
                    "engine": engine_id,
                    "code": code,
                },
            )

    def _stop_process(self, engine: dict, *, reason: str) -> dict[str, Any]:
        engine_id = engine["engine_id"]
        if engine["state"] == EngineState.STOPPED and not self.live(engine_id):
            return engine
        try:
            self.service.transition(
                engine_id, EngineState.STOPPING, desired=EngineState.STOPPED
            )
        except EngineTransitionError:
            pass
        with self._lock:
            handle = self._processes.pop(engine_id, None)
        code = None
        if handle is not None:
            code = self._process_runner.stop(
                handle, timeout=self._process_stop_seconds
            )
        self.service.release(engine_id, state=EngineState.STOPPED)
        notifications.notify_async(
            "engine_stopped",
            f"Engine stopped ({reason}) in its own process. Positions are untouched.",
            account=(engine.get("account") or {}).get("name", ""),
            engine=engine_id[:8],
        )
        logger.info(
            "Engine process stopped",
            extra={
                "event": "engine_process_stopped",
                "engine": engine_id,
                "reason": reason,
                "exit_code": code,
            },
        )
        return self.service.get(engine_id)

    def _pause_process(self, engine: dict, *, reason: str) -> dict[str, Any]:
        engine_id = engine["engine_id"]
        if engine["state"] != EngineState.RUNNING:
            raise SupervisorError(
                f"only a RUNNING engine can be paused (it is {engine['state']})",
                code="ENGINE_NOT_RUNNING",
            )
        # The intent is written first: even if the child is wedged, the record says
        # PAUSED and a restart cannot resume it by accident.
        self.service.transition(
            engine_id,
            EngineState.PAUSED,
            desired=EngineState.PAUSED,
            pause_reason=reason,
        )
        with self._lock:
            handle = self._processes.pop(engine_id, None)
        if handle is not None:
            self._process_runner.stop(handle, timeout=self._process_stop_seconds)
        self.service.release(engine_id, state=EngineState.PAUSED)
        notifications.notify_async(
            "engine_paused",
            f"Engine paused: {reason}",
            account=(engine.get("account") or {}).get("name", ""),
            engine=engine_id[:8],
        )
        return self.service.get(engine_id)

    # --- helpers -------------------------------------------------------
    def _worker_for(self, engine_id: str) -> Any | None:
        with self._lock:
            record = self._running.get(engine_id)
            return None if record is None else record.worker

    def _interval_for(self, engine_id: str) -> int:
        try:
            return int(self.service.get(engine_id).get("interval_seconds") or self._default_interval)
        except EngineStateError:  # pragma: no cover - defensive
            return self._default_interval

    def _stop_thread(self, engine_id: str) -> Any | None:
        with self._lock:
            record = self._running.pop(engine_id, None)
        if record is None:
            return None
        record.stop.set()
        record.thread.join(timeout=5)
        return record.worker


def _default_worker_factory(engine: dict, account: dict, service: EngineService):
    """Build the real worker from scoped configuration and the account's broker.

    Imported lazily so the supervisor stays importable without the broker stack
    (and so tests can inject a fake factory).
    """

    from app.engines.factory import build_worker

    return build_worker(engine, account, service)


#: The process-wide supervisor.  ``app.main`` recovers records and stops it.
supervisor = EngineSupervisor()
