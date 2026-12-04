#!/usr/bin/env python3
"""Recovery drill: prove a restart cannot re-arm trading.

This is the operator evidence M4 and M5 promised but could not produce from a unit
test alone. It runs against a **temporary SQLite database**, never the configured
one, and it touches no broker: it exercises the durable rules that decide whether
anything is allowed to trade.

Checks, in order:

1. an engine left ``RUNNING`` by a dead process is reported ``STOPPED`` after boot,
   with its intent cleared and the reason recorded;
2. a global kill switch survives a "restart" (a fresh service instance sees it);
3. an account-scoped halt survives a restart and stays scoped to that account;
4. a second owner cannot claim a live engine;
5. after recovery, the runner refuses to start without a fresh operator request.

Usage::

    python scripts/drill_recovery.py

Exit codes: 0 every drill passed · 1 at least one failed.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _prepare_database(tmp: str) -> None:
    # Must be set before any app module reads the settings.
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(tmp) / 'drill.db'}"
    os.environ.setdefault("APP_ENV", "test")


class Drill:
    def __init__(self) -> None:
        self.results: list[tuple[str, bool, str]] = []

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        self.results.append((name, bool(passed), detail))

    @property
    def failed(self) -> list[tuple[str, bool, str]]:
        return [row for row in self.results if not row[1]]

    def report(self) -> int:
        width = max(len(name) for name, _passed, _detail in self.results) + 2
        for name, passed, detail in self.results:
            print(f"[{'PASS' if passed else 'FAIL'}] {name.ljust(width)} {detail}")
        print("-" * 78)
        print(f"{len(self.results) - len(self.failed)}/{len(self.results)} drills passed")
        return 1 if self.failed else 0



def run_drills() -> Drill:
    from app.accounts import AccountService
    from app.db.database import Base, engine
    from app.engines import runner
    from app.engines.service import EngineService
    from app.engines.state import EngineState, EngineTransitionError
    from app.execution.control import DatabaseExecutionControl

    import app.db.models  # noqa: F401 - registers every table on the metadata

    Base.metadata.create_all(engine)

    drill = Drill()
    accounts = AccountService()
    first = accounts.create_account(
        {
            "name": "Drill account",
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "paper",
        }
    )
    second = accounts.create_account(
        {
            "name": "Drill bystander",
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": "paper",
        }
    )
    engine_row = accounts.register_engine(first["id"])
    engine_id = engine_row["engine_id"]

    # 1. A process that died while the engine was running.
    dead = EngineService(owner="old-host:4242")
    dead.claim(engine_id)
    dead.transition(engine_id, EngineState.STARTING, desired=EngineState.RUNNING)
    dead.transition(engine_id, EngineState.RUNNING, desired=EngineState.RUNNING)

    recovered = EngineService(owner="new-host:5151").recover()
    record = EngineService().get(engine_id)
    drill.check(
        "recovery closes a running engine",
        record["state"] == EngineState.STOPPED,
        f"state={record['state']}",
    )
    drill.check(
        "recovery clears the intent",
        record["desired_state"] == "STOPPED" and record["owner"] == "",
        f"desired={record['desired_state']} owner={record['owner']!r}",
    )
    drill.check(
        "recovery records why it stopped",
        "process restart" in (record["last_error"] or ""),
        (record["last_error"] or "")[:60],
    )
    drill.check(
        "recovery is reported to the caller",
        engine_id in recovered,
        f"{len(recovered)} engine(s) recovered",
    )

    # 5. The runner must not resume it on its own.
    code = runner.run(engine_id, factory=lambda *args: None)
    drill.check(
        "a recovered engine cannot restart itself",
        code == runner.EXIT_REFUSED,
        f"runner exit={code}",
    )

    # 2. The global kill switch survives a restart.
    DatabaseExecutionControl().halt("global", "drill: operator halt")
    drill.check(
        "the global kill switch survives a restart",
        DatabaseExecutionControl().load().halted is True,
        "read back by a new service instance",
    )

    # 3. The account halt is durable and scoped.
    DatabaseExecutionControl().halt(f"account:{first['id']}", "drill: account halt")
    control = DatabaseExecutionControl()
    drill.check(
        "the account halt survives a restart",
        control.load(f"account:{first['id']}").halted is True,
        "read back by a new service instance",
    )
    drill.check(
        "another account is not halted by it",
        control.load(f"account:{second['id']}").halted is False,
        "scoped to account:<uuid>",
    )

    # 4. A second owner cannot take a live engine.
    busy = accounts.register_engine(second["id"])
    holder = EngineService(owner="holder:1")
    holder.claim(busy["engine_id"])
    holder.transition(busy["engine_id"], EngineState.STARTING, desired=EngineState.RUNNING)
    refused = False
    try:
        EngineService(owner="thief:2").claim(busy["engine_id"])
    except EngineTransitionError as exc:
        refused = getattr(exc, "code", "") == "ENGINE_OWNED_ELSEWHERE"
    drill.check("a second owner is refused", refused, "ENGINE_OWNED_ELSEWHERE")

    return drill


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="mtaagrid-drill-") as tmp:
        _prepare_database(tmp)
        print("Recovery drill · temporary database · no broker is contacted")
        print("-" * 78)
        return run_drills().report()


if __name__ == "__main__":
    sys.exit(main())
