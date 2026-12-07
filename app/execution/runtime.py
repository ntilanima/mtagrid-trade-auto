"""The process-local broker session.

The engine and the execution ledger handle live in one place so that the API
router and the autotrade scheduler can both reach them without importing each
other. It is deliberately a thin holder: no policy, no decisions.
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

from app.execution.engine import ExecutionEngine
from app.execution.state import DatabaseExecutionStore

__all__ = ["RUNTIME", "EngineRuntime", "engine_state", "reset_runtime"]


class EngineRuntime:
    """The connected engine, its ledger handle and when it connected."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.engine: ExecutionEngine | None = None
        self.store = DatabaseExecutionStore()
        self.connected_at: datetime | None = None
        #: Which *registered* account each connected adapter belongs to
        #: (``app.execution.account_sessions.RegistrySession.describe``). A
        #: session is never anonymous: the console can point at the registry
        #: row whose money it is holding.
        self.account_sources: dict[str, dict] = {}


RUNTIME = EngineRuntime()


def reset_runtime() -> None:
    """Disconnect and drop the engine. Tests call this between cases."""

    with RUNTIME.lock:
        engine = RUNTIME.engine
        RUNTIME.engine = None
        RUNTIME.connected_at = None
        RUNTIME.account_sources = {}
    if engine is not None:
        engine.disconnect_all()



def engine_state() -> dict[str, Any]:
    """Session state, from memory only: no connection is opened.

    ``environments`` is what tells a caller whether the *demo* or the *live*
    scope of a broker is the reachable one. ``accounts`` are the snapshots the
    adapter already holds — cached, not refreshed, so polling stays cheap; the
    panel that needs current figures asks the adapter itself.
    """

    engine = RUNTIME.engine
    if engine is None:
        return {
            "connected": False,
            "environments": {},
            "accounts": {},
            "connected_at": None,
        }

    accounts: dict[str, dict[str, Any]] = {}
    for name, adapter in engine.adapters.items():
        if not adapter.is_connected:
            continue
        try:
            accounts[name] = adapter.account_info().to_public_dict()
        except Exception:  # pragma: no cover - a snapshot may be unavailable
            continue

    return {
        "connected": True,
        "environments": {
            name: adapter.environment.value
            for name, adapter in engine.adapters.items()
            if adapter.is_connected
        },
        "accounts": accounts,
        "connected_at": (
            None if RUNTIME.connected_at is None else RUNTIME.connected_at.isoformat()
        ),
    }
