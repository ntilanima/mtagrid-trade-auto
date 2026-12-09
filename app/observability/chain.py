"""Tamper-evident audit trail (M2).

Why this module exists
----------------------
The execution lifecycle log (`app/execution/events.py`) and the notification store
(`app/observability/store.py`) are durable, but nothing makes them *verifiable*: a row
can be edited, reordered or deleted and no reader would notice. The audit called the
trail "append-only by discipline" (P1-2), which is the right description.

This module adds the missing property without replacing either store. It hash-links
records, so every record carries the hash of its predecessor, and therefore:

* **altering** a record breaks its own digest;
* **reordering** two records breaks the link between them;
* **deleting** a record leaves a gap in ``seq`` *and* a broken link;
* **rewriting history** requires forging every subsequent link — which the published
  ``head()`` makes detectable.

Design decisions worth stating
-----------------------------
* **Hash-linked, not a blockchain.** One writer, one stream, a monotonic sequence:
  SHA-256 links plus a sequence number detect all three tampering modes, for the cost
  of one column and one pass to verify.
* **One chain per stream** (``execution``, ``settings``), so a busy execution stream
  cannot starve a settings change of its position.
* **The head is published.** ``head()`` gives the current ``seq`` and digest, so an
  external copy of the head detects a wholesale rewrite of history.
* **Nothing here blocks trading.** The *policy* belongs to the executor: it refuses new
  entries when the trail is unavailable while protective closes continue. This module
  only stores and verifies.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Mapping, Protocol, Sequence

__all__ = [
    "AuditIntegrityError",
    "AuditRecord",
    "ChainVerification",
    "DurableAuditChain",
    "ExecutionAuditChain",
    "GENESIS_DIGEST",
    "InMemoryAuditChain",
    "audit_chain",
    "verify_chain",
]

logger = logging.getLogger(__name__)

#: ``prev_sha256`` of the first record in every stream.
GENESIS_DIGEST = "0" * 64


class AuditIntegrityError(RuntimeError):
    """A record could not be appended or the chain could not be read."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime:
    """SQLite returns naive timestamps; the chain is UTC by construction."""

    if value is None:
        return _utcnow()
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _digest(seq: int, stream: str, prev_sha256: str, payload: Mapping[str, Any]) -> str:
    """The record's own digest: sequence, stream, predecessor and payload together.

    Including ``seq`` and ``stream`` means a record cannot be moved to another position
    or another chain without breaking its digest.
    """

    canonical = json.dumps(
        {
            "seq": int(seq),
            "stream": str(stream),
            "prev_sha256": str(prev_sha256),
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    stream: str
    payload: dict
    prev_sha256: str
    record_sha256: str
    recorded_at: datetime = field(default_factory=_utcnow)

    def to_dict(self) -> dict:
        return {
            "seq": self.seq,
            "stream": self.stream,
            "payload": dict(self.payload),
            "prev_sha256": self.prev_sha256,
            "record_sha256": self.record_sha256,
            "recorded_at": self.recorded_at.astimezone(timezone.utc).isoformat(),
        }


@dataclass(frozen=True)
class ChainVerification:
    ok: bool
    stream: str = ""
    length: int = 0
    broken_seq: int | None = None
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "stream": self.stream,
            "length": self.length,
            "broken_seq": self.broken_seq,
            "reason": self.reason,
        }


class AuditChain(Protocol):
    def append(self, stream: str, payload: Mapping[str, Any]) -> AuditRecord: ...

    def records(self, stream: str, *, since: int = 0) -> list[AuditRecord]: ...

    def head(self, stream: str) -> AuditRecord | None: ...


class InMemoryAuditChain:
    """A chain in process memory, for tests and reproducible fixtures.

    It has the same guarantees as a durable chain *within one process*, which is enough
    to prove the linking logic and to exercise the executor's failure path. A restart
    forgets it, and this docstring says so rather than implying durability.
    """

    def __init__(self) -> None:
        self._streams: dict[str, list[AuditRecord]] = {}
        self._lock = threading.Lock()

    def append(self, stream: str, payload: Mapping[str, Any]) -> AuditRecord:
        name = (stream or "default").strip().lower()
        with self._lock:
            rows = self._streams.setdefault(name, [])
            seq = len(rows) + 1
            prev = rows[-1].record_sha256 if rows else GENESIS_DIGEST
            body = json.loads(json.dumps(dict(payload or {}), default=str))
            record = AuditRecord(
                seq=seq,
                stream=name,
                payload=body,
                prev_sha256=prev,
                record_sha256=_digest(seq, name, prev, body),
            )
            rows.append(record)
            return record

    def records(self, stream: str, *, since: int = 0) -> list[AuditRecord]:
        name = (stream or "default").strip().lower()
        return [row for row in self._streams.get(name, []) if row.seq > int(since)]

    def head(self, stream: str) -> AuditRecord | None:
        rows = self._streams.get((stream or "default").strip().lower(), [])
        return rows[-1] if rows else None


class DurableAuditChain:
    """A hash-linked chain stored in ``audit_chain``, one sequence per stream.

    A process lock protects this worker; the ``(stream, seq)`` unique constraint is the
    authority across workers. A lost insert race is retried against the new head rather
    than reusing the stale sequence. A missing or unreadable table raises, and the
    caller's policy decides what an unavailable trail means — this class never silently
    falls back to memory.
    """

    def __init__(self) -> None:
        self._lock = Lock()

    def append(self, stream: str, payload: Mapping[str, Any]) -> AuditRecord:
        from sqlalchemy import select
        from sqlalchemy.exc import IntegrityError

        from app.db.database import SessionLocal
        from app.db.models import AuditChainRecord

        name = (stream or "default").strip().lower()
        body = json.loads(json.dumps(dict(payload or {}), default=str))
        with self._lock:
            for _attempt in range(5):
                with SessionLocal() as db:
                    head = db.execute(
                        select(AuditChainRecord)
                        .where(AuditChainRecord.stream == name)
                        .order_by(AuditChainRecord.seq.desc())
                        .limit(1)
                    ).scalar_one_or_none()
                    seq = (head.seq + 1) if head is not None else 1
                    prev = head.record_sha256 if head is not None else GENESIS_DIGEST
                    record = AuditRecord(
                        seq=seq,
                        stream=name,
                        payload=body,
                        prev_sha256=prev,
                        record_sha256=_digest(seq, name, prev, body),
                    )
                    db.add(
                        AuditChainRecord(
                            stream=name,
                            seq=seq,
                            payload=body,
                            prev_sha256=record.prev_sha256,
                            record_sha256=record.record_sha256,
                            recorded_at=record.recorded_at,
                        )
                    )
                    try:
                        db.commit()
                    except IntegrityError:
                        #: Another worker took this sequence; read the new head and retry.
                        continue
                    return record
        raise AuditIntegrityError(
            "audit chain append lost the sequence race repeatedly for stream "
            f"{name!r}"
        )

    def records(self, stream: str, *, since: int = 0) -> list[AuditRecord]:
        from sqlalchemy import select

        from app.db.database import SessionLocal
        from app.db.models import AuditChainRecord

        name = (stream or "default").strip().lower()
        with SessionLocal() as db:
            rows = (
                db.execute(
                    select(AuditChainRecord)
                    .where(
                        AuditChainRecord.stream == name,
                        AuditChainRecord.seq > int(since),
                    )
                    .order_by(AuditChainRecord.seq)
                )
                .scalars()
                .all()
            )
        return [
            AuditRecord(
                seq=row.seq,
                stream=row.stream,
                payload=dict(row.payload or {}),
                prev_sha256=row.prev_sha256,
                record_sha256=row.record_sha256,
                recorded_at=_aware(row.recorded_at),
            )
            for row in rows
        ]

    def head(self, stream: str) -> AuditRecord | None:
        rows = self.records(stream)
        return rows[-1] if rows else None


class ExecutionAuditChain:
    """The process-wide chain the execution path reports into.

    One object, so a verification endpoint and the executor read the same chain. A
    failed append is logged and reported as ``None``; the *policy* (refuse new entries,
    allow protective closes) lives in the executor, not here.
    """

    def __init__(self, chain: AuditChain | None = None) -> None:
        self._chain: AuditChain = chain or DurableAuditChain()

    def record(self, stage: str, outcome: str, **fields: Any) -> AuditRecord | None:
        """Append one lifecycle fact. Never raises: the caller decides the policy."""

        try:
            return self._chain.append(
                "execution", {"stage": str(stage), "outcome": str(outcome), **fields}
            )
        except Exception as exc:  # noqa: BLE001 - the policy lives in the executor
            logger.error(
                "Audit chain append failed",
                extra={"event": "audit_chain_failed", "reason": type(exc).__name__},
            )
            return None

    def records(self, *, since: int = 0) -> list[AuditRecord]:
        return self._chain.records("execution", since=since)

    def head(self) -> AuditRecord | None:
        return self._chain.head("execution")

    def verify(self) -> ChainVerification:
        return verify_chain(self._chain.records("execution"), "execution")


#: Process-wide instance. Imported, not constructed, by the execution path.
audit_chain = ExecutionAuditChain()


def verify_chain(records: Sequence[AuditRecord], stream: str = "") -> ChainVerification:
    """Recompute the chain and report the first record that disagrees.

    Three failures are distinguished because they mean different things: a **gap** (a
    record is missing), a **broken link** (records reordered, or one replaced) and a
    **bad digest** (a record's content was edited after it was written).
    """

    expected_prev = GENESIS_DIGEST
    expected_seq = 1
    for record in records:
        if record.seq != expected_seq:
            return ChainVerification(
                ok=False,
                stream=stream or record.stream,
                length=len(records),
                broken_seq=record.seq,
                reason=(
                    f"sequence gap: expected {expected_seq}, found {record.seq} "
                    "(a record is missing or was inserted)"
                ),
            )
        if record.prev_sha256 != expected_prev:
            return ChainVerification(
                ok=False,
                stream=stream or record.stream,
                length=len(records),
                broken_seq=record.seq,
                reason="broken link: this record does not follow its predecessor",
            )
        recomputed = _digest(record.seq, record.stream, record.prev_sha256, record.payload)
        if recomputed != record.record_sha256:
            return ChainVerification(
                ok=False,
                stream=stream or record.stream,
                length=len(records),
                broken_seq=record.seq,
                reason="bad digest: this record's content was altered after it was written",
            )
        expected_prev = record.record_sha256
        expected_seq += 1

    return ChainVerification(ok=True, stream=stream, length=len(records), broken_seq=None)

