"""Engine states and the transitions that are allowed between them.

The state machine is deliberately small and enforced in one place.  A worker
that reports ``RUNNING`` without the service accepting the transition is a bug,
not a variant.
"""

from __future__ import annotations

__all__ = [
    "ACTIVE_STATES",
    "ALLOWED_TRANSITIONS",
    "EngineTransitionError",
    "EngineState",
    "is_active",
]


class EngineState:
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    ERROR = "ERROR"
    RECOVERING = "RECOVERING"

    ALL = (STOPPED, STARTING, RUNNING, PAUSED, STOPPING, ERROR, RECOVERING)


#: States in which a worker exists or is being created for the account.
ACTIVE_STATES = (
    EngineState.STARTING,
    EngineState.RUNNING,
    EngineState.PAUSED,
    EngineState.STOPPING,
    EngineState.RECOVERING,
)

ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    EngineState.STOPPED: (EngineState.STARTING, EngineState.STOPPED),
    EngineState.STARTING: (
        EngineState.RUNNING,
        EngineState.ERROR,
        EngineState.STOPPED,
    ),
    EngineState.RUNNING: (
        EngineState.PAUSED,
        EngineState.STOPPING,
        EngineState.ERROR,
        EngineState.RECOVERING,
    ),
    EngineState.PAUSED: (
        EngineState.RUNNING,
        # Resuming after the worker was dropped (a restart, or a pause in
        # another process) reconnects the session before it runs again.
        EngineState.STARTING,
        EngineState.STOPPING,
        EngineState.ERROR,
    ),
    EngineState.STOPPING: (EngineState.STOPPED, EngineState.ERROR),
    EngineState.ERROR: (EngineState.STARTING, EngineState.STOPPED),
    EngineState.RECOVERING: (
        EngineState.RUNNING,
        EngineState.ERROR,
        EngineState.STOPPED,
    ),
}


class EngineTransitionError(RuntimeError):
    """A transition was not allowed, or the record was not in that state."""

    code = "ENGINE_TRANSITION_REFUSED"

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class EngineStateError(RuntimeError):
    """The record does not exist or does not belong to this caller."""

    code = "ENGINE_NOT_FOUND"

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


def is_active(state: str) -> bool:
    return (state or "").upper() in ACTIVE_STATES
