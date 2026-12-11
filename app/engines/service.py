"""Durable engine records: the operator's intent, the process's state, and the
counters an operator reads without opening a log.

Two fields matter most:

* ``desired_state`` — what the operator asked for;
* ``state`` — what the process is actually doing.

Keeping them apart is what lets a crash be reported as ``ERROR`` while the
intent stays ``RUNNING``, and what stops a restart from silently re-arming
trading: boot marks every previously-running engine ``STOPPED`` and clears the
owner.
"""

from __future__ import annotations

import logging
import os
import socket
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.config import settings
from app.db.models import TradingAccount, TradingEngineRecord
from app.engines.state import (
    ALLOWED_TRANSITIONS,
    EngineState,
    EngineStateError,
    EngineTransitionError,
    is_active,
)

__all__ = ["EngineService", "default_owner"]

logger = logging.getLogger(__name__)


def default_owner() -> str:
    """``host:pid`` — the identity that may run an engine record."""

    return f"{socket.gethostname()}:{os.getpid()}"[:96]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


class EngineService:
    """Read and write engine records.  No threads, no broker calls."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] | None = None,
        *,
        owner: str | None = None,
        owner_scope: str | None = None,
    ) -> None:
        self._db = session_factory or SessionLocal
        self.owner = owner or default_owner()
        self.owner_scope = (
            owner_scope or settings.owner_scope or "default"
        ).strip().lower()

    def _row(self, session: Session, engine_id: str) -> TradingEngineRecord:
        """Fetch an engine only when its account belongs to this owner scope.

        ``TradingAccount`` documents that a lookup outside the caller's scope
        returns nothing; ``AccountService`` enforces that. Engine reads and
        controls must enforce it too, or a shared database would let one
        deployment list or stop another owner's engines.
        """

        row = session.get(TradingEngineRecord, engine_id)
        if row is None:
            raise EngineStateError(f"engine {engine_id!r} does not exist")
        account = session.get(TradingAccount, row.account_id)
        if (
            account is None
            or account.owner_scope != self.owner_scope
            or account.is_deleted
        ):
            raise EngineStateError(f"engine {engine_id!r} does not exist")
        return row

    # --- reads ---------------------------------------------------------
    def _public(
        self, row: TradingEngineRecord, account: TradingAccount | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "engine_id": row.engine_id,
            "account_id": row.account_id,
            "state": row.state,
            "desired_state": row.desired_state,
            "owner": row.owner,
            "strategy_key": row.strategy_key,
            "risk_profile": row.risk_profile,
            "symbols": list(row.symbols or []),
            "timeframes": list(row.timeframes or []),
            "config": dict(row.config or {}),
            "interval_seconds": int(row.interval_seconds or 60),
            "heartbeat_at": _iso(row.heartbeat_at),
            "last_market_data_at": _iso(row.last_market_data_at),
            "last_execution_at": _iso(row.last_execution_at),
            "last_tick_at": _iso(row.last_tick_at),
            "started_at": _iso(row.started_at),
            "stopped_at": _iso(row.stopped_at),
            "ticks": int(row.ticks or 0),
            "orders_submitted": int(row.orders_submitted or 0),
            "orders_rejected": int(row.orders_rejected or 0),
            "error_state": row.error_state or "",
            "last_error": row.last_error or "",
            "pause_reason": row.pause_reason or "",
            "reconcile_status": row.reconcile_status or "",
            "reconciled_at": _iso(row.reconciled_at),
            "peak_equity": row.peak_equity,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }
        if account is not None:
            payload["account"] = {
                "id": account.id,
                "name": account.name,
                "broker": account.broker,
                "environment": account.environment,
                "execution_mode": account.execution_mode,
                "currency": account.currency,
                "status": account.status,
            }
        return payload

    def get(self, engine_id: str) -> dict[str, Any]:
        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is None:
                raise EngineStateError(f"engine {engine_id!r} does not exist")
            account = session.get(TradingAccount, row.account_id)
            return self._public(row, account)
        finally:
            session.close()

    def for_account(self, account_id: str) -> dict[str, Any] | None:
        session = self._db()
        try:
            account = session.get(TradingAccount, account_id)
            if (
            account is None
            or account.owner_scope != self.owner_scope
            or account.is_deleted
        ):
                return None
            row = session.execute(
                select(TradingEngineRecord).where(
                    TradingEngineRecord.account_id == account_id
                )
            ).scalars().first()
            if row is None:
                return None
            return self._public(row, account)
        finally:
            session.close()

    def list(self) -> list[dict[str, Any]]:
        session = self._db()
        try:
            rows = session.execute(
                select(TradingEngineRecord, TradingAccount)
                .join(TradingAccount, TradingAccount.id == TradingEngineRecord.account_id)
                .where(
                    TradingAccount.owner_scope == self.owner_scope,
                    TradingAccount.is_deleted.is_(False),
                )
                .order_by(TradingEngineRecord.state, TradingAccount.name)
            ).all()
            return [self._public(row, account) for row, account in rows]
        finally:
            session.close()

    # --- intent --------------------------------------------------------
    def set_desired(self, engine_id: str, desired: str) -> None:
        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is None:
                raise EngineStateError(f"engine {engine_id!r} does not exist")
            row.desired_state = desired
            session.commit()
        finally:
            session.close()

    def claim(
        self,
        engine_id: str,
        *,
        interval_seconds: int | None = None,
        min_interval: int = 10,
    ) -> dict[str, Any]:
        """Take ownership of an engine record for this process.

        A record owned by another live ``host:pid`` is refused: two processes
        must never drive one account.  A record left behind by a dead process is
        recovered (its owner is cleared by :meth:`recover`).
        """

        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is None:
                raise EngineStateError(f"engine {engine_id!r} does not exist")
            if row.owner and row.owner != self.owner and is_active(row.state):
                raise EngineTransitionError(
                    f"engine {engine_id!r} is owned by {row.owner} in state "
                    f"{row.state}; stop it there before starting it here",
                    code="ENGINE_OWNED_ELSEWHERE",
                )
            row.owner = self.owner
            if interval_seconds is not None:
                # A production floor of ten seconds; drills and the soak harness
                # pass a lower one explicitly rather than editing the record.
                row.interval_seconds = max(int(min_interval), int(interval_seconds))
            session.commit()
            account = session.get(TradingAccount, row.account_id)
            return self._public(row, account)
        finally:
            session.close()

    def transition(
        self,
        engine_id: str,
        state: str,
        *,
        desired: str | None = None,
        error: str | None = None,
        pause_reason: str | None = None,
        touch_started: bool = False,
        touch_stopped: bool = False,
        release_owner: bool = False,
    ) -> dict[str, Any]:
        target = (state or "").upper()
        if target not in EngineState.ALL:
            raise EngineTransitionError(f"unknown engine state {state!r}")
        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is None:
                raise EngineStateError(f"engine {engine_id!r} does not exist")
            current = (row.state or EngineState.STOPPED).upper()
            if target != current and target not in ALLOWED_TRANSITIONS.get(current, ()):
                raise EngineTransitionError(
                    f"{current} -> {target} is not an allowed engine transition"
                )
            row.state = target
            if desired is not None:
                row.desired_state = desired.upper()
            if error is not None:
                row.last_error = error[:240]
                row.error_state = error[:200]
            if pause_reason is not None:
                row.pause_reason = pause_reason[:200]
            if touch_started:
                row.started_at = _utc_now()
                row.stopped_at = None
                row.last_error = ""
                row.error_state = ""
            if touch_stopped:
                row.stopped_at = _utc_now()
            if release_owner:
                row.owner = ""
            session.commit()
            return self._public(row)
        finally:
            session.close()

    def clear_owner(self, engine_id: str) -> None:
        """Release the owner without touching the state (process-mode start).

        The API process asks for an engine, then the child claims it.  Clearing the
        owner first is what lets the child claim a record the API just moved to
        STARTING.
        """

        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is not None:
                row.owner = ""
                session.commit()
        finally:
            session.close()

    # --- runtime reporting ---------------------------------------------
    def heartbeat(
        self,
        engine_id: str,
        *,
        tick: bool = True,
        market_data: bool = False,
        executed: bool = False,
        error: str | None = None,
    ) -> None:
        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is None:
                return
            now = _utc_now()
            row.heartbeat_at = now
            if tick:
                row.last_tick_at = now
                row.ticks = int(row.ticks or 0) + 1
            if market_data:
                row.last_market_data_at = now
            if executed:
                row.last_execution_at = now
            if error is not None:
                row.last_error = error[:240]
                row.error_state = error[:200]
            session.commit()
        finally:
            session.close()

    def bump_orders(self, engine_id: str, *, submitted: int = 0, rejected: int = 0) -> None:
        if not submitted and not rejected:
            return
        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is None:
                return
            row.orders_submitted = int(row.orders_submitted or 0) + int(submitted)
            row.orders_rejected = int(row.orders_rejected or 0) + int(rejected)
            session.commit()
        finally:
            session.close()

    def record_peak(self, engine_id: str, equity: float | None) -> float | None:
        if equity is None:
            return None
        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is None:
                return None
            peak = max(float(row.peak_equity or 0.0), float(equity))
            row.peak_equity = peak
            session.commit()
            return peak
        finally:
            session.close()

    def record_reconcile(self, engine_id: str, status: str) -> None:
        session = self._db()
        try:
            row = self._row(session, engine_id)
            if row is None:
                return
            row.reconcile_status = status[:240]
            row.reconciled_at = _utc_now()
            session.commit()
        finally:
            session.close()

    # --- process lifecycle ---------------------------------------------
    def recover(self, *, owner: str | None = None) -> list[str]:
        """Mark engines left running by another process as stopped.

        A restart must not silently resume trading.  The intent is preserved in
        ``last_error`` so an operator can see why the engine is not running.
        """

        me = owner or self.owner
        recovered: list[str] = []
        session = self._db()
        try:
            rows = session.execute(
                select(TradingEngineRecord)
                .join(TradingAccount, TradingAccount.id == TradingEngineRecord.account_id)
                .where(
                    TradingAccount.owner_scope == self.owner_scope,
                    TradingAccount.is_deleted.is_(False),
                    TradingEngineRecord.state.in_(list((
                        EngineState.STARTING,
                        EngineState.RUNNING,
                        EngineState.PAUSED,
                        EngineState.RECOVERING,
                        EngineState.STOPPING,
                    )))
                )
            ).scalars().all()
            for row in rows:
                if row.owner == me:
                    continue
                previous = row.state
                row.state = EngineState.STOPPED
                #: ``desired_state`` is the operator's intent and is deliberately
                #: preserved here.  The worker (``state``) is not running after a
                #: restart, but the wish to trade survives it; the autonomous
                #: service (or an explicit operator start) re-arms eligible
                #: engines after validating readiness.  Clearing intent here
                #: would make a restart indistinguishable from a deliberate stop.
                row.owner = ""
                row.stopped_at = _utc_now()
                row.last_error = (
                    f"process restart: {previous} in {row.owner or 'an unknown process'} "
                    "was closed; start the engine again to resume"
                )[:240]
                row.error_state = row.last_error
                recovered.append(row.engine_id)
            session.commit()
        finally:
            session.close()
        if recovered:
            logger.warning(
                "Engines recovered as stopped after a restart",
                extra={"event": "engines_recovered", "count": len(recovered)},
            )
        return recovered

    def release(
        self,
        engine_id: str,
        *,
        state: str = EngineState.STOPPED,
        error: str | None = None,
    ) -> None:
        """Force a record into a terminal state, bypassing the transition table.

        Only used where the transition table would refuse but reality has already
        moved on: an emergency stop of an engine owned by another process, and
        startup recovery.
        """

        session = self._db()
        try:
            row = session.get(TradingEngineRecord, engine_id)
            if row is None:
                return
            account = session.get(TradingAccount, row.account_id)
            if (
            account is None
            or account.owner_scope != self.owner_scope
            or account.is_deleted
        ):
                return
            row.state = state
            row.desired_state = state
            row.owner = ""
            row.stopped_at = _utc_now()
            if error is not None:
                row.last_error = error[:240]
                row.error_state = error[:200]
            session.commit()
        finally:
            session.close()
