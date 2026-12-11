"""The execution lifecycle log.

Why this exists
---------------
``execution_records`` answers *"what is the state of this order now?"*.  That is
what duplicate protection needs, and it is all it needs.  It cannot answer
*"what happened to this order?"* — a signal rejected by the risk gate, retried on
the next bar and then filled looks like one filled row, and the rejection
disappears.

The Execution Centre has to show the path, so every stage is appended here as an
immutable event:

    data → signal → risk → portfolio → authorisation → submission
         → acknowledgement → position → modification → closure → reconciliation

Rules
-----
* **Append only.** Nothing updates or deletes an event; a correction is a new
  event. The row is the audit trail, not a cache.
* **Never blocks trading.** ``ExecutionEngine._event`` swallows a storage
  failure, logs it and increments a counter. An audit outage must not stop a
  protective close or fabricate a success.
* **Fixed vocabulary.** ``stage`` and ``outcome`` are validated against the
  tuples below, so a typo cannot invent a stage the console never renders.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.db.models import ExecutionEvent as ExecutionEventRow

__all__ = [
    "ExecutionEvent",
    "ExecutionEventStore",
    "InMemoryExecutionEventStore",
    "DatabaseExecutionEventStore",
    "OUTCOMES",
    "STAGES",
    "build_timeline",
    "reconciliation_disputed",
    "summarise",
]

#: Every stage the console renders, in lifecycle order.
STAGES: tuple[str, ...] = (
    "data",
    "signal",
    "risk",
    "portfolio",
    "authorisation",
    "submission",
    "acknowledgement",
    "position",
    "modification",
    "closure",
    "reconciliation",
)

#: ``ok``/``info`` are neutral, ``pending`` is in flight, ``rejected`` is a
#: refusal and ``uncertain`` is an outcome that must be reconciled.
OUTCOMES: tuple[str, ...] = ("ok", "info", "pending", "rejected", "uncertain")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ExecutionEvent:
    """One immutable step in an execution's life."""

    client_order_id: str
    broker: str
    stage: str
    outcome: str
    account_id: str | None = None
    symbol: str = ""
    side: str = ""
    code: str = ""
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=_utc_now)
    #: Assigned by the store, not by the caller.
    id: int | None = None

    def __post_init__(self) -> None:
        if not (self.client_order_id or "").strip():
            raise ValueError("an execution event needs a client_order_id")
        if self.stage not in STAGES:
            raise ValueError(
                f"unknown execution stage {self.stage!r}; expected one of {STAGES}"
            )
        if self.outcome not in OUTCOMES:
            raise ValueError(
                f"unknown execution outcome {self.outcome!r}; expected one of {OUTCOMES}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "client_order_id": self.client_order_id,
            "broker": self.broker,
            "account_id": self.account_id,
            "stage": self.stage,
            "outcome": self.outcome,
            "symbol": self.symbol,
            "side": self.side,
            "code": self.code,
            "message": self.message,
            "detail": dict(self.detail or {}),
            "at": self.created_at.isoformat(),
        }


class ExecutionEventStore(ABC):
    """Where lifecycle events are kept."""

    durable: bool = False

    @abstractmethod
    def append(self, event: ExecutionEvent) -> ExecutionEvent: ...

    @abstractmethod
    def for_order(self, broker: str, client_order_id: str) -> list[ExecutionEvent]:
        """Every event for one order, in the order it happened."""

    @abstractmethod
    def recent(self, limit: int = 200) -> list[ExecutionEvent]:
        """The most recent events across all orders, oldest first."""

    @abstractmethod
    def has(self, client_order_id: str, stage: str, code: str) -> bool:
        """Whether this exact event is already recorded for this order.

        The durable half of the de-duplication guard: an engine that restarts
        must not append a standing refusal it already wrote before the restart.
        """


