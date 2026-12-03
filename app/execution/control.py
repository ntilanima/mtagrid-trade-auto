"""Durable execution control state: the kill switch and the daily counter.

Why this module exists
----------------------
Two pieces of state decide whether an order may be sent, and both used to live
only in memory:

* the **kill switch** — an operator who halts trading expects a restart to stay
  halted, not to quietly re-arm the engine;
* the **daily trade counter** — ``MAX_DAILY_TRADES`` is not a limit at all if a
  process restart resets it to zero.

They are persisted in ``execution_control``, keyed by scope, and read back when
an :class:`~app.execution.engine.ExecutionEngine` is constructed.

Fail-closed rules
-----------------
* If the control record cannot be read, the engine starts **halted**
  (``CONTROL_STATE_UNAVAILABLE``): an unknown kill-switch state is treated as
  "halted", never as "clear".
* If the counter cannot be written after a submission, the engine engages its
  own kill switch: the cap can no longer be trusted.
* Releasing the kill switch raises if the release cannot be persisted, instead
  of pretending the switch is off.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.db.models import ExecutionControl

__all__ = [
    "CONTROL_STATE_UNAVAILABLE",
    "ControlRecord",
    "DatabaseExecutionControl",
    "ExecutionControlStore",
    "GLOBAL_SCOPE",
    "InMemoryExecutionControl",
]

logger = logging.getLogger(__name__)

CONTROL_STATE_UNAVAILABLE = "CONTROL_STATE_UNAVAILABLE"
GLOBAL_SCOPE = "global"


@dataclass(frozen=True)
class ControlRecord:
    scope: str
    halted: bool = False
    halt_reason: str = ""
    halted_at: datetime | None = None
    trades_today: int = 0
    day: date | None = None

    def to_dict(self) -> dict:
        return {
            "scope": self.scope,
            "halted": self.halted,
            "halt_reason": self.halt_reason,
            "halted_at": None if self.halted_at is None else self.halted_at.isoformat(),
            "trades_today": self.trades_today,
            "day": None if self.day is None else self.day.isoformat(),
        }


class ExecutionControlStore:
    """Interface: read and write the kill switch and the daily counter."""

    durable: bool = False

    def load(self, scope: str = GLOBAL_SCOPE) -> ControlRecord:
        raise NotImplementedError

    def halt(self, scope: str, reason: str, at: datetime | None = None) -> ControlRecord:
        raise NotImplementedError

    def release(self, scope: str) -> ControlRecord:
        raise NotImplementedError

    def trades_on(self, scope: str, day: date) -> int:
        raise NotImplementedError

    def record_trade(self, scope: str, day: date) -> int:
        raise NotImplementedError


class InMemoryExecutionControl(ExecutionControlStore):
    """Process-local control state, for a non-durable ledger (tests)."""

    durable = False

    def __init__(self) -> None:
        self._records: dict[str, ControlRecord] = {}
        self._lock = threading.Lock()

    def load(self, scope: str = GLOBAL_SCOPE) -> ControlRecord:
        with self._lock:
            return self._records.get(scope, ControlRecord(scope=scope))

    def halt(self, scope: str, reason: str, at: datetime | None = None) -> ControlRecord:
        with self._lock:
            current = self._records.get(scope, ControlRecord(scope=scope))
            record = ControlRecord(
                scope=scope,
                halted=True,
                halt_reason=(reason or "manual")[:200],
                halted_at=at or datetime.now(timezone.utc),
                trades_today=current.trades_today,
                day=current.day,
            )
            self._records[scope] = record
            return record

    def release(self, scope: str) -> ControlRecord:
        with self._lock:
            current = self._records.get(scope, ControlRecord(scope=scope))
            record = ControlRecord(
                scope=scope,
                halted=False,
                halt_reason="",
                halted_at=None,
                trades_today=current.trades_today,
                day=current.day,
            )
            self._records[scope] = record
            return record

    def trades_on(self, scope: str, day: date) -> int:
        with self._lock:
            record = self._records.get(scope)
            if record is None or record.day != day:
                return 0
            return record.trades_today

    def record_trade(self, scope: str, day: date) -> int:
        with self._lock:
            current = self._records.get(scope, ControlRecord(scope=scope))
            count = current.trades_today + 1 if current.day == day else 1
            self._records[scope] = ControlRecord(
                scope=scope,
                halted=current.halted,
                halt_reason=current.halt_reason,
                halted_at=current.halted_at,
                trades_today=count,
                day=day,
            )
            return count


class DatabaseExecutionControl(ExecutionControlStore):
    """SQL-backed control state, so it survives a restart."""

    durable = True

    def __init__(self, session_factory: sessionmaker[Session] | None = None) -> None:
        self._session_factory = session_factory or SessionLocal

    def _session(self) -> Session:
        return self._session_factory()

    def _row(self, session: Session, scope: str) -> ExecutionControl | None:
        return session.execute(
            select(ExecutionControl).where(ExecutionControl.scope == scope)
        ).scalar_one_or_none()

    def load(self, scope: str = GLOBAL_SCOPE) -> ControlRecord:
        session = self._session()
        try:
            row = self._row(session, scope)
            if row is None:
                return ControlRecord(scope=scope)
            return ControlRecord(
                scope=row.scope,
                halted=bool(row.halted),
                halt_reason=row.halt_reason or "",
                halted_at=row.halted_at,
                trades_today=int(row.trades_today or 0),
                day=row.day,
            )
        finally:
            session.close()

    def halt(self, scope: str, reason: str, at: datetime | None = None) -> ControlRecord:
        moment = at or datetime.now(timezone.utc)
        session = self._session()
        try:
            row = self._row(session, scope)
            if row is None:
                row = ExecutionControl(scope=scope, trades_today=0, day=None)
                session.add(row)
            row.halted = True
            row.halt_reason = (reason or "manual")[:200]
            row.halted_at = moment
            row.updated_at = moment
            session.commit()
            return ControlRecord(
                scope=scope,
                halted=True,
                halt_reason=row.halt_reason,
                halted_at=row.halted_at,
                trades_today=int(row.trades_today or 0),
                day=row.day,
            )
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def release(self, scope: str) -> ControlRecord:
        moment = datetime.now(timezone.utc)
        session = self._session()
        try:
            row = self._row(session, scope)
            if row is None:
                row = ExecutionControl(scope=scope, trades_today=0, day=None)
                session.add(row)
            row.halted = False
            row.halt_reason = ""
            row.halted_at = None
            row.updated_at = moment
            session.commit()
            return ControlRecord(
                scope=scope,
                halted=False,
                trades_today=int(row.trades_today or 0),
                day=row.day,
            )
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def trades_on(self, scope: str, day: date) -> int:
        session = self._session()
        try:
            row = self._row(session, scope)
            if row is None or row.day != day:
                return 0
            return int(row.trades_today or 0)
        finally:
            session.close()

    def record_trade(self, scope: str, day: date) -> int:
        session = self._session()
        try:
            row = self._row(session, scope)
            if row is None:
                row = ExecutionControl(scope=scope, trades_today=0, day=None)
                session.add(row)
            if row.day != day:
                row.day = day
                row.trades_today = 0
            row.trades_today = int(row.trades_today or 0) + 1
            row.updated_at = datetime.now(timezone.utc)
            session.commit()
            return int(row.trades_today)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
