"""One engine, one process.

This is the child side of `ENGINE_RUNNER=process`.  The API process starts it with

    python -m app.engines.runner --engine <engine_id>

and it owns exactly that engine until the operator stops it:

1. it refuses to run unless ``desired_state`` is ``RUNNING`` (so a stale launch
   cannot start trading);
2. it claims the durable ``owner`` (``host:pid``) before touching a broker;
3. it starts the worker, which reconciles the book first;
4. every loop it re-reads the record and exits if the operator changed
   ``desired_state`` — the database is the control channel, not a signal;
5. a protective policy pauses the engine, halts the account scope and exits;
6. it always closes the broker session on the way out, and **never** closes a
   position.

Exit codes: ``0`` stopped as requested, ``2`` refused to start (not requested or
already owned), ``3`` the worker failed, ``4`` the engine record disappeared,
``5`` the start was blocked by configuration (no retry can fix it).
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from app.engines.control import apply_policy_stop
from app.engines.service import EngineService, default_owner
from app.engines.state import EngineState, EngineStateError, EngineTransitionError
from app.engines.wiring import BLOCKED_START_PREFIX, is_configuration_refusal

__all__ = ["run", "main"]

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_WORKER_FAILED = 3
EXIT_RECORD_GONE = 4
EXIT_BLOCKED = 5


def run(
    engine_id: str,
    *,
    service: EngineService | None = None,
    factory: Callable[[dict, dict, EngineService], Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_ticks: int | None = None,
    stop_event: threading.Event | None = None,
) -> int:
    """Run one engine until the operator stops it.  Returns an exit code."""

    service = service or EngineService()
    stop = stop_event or threading.Event()

    try:
        record = service.get(engine_id)
    except EngineStateError:
        logger.error(
            "Engine record does not exist",
            extra={"event": "runner_record_missing", "engine": engine_id},
        )
        return EXIT_RECORD_GONE

    if (record.get("desired_state") or "").upper() != EngineState.RUNNING:
        logger.warning(
            "Runner refused to start: the operator has not requested RUNNING",
            extra={
                "event": "runner_refused",
                "engine": engine_id,
                "desired_state": record.get("desired_state"),
            },
        )
        return EXIT_REFUSED

    try:
        claimed = service.claim(engine_id)
    except (EngineTransitionError, EngineStateError) as exc:
        logger.error(
            "Runner refused to start: the engine belongs to someone else",
            extra={
                "event": "runner_owned_elsewhere",
                "engine": engine_id,
                "reason": str(exc),
            },
        )
        return EXIT_REFUSED

    if factory is None:
        from app.engines.factory import build_worker

        factory = build_worker

    account = claimed.get("account") or {}
    worker = None
    started = False
    try:
        worker = factory(claimed, account, service)
        startup = worker.startup()
        started = True
        logger.info(
            "Engine process started",
            extra={
                "event": "engine_process_started",
                "engine": engine_id,
                "owner": default_owner(),
                "entries_blocked": bool(startup.get("entries_blocked")),
            },
        )
        try:
            service.transition(
                engine_id,
                EngineState.RUNNING,
                desired=EngineState.RUNNING,
                pause_reason="",
            )
        except EngineTransitionError:
            # The supervisor may have marked it RUNNING already; that is fine.
            pass

        ticks = 0
        interval = max(10, int(claimed.get("interval_seconds") or 60))
        while not stop.is_set():
            try:
                current = service.get(engine_id)
            except EngineStateError:
                logger.error(
                    "Engine record disappeared while running",
                    extra={"event": "runner_record_missing", "engine": engine_id},
                )
                return EXIT_RECORD_GONE
            if (current.get("desired_state") or "").upper() != EngineState.RUNNING:
                break

            result = worker.tick()
            ticks += 1
            if isinstance(result, dict) and result.get("policy_stop"):
                apply_policy_stop(service, engine_id, result["policy_stop"])
                break
            if max_ticks is not None and ticks >= max_ticks:
                break
            # ``sleep`` is injectable for drills and tests; the default is the
            # stop event's wait, so SIGTERM ends the pause immediately instead of
            # sleeping through a whole interval.
            waiter = stop.wait if sleep is time.sleep else sleep
            if waiter(interval):
                break
        return EXIT_OK
    except Exception as exc:  # noqa: BLE001 - a worker failure is this engine's
        if not started and is_configuration_refusal(exc):
            #: A missing approval, bridge or credential is not a crash.  The
            #: child leaves the record STOPPED with the reason and the intent
            #: intact, so the API process does not report a dead process and the
            #: autonomous service does not spend its recovery budget on it.
            code = str(getattr(exc, "code", type(exc).__name__))
            logger.warning(
                "Engine process blocked by configuration",
                extra={
                    "event": "engine_process_blocked",
                    "engine": engine_id,
                    "code": code,
                },
            )
            try:
                service.transition(
                    engine_id,
                    EngineState.STOPPED,
                    desired=EngineState.RUNNING,
                    error=str(exc)[:240],
                    pause_reason=f"{BLOCKED_START_PREFIX}{code}: {exc}"[:200],
                    release_owner=True,
                    touch_stopped=True,
                )
            except EngineTransitionError:
                pass
            return EXIT_BLOCKED
        logger.exception(
            "Engine process failed",
            extra={"event": "engine_process_failed", "engine": engine_id},
        )
        try:
            service.transition(
                engine_id,
                EngineState.ERROR,
                desired=EngineState.STOPPED,
                error=f"worker failed: {type(exc).__name__}: {exc}",
            )
        except EngineTransitionError:
            pass
        return EXIT_WORKER_FAILED
    finally:
        if worker is not None:
            try:
                worker.shutdown()
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug(
                    "Engine process could not close its session",
                    extra={"event": "runner_shutdown_failed", "engine": engine_id},
                )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run one MtaaGrid engine in its own process"
    )
    parser.add_argument("--engine", required=True, help="engine id (uuid)")
    parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="stop after N ticks (drills and tests only)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    stop = threading.Event()

    def _handle(signum, _frame):  # pragma: no cover - exercised by signal delivery
        logger.info(
            "Runner received a stop signal",
            extra={"event": "runner_signal", "signal": signum, "engine": args.engine},
        )
        stop.set()

    for name in ("SIGTERM", "SIGINT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _handle)

    return run(args.engine, max_ticks=args.max_ticks, stop_event=stop)


if __name__ == "__main__":  # pragma: no cover - the entry point itself
    sys.exit(main())

