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
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping  # noqa: F401 - Mapping is used in checks

from app.engines.state import EngineState, EngineStateError, EngineTransitionError
from app.engines.service import EngineService

__all__ = ["EngineSupervisor", "SupervisorError", "supervisor"]

logger = logging.getLogger(__name__)


class SupervisorError(RuntimeError):
    """A control request cannot be honoured."""

    code = "ENGINE_CONTROL_REFUSED"
    status_code = 409

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code
        if status_code is not None:
            self.status_code = status_code


WorkerFactory = Callable[[dict, dict, EngineService], Any]


class _Running:
    def __init__(self, worker: Any, stop: threading.Event, thread: threading.Thread) -> None:
        self.worker = worker
        self.stop = stop
        self.thread = thread
        self.started_at = datetime.now(timezone.utc)


class EngineSupervisor:
    """Own the live workers and expose the control surface."""

    def __init__(
        self,
        service: EngineService | None = None,
        *,
        worker_factory: WorkerFactory | None = None,
        tick_interval_seconds: int | None = None,
        thread_factory: Callable[..., threading.Thread] | None = None,
    ) -> None:
        self.service = service or EngineService()
        self._factory = worker_factory or _default_worker_factory
        self._default_interval = int(tick_interval_seconds or 60)
        self._thread_factory = thread_factory or threading.Thread
        self._running: dict[str, _Running] = {}
        self._lock = threading.RLock()

    # --- introspection -------------------------------------------------
    def live(self, engine_id: str) -> bool:
        with self._lock:
            record = self._running.get(engine_id)
            return bool(record and record.thread.is_alive())

    def status(self) -> dict[str, Any]:
        engines = self.service.list()
        now = datetime.now(timezone.utc)
        for engine in engines:
            with self._lock:
                record = self._running.get(engine["engine_id"])
            engine["thread_alive"] = bool(record and record.thread.is_alive())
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
                        moment = moment.replace(tzinfo=timezone.utc)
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
            "runner": "thread-per-engine (process isolation arrives in M7)",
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

        self.service.claim(engine_id, interval_seconds=self._default_interval)
        self.service.transition(
            engine_id, EngineState.STARTING, desired=EngineState.RUNNING, touch_started=True
        )
        try:
            worker = self._factory(engine, account, self.service)
            startup = worker.startup()
        except Exception as exc:  # noqa: BLE001 - report, do not leave STARTING
            self.service.transition(
                engine_id,
                EngineState.ERROR,
                desired=EngineState.STOPPED,
                error=f"startup failed: {type(exc).__name__}: {exc}",
                release_owner=True,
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
            engine_id, EngineState.RUNNING, desired=EngineState.RUNNING
        )
        logger.info(
            "Engine started",
            extra={"event": "engine_started", "engine": engine_id, "mode": mode},
        )
        return {
            **self.service.get(engine_id),
            "startup": startup,
        }

    def pause_engine(self, engine_id: str, *, reason: str = "operator") -> dict[str, Any]:
        engine = self.service.get(engine_id)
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
        return self.service.get(engine_id)

    def resume_engine(self, engine_id: str) -> dict[str, Any]:
        engine = self.service.get(engine_id)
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
            engine_ids = list(self._running)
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

    def reconcile_engine(self, engine_id: str) -> dict[str, Any]:
        """Re-reconcile the book without restarting the loop."""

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
                desired=EngineState.STOPPED,
                error=f"tick failed: {type(exc).__name__}: {exc}",
            )
            self._stop_thread(engine_id)
            logger.exception(
                "Engine tick failed; the engine is now ERROR",
                extra={"event": "engine_tick_failed", "engine": engine_id},
            )
            raise SupervisorError(
                f"the engine failed and was stopped: {exc}", code="ENGINE_TICK_FAILED"
            ) from exc

    def _loop(self, engine_id: str, worker: Any, stop_event: threading.Event) -> None:
        interval = max(10, int(self._interval_for(engine_id)))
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
                    desired=EngineState.STOPPED,
                    error=f"tick failed: {type(exc).__name__}: {exc}",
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
            engine_ids = list(self._running)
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

        from app.execution.control import DatabaseExecutionControl

        code = str(stop.get("code") or "POLICY")
        message = str(stop.get("message") or "")
        detail = f"{code}: {message}"[:200]
        try:
            self.service.transition(
                engine_id,
                EngineState.PAUSED,
                desired=EngineState.PAUSED,
                pause_reason=detail,
            )
        except EngineTransitionError:
            logger.warning(
                "Policy fired but the engine could not be paused",
                extra={"event": "policy_pause_refused", "engine": engine_id, "code": code},
            )
        try:
            account_id = self.service.get(engine_id)["account_id"]
            DatabaseExecutionControl().halt(f"account:{account_id}", detail)
        except Exception:  # noqa: BLE001 - the pause already happened; report it
            logger.exception(
                "Policy could not persist the account halt",
                extra={"event": "policy_halt_failed", "engine": engine_id, "code": code},
            )
        with self._lock:
            record = self._running.get(engine_id)
            if record is not None:
                record.stop.set()
        logger.warning(
            "Engine paused by a protective policy",
            extra={"event": "engine_policy_pause", "engine": engine_id, "code": code},
        )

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
