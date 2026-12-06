"""Supervise one terminal worker per trading account.

Rules this manager enforces, in order:

1. **One live session per account id.** A second ``start`` for the same id and
   the same login returns the running session; a *different* login is refused
   with ``SESSION_CONFLICT``.  An account's identity never changes underneath
   its worker.
2. **One environment, proved twice.**  A live environment is refused here unless
   ``MT5_BRIDGE_ALLOW_LIVE`` is set on this host and the request claims an
   authorisation; the terminal then re-verifies that the account it is logged
   into really is the environment it was asked for, on every trade.
3. **A cap.** ``MT5_BRIDGE_MAX_SESSIONS`` bounds the number of processes.
4. **Containment.** A worker that dies or hangs is marked ``ERROR`` and stopped;
   it is never silently replaced by a session for another account.
5. **Idle reaping.** A session unused for ``MT5_BRIDGE_IDLE_TTL_SECONDS`` is
   stopped; the next request reconnects.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .accounts import AccountSessionRequest, InvalidAccountRequest, parse_request
from .settings import BridgeSettings
from .terminal import BridgeError
from .worker import TerminalWorker, WorkerError, WorkerTimeout

__all__ = [
    "SessionConflict",
    "SessionError",
    "SessionManager",
    "SessionNotFound",
    "TooManySessions",
]

logger = logging.getLogger("mt5_bridge.manager")


class SessionError(BridgeError):
    """A session could not be started, found or used."""

    code = "SESSION_ERROR"
    status = 409


class SessionNotFound(SessionError):
    code = "SESSION_NOT_FOUND"
    status = 404


class SessionConflict(SessionError):
    code = "SESSION_CONFLICT"
    status = 409


class TooManySessions(SessionError):
    code = "TOO_MANY_SESSIONS"
    status = 429


@dataclass
class _Session:
    request: AccountSessionRequest
    worker: Any
    state: str = "STARTING"
    error: str = ""
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    #: Set from the manager's clock, so an injected clock drives the reaper.
    last_used: float = 0.0
    calls: int = 0

    def touch(self, now: float) -> None:
        self.last_used = now
        self.calls += 1


class SessionManager:
    """Own the workers.  Thread safe, because FastAPI serves concurrently."""

    def __init__(
        self,
        settings: BridgeSettings,
        *,
        worker_factory: Callable[[AccountSessionRequest, BridgeSettings], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_sessions: int | None = None,
        idle_ttl_seconds: int | None = None,
    ) -> None:
        self.settings = settings
        self._factory = worker_factory or (
            lambda request, cfg: TerminalWorker(request, cfg)
        )
        self._clock = clock
        self._max = int(max_sessions or settings.mt5_bridge_max_sessions)
        self._idle_ttl = int(
            idle_ttl_seconds or settings.mt5_bridge_idle_ttl_seconds
        )
        self._sessions: dict[str, _Session] = {}
        self._lock = threading.RLock()

    # --- lifecycle ----------------------------------------------------
    def start(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Validate, spawn and connect one account's terminal."""

        request = parse_request(dict(payload), self.settings)
        with self._lock:
            existing = self._sessions.get(request.account_id)
            if existing is not None:
                if existing.request.login != request.login:
                    raise SessionConflict(
                        "this account id is already bound to a different login; stop "
                        "the session before pointing it at another account"
                    )
                if existing.worker.alive:
                    existing.touch(self._clock())
                    return self._public(existing)
                # The same identity may be recovered; never a different one.
                self._sessions.pop(request.account_id, None)

            self._reap_locked()
            if len(self._sessions) >= self._max:
                raise TooManySessions(
                    f"the gateway is at its limit of {self._max} terminal session(s)"
                )

            worker = self._factory(request, request.terminal_settings(self.settings))
            session = _Session(
                request=request,
                worker=worker,
                state="STARTING",
                last_used=self._clock(),
            )
            self._sessions[request.account_id] = session

        try:
            worker.start()
            worker.call("connect")
        except Exception as exc:
            with self._lock:
                self._sessions.pop(request.account_id, None)
            try:
                worker.stop(force=True)
            except Exception:  # pragma: no cover - teardown
                logger.debug(
                    "worker stop after failed start raised",
                    extra={"event": "mt5_worker_stop_failed"},
                )
            if isinstance(exc, BridgeError):
                raise
            raise SessionError(
                f"the terminal session could not be started ({type(exc).__name__})"
            ) from exc

        with self._lock:
            session.state = "RUNNING"
            session.touch(self._clock())
        logger.info(
            "MT5 gateway session started",
            extra={
                "event": "mt5_session_started",
                "account_id": request.account_id,
                "server": request.server,
            },
        )
        return self._public(session)

    def stop(self, account_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._sessions.pop(account_id, None)
        if session is None:
            raise SessionNotFound(f"no session exists for {account_id!r}")
        try:
            session.worker.stop()
        finally:
            logger.info(
                "MT5 gateway session stopped",
                extra={"event": "mt5_session_stopped", "account_id": account_id},
            )
        return {"account_id": account_id, "stopped": True}

    def call(
        self, account_id: str, command: str, args: Mapping[str, Any] | None = None
    ) -> Any:
        """Run one command on an account's worker."""

        with self._lock:
            session = self._sessions.get(account_id)
            if session is None:
                raise SessionNotFound(
                    f"no session exists for {account_id!r}; start one first"
                )
            if session.state == "ERROR":
                raise SessionError(
                    f"the session for {account_id!r} is in ERROR: {session.error}"
                )
            session.touch(self._clock())

        try:
            return session.worker.call(command, args or {})
        except (WorkerError, WorkerTimeout) as exc:
            with self._lock:
                session.state = "ERROR"
                session.error = str(exc)
            try:
                session.worker.stop(force=True)
            except Exception:  # pragma: no cover - teardown
                pass
            raise
        except BridgeError:
            raise

    # --- introspection ------------------------------------------------
    def sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public(session) for session in self._sessions.values()]

    def status(self) -> dict[str, Any]:
        with self._lock:
            sessions = list(self._sessions.values())
            return {
                "sessions": len(sessions),
                "max_sessions": self._max,
                "running": sum(1 for s in sessions if s.state == "RUNNING"),
                "errors": sum(1 for s in sessions if s.state == "ERROR"),
                "idle_ttl_seconds": self._idle_ttl,
                "accounts": [self._public(session) for session in sessions],
            }

    def reap(self) -> list[str]:
        with self._lock:
            return self._reap_locked()

    def shutdown(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            try:
                session.worker.stop(force=True)
            except Exception:  # pragma: no cover - teardown
                logger.debug(
                    "worker stop during shutdown raised",
                    extra={"event": "mt5_shutdown_stop_failed"},
                )

    # --- internals ----------------------------------------------------
    def _reap_locked(self) -> list[str]:
        stopped: list[str] = []
        now = self._clock()
        for account_id, session in list(self._sessions.items()):
            idle = now - session.last_used
            dead = not session.worker.alive
            if dead or idle > self._idle_ttl:
                self._sessions.pop(account_id, None)
                try:
                    session.worker.stop(force=dead)
                except Exception:  # pragma: no cover - teardown
                    pass
                stopped.append(account_id)
                logger.info(
                    "MT5 gateway session reaped",
                    extra={
                        "event": "mt5_session_reaped",
                        "account_id": account_id,
                        "reason": "dead" if dead else "idle",
                    },
                )
        return stopped

    def _public(self, session: _Session) -> dict[str, Any]:
        payload = session.request.public()
        payload.update(
            {
                "state": session.state,
                "error": session.error,
                "started_at": session.started_at.isoformat(),
                "calls": session.calls,
                "health": session.worker.health(),
            }
        )
        return payload
