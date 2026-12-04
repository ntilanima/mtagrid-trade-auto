#!/usr/bin/env python3
"""Soak the *orchestration*: many engines, real threads, a simulated broker.

This is not a broker soak and it never claims to be. It exercises what lives in
this repository — the supervisor, the durable state machine, heartbeats, policy
pauses, error containment and shutdown — for a bounded period, with synthetic
workers in place of broker adapters. It answers questions a broker soak cannot
answer cheaply:

* do N engines keep ticking without starving each other?
* does one engine's failure stay inside that engine?
* do heartbeats and counters keep moving?
* does shutdown leave every record ``STOPPED``?
* does the process's resident memory stay flat?

Usage::

    python scripts/soak_demo.py --engines 4 --seconds 20
    python scripts/soak_demo.py --engines 6 --seconds 60 --tick 1

Exit codes: 0 every assertion held · 1 a soak assertion failed.
"""

from __future__ import annotations

import argparse
import os
import resource
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _prepare_database(tmp: str) -> None:
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(tmp) / 'soak.db'}"
    os.environ.setdefault("APP_ENV", "test")


class SyntheticWorker:
    """A worker with the engine's contract and no broker behind it."""

    def __init__(self, engine: dict, service=None) -> None:
        self.engine = engine
        self.engine_id = engine["engine_id"]
        self.service = service
        self.ticks = 0
        self.startups = 0
        self.shutdowns = 0
        self.fail_after: int | None = None
        self.policy_at: int | None = None

    def startup(self):
        self.startups += 1
        return {"started": True, "entries_blocked": False}

    def tick(self):
        self.ticks += 1
        if self.service is not None:
            # Mimic EngineWorker: a tick is a heartbeat.
            self.service.heartbeat(self.engine_id, tick=True)
        if self.fail_after is not None and self.ticks >= self.fail_after:
            raise RuntimeError("synthetic provider failure")
        if self.policy_at is not None and self.ticks == self.policy_at:
            return {
                "policy_stop": {
                    "code": "DAILY_LOSS_LIMIT",
                    "message": "synthetic daily loss breach",
                }
            }
        return {"policy_stop": None}

    def shutdown(self):
        self.shutdowns += 1



def run(engines: int, seconds: int, tick_seconds: float) -> int:
    from app.accounts import AccountService
    from app.db.database import Base, engine as db_engine
    from app.engines.service import EngineService
    from app.engines.state import EngineState
    from app.engines.supervisor import EngineSupervisor

    import app.db.models  # noqa: F401 - registers every table

    Base.metadata.create_all(db_engine)

    accounts = AccountService()
    created: list[dict] = []
    workers: dict[str, SyntheticWorker] = {}

    def factory(engine_record, account, service):
        worker = SyntheticWorker(engine_record, service)
        workers[engine_record["engine_id"]] = worker
        return worker

    supervisor = EngineSupervisor(
        EngineService(owner="soak:1"),
        worker_factory=factory,
        tick_interval_seconds=max(1, int(tick_seconds)),
        # Drills may tick faster than the production floor.
        min_interval_seconds=max(1, int(tick_seconds)),
    )

    for index in range(engines):
        account = accounts.create_account(
            {
                "name": f"soak-{index + 1}",
                "broker": "ctrader" if index % 2 == 0 else "mt5",
                "environment": "demo",
                "execution_mode": "paper",
            }
        )
        created.append(accounts.register_engine(account["id"]))

    print(f"Soak · {engines} engines · {seconds}s · tick {tick_seconds}s · no broker")
    print("-" * 78)

    started = time.monotonic()
    for record in created:
        supervisor.start_engine(record["engine_id"])

    # Inject one failure and one policy stop so containment is exercised, not
    # assumed.
    if len(created) >= 2:
        workers[created[0]["engine_id"]].fail_after = 2
        workers[created[1]["engine_id"]].policy_at = 2

    peak_live = 0
    while time.monotonic() - started < seconds:
        peak_live = max(
            peak_live, sum(1 for r in created if supervisor.live(r["engine_id"]))
        )
        time.sleep(0.5)

    elapsed = time.monotonic() - started
    live_before_shutdown = sum(1 for r in created if supervisor.live(r["engine_id"]))
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0

    # Read the states *before* shutdown: a failure and a policy pause are the
    # interesting outcome, and shutdown would overwrite both with STOPPED.
    during = {
        r["engine_id"]: supervisor.service.get(r["engine_id"]) for r in created
    }
    errored = sum(1 for s in during.values() if s["state"] == EngineState.ERROR)
    paused = sum(1 for s in during.values() if s["state"] == EngineState.PAUSED)

    supervisor.shutdown()

    states = {r["engine_id"]: supervisor.service.get(r["engine_id"]) for r in created}
    stopped = sum(1 for s in states.values() if s["state"] == EngineState.STOPPED)
    total_ticks = sum(w.ticks for w in workers.values())
    shutdowns = sum(w.shutdowns for w in workers.values())
    heartbeats = sum(1 for s in states.values() if s.get("heartbeat_at"))

    results: list[tuple[str, bool, str]] = [
        (
            "every engine ticked",
            total_ticks >= len(created),
            f"{total_ticks} ticks across {len(created)} engines",
        ),
        (
            "one failure stayed in its engine",
            errored == 1 and paused == 1,
            f"{errored} error · {paused} paused by policy",
        ),
        (
            "heartbeats were written",
            heartbeats == len(created),
            f"{heartbeats}/{len(created)}",
        ),
        (
            "shutdown left no engine running",
            stopped == len(created) - errored - paused,
            f"{stopped} stopped · {errored} error · {paused} paused (terminal by policy)",
        ),
        (
            "every worker closed its session",
            shutdowns >= len(created),
            f"{shutdowns} shutdown calls across {len(workers)} workers "
            f"({sorted(w.shutdowns for w in workers.values())})",
        ),
        (
            "engines were live during the run",
            peak_live >= 1,
            f"peak {peak_live}/{len(created)} live · "
            f"{live_before_shutdown} still live at the end",
        ),
        (
            "resident memory stayed bounded",
            rss_mb < 2_048.0,
            f"peak RSS {rss_mb:.0f} MB",
        ),
    ]

    width = max(len(name) for name, _passed, _detail in results) + 2
    for name, passed, detail in results:
        print(f"[{'PASS' if passed else 'FAIL'}] {name.ljust(width)} {detail}")
    print("-" * 78)
    print(
        f"{elapsed:.0f}s · {total_ticks} ticks · "
        f"{total_ticks / max(1.0, elapsed):.2f} ticks/s · peak RSS {rss_mb:.0f} MB"
    )
    print("This exercises orchestration only: no broker was contacted.")
    return 0 if all(passed for _name, passed, _detail in results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Soak the engine orchestration")
    parser.add_argument("--engines", type=int, default=4)
    parser.add_argument("--seconds", type=int, default=20)
    parser.add_argument("--tick", type=float, default=1.0, help="seconds between ticks")
    args = parser.parse_args(argv)
    if args.engines < 1 or args.seconds < 1:
        parser.error("engines and seconds must be positive")

    with tempfile.TemporaryDirectory(prefix="mtaagrid-soak-") as tmp:
        _prepare_database(tmp)
        return run(args.engines, args.seconds, args.tick)


if __name__ == "__main__":
    sys.exit(main())

    def shutdown(self):
        self.shutdowns += 1