class InMemoryExecutionEventStore(ExecutionEventStore):
    """Process-local log, for tests and the simulated terminal."""

    durable = False

    def __init__(self) -> None:
        self._events: list[ExecutionEvent] = []
        self._sequence = 0

    def append(self, event: ExecutionEvent) -> ExecutionEvent:
        self._sequence += 1
        stored = ExecutionEvent(
            client_order_id=event.client_order_id,
            broker=event.broker,
            account_id=event.account_id,
            stage=event.stage,
            outcome=event.outcome,
            symbol=event.symbol,
            side=event.side,
            code=event.code,
            message=event.message,
            detail=dict(event.detail or {}),
            created_at=event.created_at,
            id=self._sequence,
        )
        self._events.append(stored)
        return stored

    def for_order(self, broker: str, client_order_id: str) -> list[ExecutionEvent]:
        return [
            event
            for event in self._events
            if event.client_order_id == client_order_id
            and (not broker or event.broker == broker)
        ]

    def recent(self, limit: int = 200) -> list[ExecutionEvent]:
        return self._events[-max(1, int(limit)) :]

    def has(self, client_order_id: str, stage: str, code: str) -> bool:
        return any(
            event.client_order_id == client_order_id
            and event.stage == stage
            and event.code == code
            for event in self._events
        )

    def clear(self) -> None:
        self._events.clear()
        self._sequence = 0


