"""Engine supervision: one durable, independently supervised worker per account.

Import the pieces you need rather than the package root: ``service`` and
``supervisor`` are safe to import without any broker library, while ``factory``
imports the broker stack lazily.

``app.engines.supervisor.supervisor`` is the process-wide instance that
``app.main`` recovers on boot and stops on shutdown.
"""

from __future__ import annotations

__all__ = ["EngineService", "EngineSupervisor", "EngineWorker"]


def __getattr__(name: str):
    """Lazy re-exports, so importing the package never pulls in a broker."""

    if name == "EngineService":
        from app.engines.service import EngineService as value

        return value
    if name == "EngineSupervisor":
        from app.engines.supervisor import EngineSupervisor as value

        return value
    if name == "EngineWorker":
        from app.engines.worker import EngineWorker as value

        return value
    raise AttributeError(name)
