"""Persistent idempotency ledger for broker orders.

The rule this module enforces: an order is **reserved locally and committed**
before the broker is contacted, keyed by ``(broker, client_order_id)``.  A
timeout, an ambiguous reply, a retry or a process restart therefore finds the
reservation and refuses to send the same signal again, instead of relying on an
in-memory set that a restart would forget.

Two implementations are provided: :class:`DatabaseExecutionStore` for the
application and :class:`InMemoryExecutionStore` for tests and the simulated
terminal.
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.broker.errors import OrderNotFound
from app.broker.models import OrderRequest, OrderResult, OrderStatus
from app.db.database import SessionLocal
from app.db.models import ExecutionRecord

__all__ = [
    "DatabaseExecutionStore",
    "ExecutionStore",
    "InMemoryExecutionStore",
    "LedgerEntry",
    "LedgerKey",
]

#: Statuses after which the broker may still hold something for the order.
#: ``filled`` stays open because the *position* is still open: the order
#: status and the position state are different things.  Only a close, a
#: cancellation or a rejection removes a key from the open set.
OPEN_STATUSES = ("reserved", "submitted", "partial", "filled", "unknown")

#: A reservation the engine marked closed: the position is flat at the broker,
#: so whatever money the broker reported for it is realised.  Cancellations and
#: rejections are terminal too, but they never traded and are excluded by design
#: — counting them as losses would invent a loss.
CLOSED_STATUSES = ("closed",)


@dataclass(frozen=True)
class LedgerKey:
    broker: str
    client_order_id: str

    def __str__(self) -> str:  # pragma: no cover - diagnostics only
        return f"{self.broker}:{self.client_order_id}"


@dataclass(frozen=True)
class LedgerEntry:
    """One reserved order and everything learned about it since."""

    client_order_id: str
    broker: str
    symbol: str
    #: The trading account this order belongs to. ``None`` for rows written
    #: before accounts existed; the per-account engine always sets it.
    account_id: str | None = None
    status: str = OrderStatus.SUBMITTED.value
    signal_id: str = ""
    side: str = ""
    order_type: str = "market"
    volume: float = 0.0
    stop_price: float = 0.0
    target_price: float | None = None
    broker_order_id: str | None = None
    filled_volume: float = 0.0
    average_price: float | None = None
    #: Realised money the broker reported for this order. ``None`` means the
    #: broker did not report it; it is never defaulted to zero, because paying
    #: nothing and not knowing are different facts.
    commission: float | None = None
    swap: float | None = None
    profit: float | None = None
    code: str = ""
    message: str = ""
    mode: str = "demo"
    request: Mapping[str, Any] | None = None
    created_at: datetime = datetime.min
    updated_at: datetime = datetime.min

    @property
    def key(self) -> LedgerKey:
        return LedgerKey(self.broker, self.client_order_id)

    @property
    def open(self) -> bool:
        return self.status in OPEN_STATUSES

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_order_id": self.client_order_id,
            "broker": self.broker,
            "signal_id": self.signal_id,
            "symbol": self.symbol,
            "side": self.side,
            "order_type": self.order_type,
            "volume": round(float(self.volume), 4),
            "stop_price": self.stop_price,
            "target_price": self.target_price,
            "status": self.status,
            "broker_order_id": self.broker_order_id,
            "filled_volume": round(float(self.filled_volume), 4),
            "average_price": self.average_price,
            "commission": self.commission,
            "swap": self.swap,
            "profit": self.profit,
            "code": self.code,
            "message": self.message,
            "mode": self.mode,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }

    @classmethod
    def from_request(
        cls,
        request: OrderRequest,
        *,
        broker: str,
        mode: str,
        account_id: str | None = None,
    ) -> "LedgerEntry":
        now = datetime.now(timezone.utc)
        return cls(
            client_order_id=request.client_order_id,
            broker=broker,
            symbol=request.symbol,
            account_id=account_id,
            signal_id=request.signal_id,
            side=request.side.value,
            order_type=request.order_type.value,
            volume=float(request.volume),
            stop_price=float(request.stop_price),
            target_price=request.target_price,
            mode=mode,
            request=request.to_audit_dict(),
            created_at=now,
            updated_at=now,
        )

    def with_result(self, result: OrderResult) -> "LedgerEntry":
        # cTrader identifies an execution by ``order.orderId`` but a position by
        # ``position.positionId``; those are different numbers.  The position id
        # is persisted alongside the audit request (the JSON column that already
        # survives a restart) so a close or a reconcile can find the row again.
        request = dict(self.request or {})
        position_id = _position_id_from(result.raw)
        if position_id is not None:
            request["position_id"] = position_id
        return replace(
            self,
            status=result.status.value,
            broker_order_id=result.broker_order_id or self.broker_order_id,
            filled_volume=result.filled_volume or self.filled_volume,
            average_price=(
                result.average_price
                if result.average_price is not None
                else self.average_price
            ),
            commission=(
                result.commission if result.commission is not None else self.commission
            ),
            swap=result.swap if result.swap is not None else self.swap,
            profit=result.profit if result.profit is not None else self.profit,
            code=result.code,
            message=result.message,
            request=request,
            updated_at=result.recorded_at,
        )


def _position_id_from(raw: Mapping[str, Any] | None) -> str | None:
    """The broker position id carried by an execution event, if any."""

    if not isinstance(raw, Mapping):
        return None
    for key in ("position", "order"):
        node = raw.get(key)
        if isinstance(node, Mapping) and node.get("positionId") is not None:
            return str(node["positionId"])
    return None


def entry_position_id(entry: "LedgerEntry") -> str | None:
    """The position a ledger row refers to: recorded id first, order id second."""

    request = entry.request if isinstance(entry.request, Mapping) else {}
    recorded = request.get("position_id")
    if recorded:
        return str(recorded)
    return None


class ExecutionStore(ABC):
    """Where reservations and outcomes are persisted."""

    @abstractmethod
    def reserve(self, entry: LedgerEntry) -> bool:
        """Persist ``entry``; return ``False`` when the key already exists."""

    @abstractmethod
    def update(self, entry: LedgerEntry) -> LedgerEntry: ...

    @abstractmethod
    def get(self, broker: str, client_order_id: str) -> LedgerEntry | None: ...

    @abstractmethod
    def open_entries(self, broker: str | None = None) -> list[LedgerEntry]: ...

    @abstractmethod
    def recent(self, limit: int = 50) -> list[LedgerEntry]: ...

    @abstractmethod
    def closed_entries(
        self, broker: str | None = None, limit: int = 500, mode: str | None = None
    ) -> list[LedgerEntry]:
        """Closed reservations, newest first: the realised-trade history.

        ``mode`` filters by the environment the row was opened in (``demo`` or
        ``live``), so a demo account's realised money can never be presented as
        a live account's. ``None`` returns both.
        """


class _MemoryState:
    def __init__(self) -> None:
        self.entries: dict[LedgerKey, LedgerEntry] = {}
        self.lock = threading.Lock()


class InMemoryExecutionStore(ExecutionStore):
    """Process-local ledger with identical duplicate semantics to the database."""

    def __init__(self) -> None:
        self._state = _MemoryState()

    def reserve(self, entry: LedgerEntry) -> bool:
        with self._state.lock:
            if entry.key in self._state.entries:
                return False
            self._state.entries[entry.key] = entry
            return True

    def update(self, entry: LedgerEntry) -> LedgerEntry:
        with self._state.lock:
            if entry.key not in self._state.entries:  # pragma: no cover - defensive
                raise OrderNotFound(
                    f"no reservation for {entry.broker}:{entry.client_order_id}"
                )
            self._state.entries[entry.key] = entry
            return entry

    def get(self, broker: str, client_order_id: str) -> LedgerEntry | None:
        with self._state.lock:
            return self._state.entries.get(LedgerKey(broker, client_order_id))

    def open_entries(self, broker: str | None = None) -> list[LedgerEntry]:
        with self._state.lock:
            entries = [
                entry
                for entry in self._state.entries.values()
                if entry.open and (broker is None or entry.broker == broker)
            ]
        return sorted(entries, key=lambda entry: entry.created_at)

    def recent(self, limit: int = 50) -> list[LedgerEntry]:
        with self._state.lock:
            entries = sorted(
                self._state.entries.values(),
                key=lambda entry: entry.updated_at,
                reverse=True,
            )
        return entries[: max(1, limit)]

    def closed_entries(
        self, broker: str | None = None, limit: int = 500, mode: str | None = None
    ) -> list[LedgerEntry]:
        with self._state.lock:
            entries = [
                entry
                for entry in self._state.entries.values()
                if entry.status in CLOSED_STATUSES
                and (broker is None or entry.broker == broker)
                and (mode is None or entry.mode == mode)
            ]
        entries.sort(key=lambda entry: entry.updated_at, reverse=True)
        return entries[: max(1, limit)]


def _to_entry(record: ExecutionRecord) -> LedgerEntry:
    return LedgerEntry(
        client_order_id=record.client_order_id,
        broker=record.broker,
        symbol=record.symbol,
        account_id=getattr(record, "account_id", None),
        status=record.status,
        signal_id=record.signal_id,
        side=record.side,
        order_type=record.order_type,
        volume=float(record.volume),
        stop_price=float(record.stop_price),
        target_price=record.target_price,
        broker_order_id=record.broker_order_id,
        filled_volume=float(record.filled_volume),
        average_price=record.average_price,
        commission=record.commission,
        swap=record.swap,
        profit=record.profit,
        code=record.code,
        message=record.message,
        mode=record.mode,
        request=dict(record.request or {}),
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


class DatabaseExecutionStore(ExecutionStore):
    """SQL-backed ledger: survives restarts and concurrent processes."""

    def __init__(self, session_factory: sessionmaker[Session] | None = None) -> None:
        self._session_factory = session_factory or SessionLocal

    def _session(self) -> Session:
        return self._session_factory()

    def reserve(self, entry: LedgerEntry) -> bool:
        session = self._session()
        try:
            session.add(
                ExecutionRecord(
                    client_order_id=entry.client_order_id,
                    broker=entry.broker,
                    account_id=entry.account_id,
                    signal_id=entry.signal_id,
                    symbol=entry.symbol,
                    side=entry.side,
                    order_type=entry.order_type,
                    volume=entry.volume,
                    stop_price=entry.stop_price,
                    target_price=entry.target_price,
                    status=entry.status,
                    broker_order_id=entry.broker_order_id,
                    filled_volume=entry.filled_volume,
                    average_price=entry.average_price,
                    commission=entry.commission,
                    swap=entry.swap,
                    profit=entry.profit,
                    code=entry.code,
                    message=entry.message,
                    mode=entry.mode,
                    request=dict(entry.request or {}),
                    created_at=entry.created_at,
                    updated_at=entry.updated_at,
                )
            )
            session.commit()
            return True
        except IntegrityError:
            session.rollback()
            return False
        finally:
            session.close()

    def update(self, entry: LedgerEntry) -> LedgerEntry:
        session = self._session()
        try:
            record = session.execute(
                select(ExecutionRecord).where(
                    ExecutionRecord.broker == entry.broker,
                    ExecutionRecord.client_order_id == entry.client_order_id,
                )
            ).scalar_one_or_none()
            if record is None:
                raise OrderNotFound(
                    f"no reservation for {entry.broker}:{entry.client_order_id}"
                )
            record.status = entry.status
            # The sized volume and the bracket are only known after the risk
            # gate runs, so they are written here as well as at reservation time.
            record.volume = float(entry.volume or 0.0)
            record.stop_price = float(entry.stop_price or 0.0)
            record.target_price = entry.target_price
            # Costs stay NULL until the broker reports them; writing 0.0 here
            # would turn "not reported" into "free".
            record.commission = entry.commission
            record.swap = entry.swap
            record.profit = entry.profit
            record.broker_order_id = entry.broker_order_id
            record.filled_volume = entry.filled_volume
            record.average_price = entry.average_price
            record.code = entry.code
            record.message = entry.message
            # The audit blob also carries the broker *position* id learned from
            # the execution event; without persisting it a close can never be
            # matched back to its ledger row (cTrader order ids and position ids
            # are different numbers).
            record.request = dict(entry.request or {})
            record.updated_at = entry.updated_at
            session.commit()
            return entry
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def get(self, broker: str, client_order_id: str) -> LedgerEntry | None:
        session = self._session()
        try:
            record = session.execute(
                select(ExecutionRecord).where(
                    ExecutionRecord.broker == broker,
                    ExecutionRecord.client_order_id == client_order_id,
                )
            ).scalar_one_or_none()
            return None if record is None else _to_entry(record)
        finally:
            session.close()

    def open_entries(self, broker: str | None = None) -> list[LedgerEntry]:
        session = self._session()
        try:
            statement = select(ExecutionRecord).where(
                ExecutionRecord.status.in_(OPEN_STATUSES)
            )
            if broker is not None:
                statement = statement.where(ExecutionRecord.broker == broker)
            records = session.execute(
                statement.order_by(ExecutionRecord.created_at)
            ).scalars()
            return [_to_entry(record) for record in records]
        finally:
            session.close()

    def recent(self, limit: int = 50) -> list[LedgerEntry]:
        session = self._session()
        try:
            records = session.execute(
                select(ExecutionRecord)
                .order_by(ExecutionRecord.updated_at.desc())
                .limit(max(1, limit))
            ).scalars()
            return [_to_entry(record) for record in records]
        finally:
            session.close()

    def closed_entries(
        self, broker: str | None = None, limit: int = 500, mode: str | None = None
    ) -> list[LedgerEntry]:
        session = self._session()
        try:
            statement = select(ExecutionRecord).where(
                ExecutionRecord.status.in_(CLOSED_STATUSES)
            )
            if broker is not None:
                statement = statement.where(ExecutionRecord.broker == broker)
            if mode is not None:
                statement = statement.where(ExecutionRecord.mode == mode)
            records = session.execute(
                statement.order_by(ExecutionRecord.updated_at.desc()).limit(
                    max(1, limit)
                )
            ).scalars()
            return [_to_entry(record) for record in records]
        finally:
            session.close()