class DatabaseExecutionEventStore(ExecutionEventStore):
    """SQL-backed log: the path survives a restart, like the ledger row does."""

    durable = True

    def __init__(self, session_factory: sessionmaker[Session] | None = None) -> None:
        self._session_factory = session_factory or SessionLocal

    def _session(self) -> Session:
        return self._session_factory()

    @staticmethod
    def _to_event(row: ExecutionEventRow) -> ExecutionEvent:
        return ExecutionEvent(
            client_order_id=row.client_order_id,
            broker=row.broker,
            account_id=row.account_id,
            stage=row.stage,
            outcome=row.outcome,
            symbol=row.symbol or "",
            side=row.side or "",
            code=row.code or "",
            message=row.message or "",
            detail=dict(row.detail or {}),
            created_at=row.created_at,
            id=row.id,
        )

    def append(self, event: ExecutionEvent) -> ExecutionEvent:
        session = self._session()
        try:
            row = ExecutionEventRow(
                account_id=event.account_id,
                client_order_id=event.client_order_id,
                broker=event.broker,
                stage=event.stage,
                outcome=event.outcome,
                symbol=event.symbol,
                side=event.side,
                code=event.code,
                message=event.message,
                detail=dict(event.detail or {}),
                created_at=event.created_at,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return self._to_event(row)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def for_order(self, broker: str, client_order_id: str) -> list[ExecutionEvent]:
        session = self._session()
        try:
            statement = select(ExecutionEventRow).where(
                ExecutionEventRow.client_order_id == client_order_id
            )
            if broker:
                statement = statement.where(ExecutionEventRow.broker == broker)
            rows = session.execute(statement.order_by(ExecutionEventRow.id)).scalars()
            return [self._to_event(row) for row in rows]
        finally:
            session.close()

    def has(self, client_order_id: str, stage: str, code: str) -> bool:
        """One indexed lookup: does this exact standing event already exist?"""

        session = self._session()
        try:
            row = session.execute(
                select(ExecutionEventRow.id)
                .where(
                    ExecutionEventRow.client_order_id == client_order_id,
                    ExecutionEventRow.stage == stage,
                    ExecutionEventRow.code == code,
                )
                .limit(1)
            ).first()
            return row is not None
        finally:
            session.close()

    def recent(self, limit: int = 200) -> list[ExecutionEvent]:
        session = self._session()
        try:
            rows = (
                session.execute(
                    select(ExecutionEventRow)
                    .order_by(ExecutionEventRow.id.desc())
                    .limit(max(1, int(limit)))
                )
                .scalars()
                .all()
            )
            return [self._to_event(row) for row in reversed(rows)]
        finally:
            session.close()

    def for_orders(
        self, client_order_ids: Sequence[str], limit: int = 2_000
    ) -> list[ExecutionEvent]:
        """Every event for a set of orders, oldest first (one query)."""

        ids = [key for key in client_order_ids if key]
        if not ids:
            return []
        session = self._session()
        try:
            rows = (
                session.execute(
                    select(ExecutionEventRow)
                    .where(ExecutionEventRow.client_order_id.in_(ids))
                    .order_by(ExecutionEventRow.id)
                    .limit(max(1, int(limit)))
                )
                .scalars()
                .all()
            )
            return [self._to_event(row) for row in rows]
        finally:
            session.close()


def _derived_status(events: Sequence[ExecutionEvent]) -> str:
    """The status of an execution that has events but no ledger row.

    Used for a signal refused before an order existed (kill switch, low
    confidence, authorisation): there is no ledger row, and inventing one would
    mean inventing a reserved order id.
    """

    stages = {event.stage for event in events}
    outcomes = {event.outcome for event in events}
    if "position" in stages:
        return "filled"
    if "closure" in stages and "ok" in {e.outcome for e in events if e.stage == "closure"}:
        return "closed"
    if "reconciliation" in stages and "uncertain" in outcomes:
        return "uncertain"
    if "rejected" in outcomes:
        return "rejected"
    if "submission" in stages:
        return "submitted"
    return "unknown"


def _latency_ms(created: Any, updated: Any) -> float | None:
    try:
        start = datetime.fromisoformat(str(created))
        end = datetime.fromisoformat(str(updated))
    except (TypeError, ValueError):
        return None
    return round((end - start).total_seconds() * 1000.0, 1)


def _newest(*values: Any) -> str | None:
    """The latest ISO timestamp, ignoring anything unparseable.

    A lifecycle event is activity: a reconciliation recorded today must sort a
    row above one whose ledger update was yesterday, even though the ledger row
    itself was written earlier.
    """

    best: datetime | None = None
    best_text: str | None = None
    for value in values:
        if not value:
            continue
        text = str(value)
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            # SQLite hands back naive datetimes; treat them as UTC so a naive
            # ledger timestamp and an aware event timestamp remain comparable.
            parsed = parsed.replace(tzinfo=timezone.utc)
        if best is None or parsed > best:
            best = parsed
            best_text = text
    return best_text


def build_timeline(
    ledger: dict[str, Any] | None,
    events: Sequence[ExecutionEvent],
) -> dict[str, Any]:
    """One execution: the ledger's current state plus the path that produced it.

    ``ledger`` is ``LedgerEntry.to_dict()`` or ``None`` for a signal that never
    became an order. Storing nothing derived in the database keeps a single
    source of truth: the timeline is computed from the two durable records.
    """

    ordered = list(events)
    latest = ordered[-1] if ordered else None
    row = ledger or {}
    signal_event = next((event for event in ordered if event.stage == "signal"), None)
    signal_detail = dict(signal_event.detail) if signal_event else {}
    closure_event = next(
        (event for event in reversed(ordered) if event.stage == "closure"), None
    )
    closure_detail = dict(closure_event.detail) if closure_event else {}

    stages: dict[str, str] = {}
    for event in ordered:
        stages[event.stage] = event.outcome

    client_order_id = row.get("client_order_id") or (
        latest.client_order_id if latest else ""
    )
    broker = row.get("broker") or (latest.broker if latest else "")
    symbol = (
        row.get("symbol")
        or (signal_event.symbol if signal_event else "")
        or (latest.symbol if latest else "")
    )
    side = (
        row.get("side")
        or (signal_event.side if signal_event else "")
        or (latest.side if latest else "")
    )
    created_at = row.get("created_at") or (
        ordered[0].created_at.isoformat() if ordered else None
    )
    updated_at = row.get("updated_at") or (
        latest.created_at.isoformat() if latest else None
    )
    status = row.get("status") or _derived_status(ordered)

    return {
        "client_order_id": client_order_id,
        "broker": broker,
        "symbol": symbol,
        "side": (side or "").lower(),
        "status": status,
        "mode": row.get("mode") or "",
        "volume": row.get("volume"),
        "filled_volume": row.get("filled_volume"),
        "average_price": row.get("average_price"),
        "stop_price": row.get("stop_price"),
        "target_price": row.get("target_price"),
        "broker_order_id": row.get("broker_order_id"),
        # Realised money: the ledger's own column first, then what the closure
        # event carried (an execution that never had a ledger row).
        "commission": (
            row.get("commission")
            if row.get("commission") is not None
            else closure_detail.get("commission")
        ),
        "swap": (
            row.get("swap") if row.get("swap") is not None else closure_detail.get("swap")
        ),
        "profit": (
            row.get("profit")
            if row.get("profit") is not None
            else closure_detail.get("profit")
        ),
        "code": row.get("code") or (latest.code if latest else ""),
        "message": row.get("message") or (latest.message if latest else ""),
        "created_at": created_at,
        "updated_at": updated_at,
        "last_at": _newest(
            updated_at, None if latest is None else latest.created_at.isoformat()
        ),
        "latency_ms": _latency_ms(created_at, updated_at),
        "signal": {
            "strategy": signal_detail.get("strategy", ""),
            "timeframe": signal_detail.get("timeframe", ""),
            "entry": signal_detail.get("entry"),
            "stop": signal_detail.get("stop"),
            "target": signal_detail.get("target"),
            "bar_time": signal_detail.get("bar_time"),
            "reasons": list(signal_detail.get("reasons") or ()),
        },
        "stages": stages,
        "stages_seen": [stage for stage in STAGES if stage in stages],
        "events": [event.to_dict() for event in ordered],
        # A ledger row written before this feature existed has no events: the
        # console says so instead of drawing a fabricated history.
        "derived_from_ledger": not ordered,
        "has_ledger": bool(ledger),
        #: Reconciliation said the broker and the ledger disagree. ``status`` is not
        #: rewritten by reconciliation, so this is the only field that carries it.
        "disputed": reconciliation_disputed({"status": status, "stages": stages, "events": ordered}),
    }


def reconciliation_disputed(item: Mapping[str, Any] | dict[str, Any]) -> bool:
    """True when nothing can be trusted about this execution's broker state.

    ``status`` is the ledger's *last written* state and reconciliation never rewrites it:
    five live rows here read ``submitted`` while every one of their events was
    ``reconciliation / uncertain / BROKER_POSITION_MISSING`` — the broker had no position
    for the order at all. Counting only ``status == 'uncertain'`` reported zero uncertain
    orders for those rows, and the console's warning could never fire.
    """

    if str(item.get("status") or "") in ("uncertain", "timeout"):
        return True
    stages = item.get("stages") or {}
    if "uncertain" in {str(value) for value in stages.values()}:
        return True
    return any(
        getattr(event, "outcome", None) == "uncertain"
        for event in (item.get("events") or [])
    )


def summarise(executions: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Counts for the Execution Centre header, derived from the rows shown."""

    summary: dict[str, Any] = {
        "total": len(executions),
        "filled": 0,
        "rejected": 0,
        "open": 0,
        "uncertain": 0,
        "closed": 0,
        "by_broker": {},
        "with_events": 0,
    }
    for item in executions:
        status = str(item.get("status") or "")
        if reconciliation_disputed(item):
            #: Checked first: a disputed execution is counted as uncertain even when the
            #: ledger still says submitted, because the broker state is unknown.
            summary["uncertain"] += 1
        elif status in ("filled", "partially_filled"):
            summary["filled"] += 1
        elif status == "rejected":
            summary["rejected"] += 1
        elif status == "closed":
            summary["closed"] += 1
        else:
            summary["open"] += 1
        broker = str(item.get("broker") or "unknown")
        summary["by_broker"][broker] = summary["by_broker"].get(broker, 0) + 1
        if item.get("events"):
            summary["with_events"] += 1
    return summary
