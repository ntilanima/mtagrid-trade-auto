"""Persistent autonomous trading service.

Keeps every account whose operator enabled autonomous trading running as a
supervised engine worker, restarts eligible engines after failures or a process
restart, and halts them when the operator disables them or a safety condition
requires it.

This is the bridge between "an engine is registered" (durable intent) and "a
worker is running" (actual trading).  Registration alone never trades; this
service is what turns a registered, enabled account into a live engine.

Lifecycle
---------

* ``start()`` — called once from the FastAPI lifespan. Runs ``reconcile()`` to
  start every enabled account whose engine is not already running, then begins
  the health monitor.
* ``reconcile()`` — idempotent; starts every engine whose ``desired_state`` is
  ``RUNNING`` that is not already live. Skips accounts whose execution mode is
  disabled or whose account row is disabled, naming the reason.
* ``health_check()`` — inspects every engine and restarts eligible engines that
  are in ``ERROR`` or ``STOPPED`` while ``desired_state`` is still ``RUNNING``.
  A healthy engine that is waiting for a setup is left alone: waiting is not
  failure.
* ``stop()`` — halts the monitor and stops every engine the service controls.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from app.config import Settings, settings
from app.engines.service import EngineService
from app.engines.state import EngineState
from app.engines.supervisor import EngineSupervisor, SupervisorError
from app.engines.wiring import is_blocked_start

logger = logging.getLogger(__name__)

__all__ = ["AutonomousTradingService", "autonomous_service"]

#: How many automatic recoveries an engine may receive inside the window before
#: the service stops retrying and leaves it ERROR for the operator.  A crash
#: loop is a bug or an outage, not something to paper over indefinitely.
MAX_RECOVERY_ATTEMPTS = 5
#: The sliding window (seconds) the recovery budget is measured over.
RECOVERY_WINDOW_SECONDS = 1800.0


class AutonomousTradingService:
    """Drive the supervised engine workers from persisted account intent."""

    def __init__(
        self,
        supervisor: EngineSupervisor | None = None,
        service: EngineService | None = None,
        config: Settings | None = None,
    ) -> None:
        self.config = config or settings
        self.service = service or EngineService()
        self.supervisor = supervisor
        self._monitor_task: asyncio.Task | None = None
        self._stopped = asyncio.Event()
        self._started = False
        #: Per-engine recovery timestamps, so a crash loop is bounded.  Reset when
        #: an engine is observed healthy.
        self._recovery_attempts: dict[str, list[float]] = {}

    # --- lifecycle -----------------------------------------------------

    def bind_supervisor(self, supervisor: EngineSupervisor) -> None:
        """Called by the application process once the supervisor exists."""
        self.supervisor = supervisor

    async def start(self) -> None:
        """Start the service: reconcile enabled accounts, then monitor."""
        if self._started:
            return
        self._started = True
        self._stopped.clear()
        self.reconcile()
        self._monitor_task = asyncio.create_task(
            self._monitor_loop(), name="autonomous-monitor"
        )
        logger.info(
            "Autonomous trading service started",
            extra={"event": "autonomous_service_started"},
        )

    async def stop(self) -> None:
        """Stop the monitor and halt every engine this service controls."""
        self._stopped.set()
        if self._monitor_task is not None:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except (asyncio.CancelledError, Exception):
                pass
            self._monitor_task = None
        self.stop_all_engines()
        self._started = False
        logger.info(
            "Autonomous trading service stopped",
            extra={"event": "autonomous_service_stopped"},
        )
    # --- reconciliation ------------------------------------------------

    def reconcile(self) -> dict[str, Any]:
        """Start every enabled account whose engine is not already running.

        Idempotent: safe to call on every startup and on demand.
        Returns a per-account report.
        """
        report: dict[str, Any] = {
            "started": [],
            "already_running": [],
            "skipped": [],
            "blocked": [],
            "failed": [],
        }
        if self.supervisor is None:
            logger.warning(
                "Autonomous service has no supervisor; reconcile skipped",
                extra={"event": "autonomous_reconcile_no_supervisor"},
            )
            return report

        engines = self.service.list()
        for engine in engines:
            engine_id = str(engine["engine_id"])
            account = engine.get("account") or {}
            account_id = str(engine.get("account_id"))
            desired = str(engine.get("desired_state") or EngineState.STOPPED).upper()
            state = str(engine.get("state") or EngineState.STOPPED).upper()

            if desired != EngineState.RUNNING:
                report["skipped"].append(
                    {
                        "engine_id": engine_id,
                        "account_id": account_id,
                        "reason": (
                            f"autonomous trading not enabled (desired={desired})"
                        ),
                    }
                )
                continue

            if self.supervisor.live(engine_id):
                report["already_running"].append(
                    {
                        "engine_id": engine_id,
                        "account_id": account_id,
                        "state": state,
                    }
                )
                continue

            # Validate the account may trade before asking the supervisor.
            mode = str(account.get("execution_mode") or "disabled")
            if mode == "disabled":
                report["skipped"].append(
                    {
                        "engine_id": engine_id,
                        "account_id": account_id,
                        "reason": "execution mode disabled",
                    }
                )
                continue
            if account.get("is_enabled") is False:
                report["skipped"].append(
                    {
                        "engine_id": engine_id,
                        "account_id": account_id,
                        "reason": "account disabled",
                    }
                )
                continue

            try:
                self.supervisor.start_engine(engine_id)
                report["started"].append(
                    {
                        "engine_id": engine_id,
                        "account_id": account_id,
                        "account": account.get("name"),
                        "broker": account.get("broker"),
                        "environment": account.get("environment"),
                    }
                )
                logger.info(
                    "Autonomous service started engine for account",
                    extra={
                        "event": "autonomous_engine_started",
                        "engine": engine_id,
                        "account": account_id,
                    },
                )
            except SupervisorError as exc:
                entry = {
                    "engine_id": engine_id,
                    "account_id": account_id,
                    "reason": str(exc),
                    "code": exc.code,
                }
                if getattr(exc, "blocked", False):
                    #: The deployment cannot build this account's adapter yet: a
                    #: missing approval, bridge or credential.  That is a
                    #: configuration answer for the operator, not a service
                    #: failure, and retrying it inside this window cannot help.
                    report["blocked"].append(entry)
                    logger.warning(
                        "Autonomous service left an engine blocked by configuration",
                        extra={
                            "event": "autonomous_engine_blocked",
                            "engine": engine_id,
                            "code": exc.code,
                        },
                    )
                    continue
                report["failed"].append(entry)
                logger.warning(
                    "Autonomous service could not start engine",
                    extra={
                        "event": "autonomous_engine_start_failed",
                        "engine": engine_id,
                        "code": exc.code,
                    },
                )

        return report


    # --- account-level enable/disable ----------------------------------

    def enable_account(self, account_id: str) -> dict[str, Any]:
        """Mark an account's engine as autonomously enabled and start it."""
        engine = self.service.for_account(account_id)
        if engine is None:
            from app.engines.service import EngineStateError

            raise EngineStateError(
                f"no engine registered for account {account_id!r}"
            )
        engine_id = str(engine["engine_id"])
        self.service.set_desired(engine_id, EngineState.RUNNING)
        if self.supervisor is not None and not self.supervisor.live(engine_id):
            self.supervisor.start_engine(engine_id)
        return self.service.get(engine_id)

    def disable_account(self, account_id: str) -> dict[str, Any]:
        """Mark an account's engine as autonomously disabled and stop it."""
        engine = self.service.for_account(account_id)
        if engine is None:
            from app.engines.service import EngineStateError

            raise EngineStateError(
                f"no engine registered for account {account_id!r}"
            )
        engine_id = str(engine["engine_id"])
        self.service.set_desired(engine_id, EngineState.STOPPED)
        if self.supervisor is not None:
            try:
                self.supervisor.stop_engine(
                    engine_id, reason="autonomous trading disabled"
                )
            except SupervisorError:
                pass  # already stopped
        return self.service.get(engine_id)
    # --- monitoring ----------------------------------------------------

    async def _monitor_loop(self) -> None:
        """Periodically check engine health and restart eligible failed engines."""
        assert self._stopped is not None
        interval = float(
            getattr(self.config, "autotrade_interval_seconds", 60) or 60
        )
        while not self._stopped.is_set():
            try:
                await asyncio.wait_for(
                    self._stopped.wait(), timeout=interval
                )
            except TimeoutError:
                pass
            if self._stopped.is_set():
                break
            try:
                await asyncio.to_thread(self.health_check)
            except Exception as exc:  # noqa: BLE001 - the monitor must survive
                logger.error(
                    "Autonomous monitor tick failed",
                    extra={
                        "event": "autonomous_monitor_failed",
                        "reason": type(exc).__name__,
                    },
                )

    def health_check(self) -> dict[str, Any]:
        """Inspect every engine and recover eligible failed ones.

        An engine with ``desired_state == RUNNING`` that is not live and not in a
        transitional state is restarted.  A healthy engine that is waiting for a
        setup is left alone: waiting is not failure.
        """
        report: dict[str, Any] = {
            "restarted": [],
            "failed_left": [],
            "blocked_left": [],
            "checked": 0,
        }
        if self.supervisor is None:
            return report

        for engine in self.service.list():
            engine_id = str(engine["engine_id"])
            account_id = str(engine.get("account_id"))
            desired = str(engine.get("desired_state") or EngineState.STOPPED).upper()
            state = str(engine.get("state") or EngineState.STOPPED).upper()
            report["checked"] += 1

            live = self.supervisor.live(engine_id)
            if desired != EngineState.RUNNING:
                continue  # operator did not ask for this account to trade
            if live:
                # Healthy: clear any accumulated recovery budget so a later
                # transient failure gets a full retry allowance again.
                self._recovery_attempts.pop(engine_id, None)
                continue  # healthy, possibly waiting - that is correct

            if state in (
                EngineState.RUNNING,
                EngineState.STARTING,
                EngineState.STOPPING,
            ):
                # Transitional; the supervisor or worker owns it.
                continue

            if state == EngineState.STOPPED and is_blocked_start(
                engine.get("pause_reason")
            ):
                #: The supervisor already refused this start for a configuration
                #: reason.  Re-running it every tick would spam the log and spend
                #: the recovery budget on an answer only the operator can change.
                #: A deliberate Start (or a restart, which reconciles once) retries.
                report["blocked_left"].append(
                    {
                        "engine_id": engine_id,
                        "account_id": account_id,
                        "reason": engine.get("pause_reason") or "",
                    }
                )
                continue

            if state in (EngineState.ERROR, EngineState.STOPPED):
                reason = (
                    "recovered from ERROR"
                    if state == EngineState.ERROR
                    else "started after restart"
                )
                if not self._recovery_allowed(engine_id):
                    report["failed_left"].append(
                        {
                            "engine_id": engine_id,
                            "account_id": account_id,
                            "reason": (
                                "recovery budget exhausted ("
                                f"{MAX_RECOVERY_ATTEMPTS} attempts in "
                                f"{int(RECOVERY_WINDOW_SECONDS)}s); operator "
                                "intervention required"
                            ),
                        }
                    )
                    # Stop trying: clear the intent so this does not re-arm on the
                    # next restart.  The operator re-enables it deliberately.
                    try:
                        self.service.set_desired(engine_id, EngineState.STOPPED)
                    except Exception:  # noqa: BLE001 - budget still applied
                        pass
                    continue
                self._record_recovery(engine_id)
                try:
                    if state == EngineState.ERROR:
                        self.supervisor.restart_engine(engine_id)
                    else:
                        self.supervisor.start_engine(engine_id)
                    report["restarted"].append(
                        {
                            "engine_id": engine_id,
                            "account_id": account_id,
                            "reason": reason,
                        }
                    )
                    try:
                        from app.live.events import publish_event

                        publish_event(
                            "ENGINE_RECOVERED",
                            account_id=account_id,
                            engine_id=engine_id,
                            source="AUTONOMOUS",
                            message=f"engine recovered: {reason}",
                            detail={"state_before": state, "reason": reason},
                        )
                    except Exception:  # noqa: BLE001 - recovery already happened
                        pass
                    logger.warning(
                        "Autonomous service recovered engine",
                        extra={
                            "event": "autonomous_engine_recovered",
                            "engine": engine_id,
                            "account": account_id,
                        },
                    )
                except SupervisorError as exc:
                    report["failed_left"].append(
                        {
                            "engine_id": engine_id,
                            "account_id": account_id,
                            "reason": str(exc),
                        }
                    )
        return report

    # --- recovery budget ----------------------------------------------

    def _recovery_allowed(self, engine_id: str) -> bool:
        """Whether ``engine_id`` still has recovery budget in the window."""

        now = time.monotonic()
        recent = [
            moment
            for moment in self._recovery_attempts.get(engine_id, [])
            if now - moment < RECOVERY_WINDOW_SECONDS
        ]
        self._recovery_attempts[engine_id] = recent
        return len(recent) < MAX_RECOVERY_ATTEMPTS

    def _record_recovery(self, engine_id: str) -> None:
        self._recovery_attempts.setdefault(engine_id, []).append(time.monotonic())


    def stop_all_engines(self) -> list[str]:
        """Stop every engine the supervisor is running. Used on shutdown."""
        stopped: list[str] = []
        if self.supervisor is None:
            return stopped
        for engine in self.service.list():
            engine_id = str(engine["engine_id"])
            if self.supervisor.live(engine_id):
                try:
                    self.supervisor.stop_engine(
                        engine_id, reason="service shutdown"
                    )
                    stopped.append(engine_id)
                except SupervisorError:
                    pass
        return stopped

    def status(self) -> dict[str, Any]:
        """A dashboard-safe summary of the autonomous service.

        Reads engine records directly from :class:`EngineService` and asks the
        supervisor only ``live()`` for each one, so the summary works with the
        real supervisor and with a test stand-in that does not model the DB.
        """
        if self.supervisor is None:
            return {"enabled": False, "running": False, "engines": []}
        engines = []
        running = errors = stale = 0
        for engine in self.service.list():
            engine_id = str(engine["engine_id"])
            is_live = self.supervisor.live(engine_id)
            state = str(engine.get("state") or EngineState.STOPPED).upper()
            if is_live:
                running += 1
            if state == EngineState.ERROR:
                errors += 1
            engines.append(
                {
                    "engine_id": engine_id,
                    "account_id": engine.get("account_id"),
                    "account": (engine.get("account") or {}).get("name"),
                    "state": engine.get("state"),
                    "desired_state": engine.get("desired_state"),
                    "live": is_live,
                    "stale": bool(engine.get("error_state")) and not is_live,
                    "error_state": engine.get("error_state"),
                    "last_error": engine.get("last_error"),
                    "pause_reason": engine.get("pause_reason"),
                    "blocked": is_blocked_start(engine.get("pause_reason")),
                    "seconds_since_tick": None,
                    "heartbeat_at": engine.get("heartbeat_at"),
                }
            )
        return {
            "enabled": True,
            "running": self._started and not self._stopped.is_set(),
            "engines": engines,
            "running_count": running,
            "errors": errors,
            "stale": stale,
        }


#: Process-wide singleton, bound to the real supervisor by the application.
autonomous_service = AutonomousTradingService(service=EngineService())
