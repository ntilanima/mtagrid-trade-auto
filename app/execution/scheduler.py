"""The autotrade loop.

Until now nothing ran a cycle on its own: the Automated Trading page (or a
human with curl) had to call ``POST /api/autotrader/cycle``. This module is the
missing clock — and nothing else. It decides *when* a cycle runs; whether a
cycle may trade is still decided by the readiness gate and, below that, by the
risk gate and the engine. An enabled scheduler bypasses no check.

Two deliberate properties:

* **the gate is re-evaluated every tick.** Readiness is not captured at start-up,
  so a halt, a dropped bridge or a revoked approval stops the loop on the next
  beat instead of at the next restart;
* **a failure is contained.** Any exception is recorded on the status object and
  the loop continues: a transient broker error must not silently end automation
  while the console still says it is running.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from app.config import Settings, settings
from app.db.database import SessionLocal
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.autotrade import run_cycle
from app.execution.readiness import automation_readiness
from app.execution.runtime import RUNTIME, engine_state

__all__ = ["AutotradeScheduler", "current_readiness", "run_scheduled_cycle", "scheduler"]

logger = logging.getLogger(__name__)

#: Cycles that produced no order are still successes for the loop: the strategy
#: simply had nothing to say, or a guard refused before an order existed.
_NO_ORDER_CODES = frozenset(
    {"NO_SIGNAL", "AUTOTRADE_DISABLED", "KILL_SWITCH", "SYNTHETIC_DATA", "STALE_DATA"}
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def current_readiness(config: Settings | None = None) -> dict[str, Any]:
    """Readiness for the loop, from the same source the console chip uses."""

    cfg = config or settings
    session = engine_state()
    engine = RUNTIME.engine
    halted = bool(engine is not None and engine.halted)
    return automation_readiness(
        authorisation=ExecutionAuthorisation.from_settings(cfg),
        halted=halted,
        engine_connected=bool(session.get("connected")),
        cycle_enabled=bool(cfg.ctrader_demo_autotrade_enabled),
        session_environments=session.get("environments") or {},
    )


def _cycle_broker(readiness: dict[str, Any], config: Settings) -> str | None:
    """Which broker this tick drives, or ``None`` when nothing is ready.

    The engine decides the *targets* (routing and dual execution); this only
    picks the adapter whose quote the signal is built around, preferring the
    configured hybrid primary so the choice is stable between ticks.
    """

    brokers = {scope.rsplit("_", 1)[0] for scope in readiness["accounts"]["ready"]}
    if not brokers:
        return None
    if config.hybrid_primary in brokers:
        return config.hybrid_primary
    return sorted(brokers)[0]


def maintain_positions(engine: Any) -> list[dict[str, Any]]:
    """Break-even, trail, take partial profit and time out open positions.

    Runs before the readiness gate on every tick: protecting or closing a
    position reduces risk, so it must not depend on new entries being allowed.
    A failure is logged and contained — the clock keeps beating.
    """

    actions: list[dict[str, Any]] = []
    for broker in sorted(engine.adapters):
        adapter = engine.adapters[broker]
        if not adapter.is_connected:
            continue
        try:
            actions.extend(action.to_dict() for action in engine.manage(broker))
            engine.reconcile(broker)
        except Exception as exc:  # noqa: BLE001 - maintenance must not stop the loop
            logger.warning(
                "Position maintenance failed",
                extra={
                    "event": "autotrade_maintenance_failed",
                    "broker": broker,
                    "reason": type(exc).__name__,
                },
            )
    if actions:
        logger.info(
            "Position maintenance acted",
            extra={"event": "autotrade_maintenance", "actions": actions},
        )
    return actions


def run_scheduled_cycle(config: Settings | None = None) -> dict[str, Any]:
    """One tick: maintain open positions, check readiness, run at most one cycle.

    A refusal is an answer, not a crash, so it is returned rather than raised.
    """

    cfg = config or settings
    if RUNTIME.engine is not None:
        maintain_positions(RUNTIME.engine)
    readiness = current_readiness(cfg)
    if readiness["state"] != "ready":
        return {
            "executed": False,
            "orders_submitted": 0,
            "reason": f"NOT_READY:{readiness['state'].upper()}",
            "detail": readiness["detail"],
            "reasons": readiness["reasons"],
        }

    broker = _cycle_broker(readiness, cfg)
    engine = RUNTIME.engine
    if broker is None or engine is None:  # pragma: no cover - readiness implies both
        return {
            "executed": False,
            "orders_submitted": 0,
            "reason": "NO_ROUTED_ACCOUNT",
            "detail": "readiness reported ready without a routed account or session",
        }

    with SessionLocal() as session:
        return run_cycle(engine, session, broker=broker, config=cfg)


class AutotradeScheduler:
    """A clock, a readiness gate and a record of what happened."""

    def __init__(
        self,
        *,
        tick: Callable[[], dict[str, Any]] = run_scheduled_cycle,
        interval_seconds: int | None = None,
        enabled: bool | None = None,
    ) -> None:
        self._tick = tick
        self._interval = int(
            interval_seconds
            if interval_seconds is not None
            else settings.autotrade_interval_seconds
        )
        self._enabled = bool(
            settings.autotrade_scheduler_enabled if enabled is None else enabled
        )
        self._task: asyncio.Task | None = None
        self._stopped: asyncio.Event | None = None
        self.ticks = 0
        self.failures = 0
        self.last_run_at: str | None = None
        self.last_reason: str | None = None
        self.last_orders = 0
        self.last_error: str | None = None
        self.last_result: dict[str, Any] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def start(self) -> None:
        if not self._enabled or self.running:
            return
        self._stopped = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="autotrade-scheduler")
        logger.info(
            "Autotrade scheduler started",
            extra={"event": "scheduler_started", "interval_seconds": self._interval},
        )

    async def stop(self) -> None:
        if self._stopped is not None:
            self._stopped.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # pragma: no cover - shutdown
                pass
        self._stopped = None

    async def _loop(self) -> None:
        assert self._stopped is not None
        while not self._stopped.is_set():
            # Cycle work is blocking (broker I/O, SQL): keep the event loop free.
            await asyncio.to_thread(self.run_once)
            try:
                await asyncio.wait_for(self._stopped.wait(), timeout=self._interval)
            except (asyncio.TimeoutError, TimeoutError):
                continue

    def run_once(self) -> dict[str, Any]:
        """One tick, with everything recorded. Never raises."""

        self.ticks += 1
        self.last_run_at = _utc_now()
        try:
            result = self._tick() or {}
        except Exception as exc:  # noqa: BLE001 - the loop must survive
            self.failures += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_reason = "ERROR"
            self.last_orders = 0
            self.last_result = {"executed": False, "reason": "ERROR"}
            logger.error(
                "Autotrade cycle failed",
                extra={"event": "scheduler_cycle_failed", "reason": type(exc).__name__},
            )
            return self.last_result

        self.last_result = result
        self.last_reason = str(result.get("reason") or "") or None
        self.last_orders = int(result.get("orders_submitted") or 0)
        if result.get("executed") or self.last_reason in _NO_ORDER_CODES:
            self.last_error = None
        logger.info(
            "Autotrade cycle finished",
            extra={
                "event": "scheduler_cycle",
                "reason": self.last_reason,
                "orders": self.last_orders,
                "executed": bool(result.get("executed")),
            },
        )
        return result

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "running": self.running,
            "interval_seconds": self._interval,
            "ticks": self.ticks,
            "failures": self.failures,
            "last_run_at": self.last_run_at,
            "last_reason": self.last_reason,
            "last_orders": self.last_orders,
            "last_error": self.last_error,
        }


#: One scheduler per process, matching the one engine per process.
scheduler = AutotradeScheduler()
