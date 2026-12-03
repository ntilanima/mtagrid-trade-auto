"""Execution layer: the only code that can submit a real broker order.

Imports here are safe to read; nothing runs until
``EXECUTION_LAYER_ENABLED`` is set and an order is actually submitted.
"""

from app.execution.authorisation import (
    LIVE_ACKNOWLEDGEMENT_PHRASE,
    ExecutionAuthorisation,
)
from app.execution.engine import (
    BrokerRejection,
    ExecutionEngine,
    ExecutionReport,
    ManagementAction,
    ManagementRules,
    build_adapters,
)
from app.execution.state import (
    DatabaseExecutionStore,
    ExecutionStore,
    InMemoryExecutionStore,
    LedgerEntry,
    LedgerKey,
)
from app.execution.tracker import (
    ClosedPosition,
    PositionTracker,
    SyncResult,
)

__all__ = [
    "BrokerRejection",
    "ClosedPosition",
    "DatabaseExecutionStore",
    "ExecutionAuthorisation",
    "ExecutionEngine",
    "ExecutionReport",
    "ExecutionStore",
    "InMemoryExecutionStore",
    "LIVE_ACKNOWLEDGEMENT_PHRASE",
    "LedgerEntry",
    "LedgerKey",
    "ManagementAction",
    "ManagementRules",
    "PositionTracker",
    "SyncResult",
    "build_adapters",
]
