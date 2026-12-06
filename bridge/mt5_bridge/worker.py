"""One operating-system process per MetaTrader 5 terminal session.

The official ``MetaTrader5`` package keeps a single global terminal connection
per process, so two accounts cannot share one.  Each account therefore gets its
own child process: a crash, a hang or a re-login can only affect that account.

The parent talks to the child over a local duplex pipe with a tiny JSON
protocol.  Credentials travel in the child's start message, are held only in
that child's memory and are never logged or returned.
"""

from __future__ import annotations

import logging
import multiprocessing
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from multiprocessing.connection import Connection, wait
from typing import Any, Mapping

from .accounts import AccountSessionRequest
from .settings import BridgeSettings
from .terminal import (
    BridgeError,
    InvalidArgument,
    MT5Terminal,
)

__all__ = ["TerminalWorker", "WorkerError", "worker_main"]

logger = logging.getLogger("mt5_bridge.worker")


class WorkerError(BridgeError):
    """The child process failed, timed out or answered with garbage."""

    code = "WORKER_FAILED"
    status = 502


class WorkerTimeout(WorkerError):
    code = "WORKER_TIMEOUT"
    status = 504


def _dispatch(terminal: MT5Terminal, command: str, args: Mapping[str, Any]) -> Any:
    if command == "connect":
        return terminal.connect()
    if command == "status":
        return terminal.status()
    if command == "account":
        return terminal.account()
    if command == "symbols":
        return terminal.symbols()
    if command == "quote":
        return terminal.quote(str(args.get("symbol") or ""))
    if command == "candles":
        return terminal.candles(
            str(args.get("symbol") or ""),
            str(args.get("timeframe") or "H1"),
            int(args.get("count") or 300),
        )
    if command == "positions":
        return terminal.positions()
    if command == "orders":
        return terminal.orders()
    if command == "history":
        return terminal.history(int(args.get("days") or 7))
    if command == "send":
        payload = args.get("payload")
        if not isinstance(payload, Mapping):
            raise InvalidArgument("send requires a payload object")
        return terminal.send(dict(payload))
    if command == "modify":
        return terminal.modify(
            args.get("ticket"), args.get("sl"), args.get("tp")
        )
    if command == "close":
        return terminal.close(args.get("ticket"), args.get("volume"))
    if command == "cancel":
        return terminal.cancel(args.get("ticket"))
    if command == "order_result":
        return terminal.order_result(str(args.get("client_order_id") or ""))
    raise InvalidArgument(
        f"unknown command {command!r}; the gateway serves a fixed vocabulary"
    )


def worker_main(connection: Connection, settings_payload: dict[str, Any]) -> None:
    """Child entry point: build one terminal and serve commands until stopped."""

    settings = BridgeSettings(_env_file=None, **settings_payload)
    terminal = MT5Terminal(settings)
    try:
        while True:
            try:
                message = connection.recv()
            except EOFError:
                break
            except (OSError, KeyboardInterrupt):  # pragma: no cover - teardown
                break
            if message.get("command") == "shutdown":
                break
            try:
                result = _dispatch(
                    terminal,
                    str(message.get("command") or ""),
                    message.get("args") or {},
                )
                connection.send({"ok": True, "result": result})
            except BridgeError as exc:
                connection.send(
                    {
                        "ok": False,
                        "code": exc.code,
                        "status": exc.status,
                        "message": str(exc),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - never kill the worker on one call
                logger.exception(
                    "MT5 worker command failed",
                    extra={"event": "mt5_worker_command_failed"},
                )
                connection.send(
                    {
                        "ok": False,
                        "code": "WORKER_ERROR",
                        "status": 500,
                        "message": type(exc).__name__,
                    }
                )
    finally:
        try:
            terminal.shutdown()
        finally:
            connection.close()


@dataclass
class TerminalWorker:
    """The parent's handle on one child process."""

    request: AccountSessionRequest
    settings: BridgeSettings
    call_timeout: float = 45.0

    def __post_init__(self) -> None:
        self._context = multiprocessing.get_context("spawn")
        self._process = None
        self._connection: Connection | None = None
        self._started_at: datetime | None = None
        self.requests = 0
        self.last_error: str | None = None

    # --- lifecycle ----------------------------------------------------
    def start(self) -> None:
        parent, child = self._context.Pipe(duplex=True)
        payload = {
            "mt5_login": self.settings.mt5_login,
            "mt5_password": self.settings.mt5_password.get_secret_value(),
            "mt5_server": self.settings.mt5_server,
            "mt5_terminal_path": self.settings.mt5_terminal_path,
            "mt5_symbol_suffix": self.settings.mt5_symbol_suffix,
            "mt5_magic": self.settings.mt5_magic,
            "mt5_deviation_points": self.settings.mt5_deviation_points,
            "mt5_bridge_symbols": self.settings.mt5_bridge_symbols,
            "mt5_bridge_token": self.settings.token(),
            "mt5_bridge_timeout_seconds": self.settings.mt5_bridge_timeout_seconds,
            "mt5_bridge_max_volume": self.settings.mt5_bridge_max_volume,
            # AM-2: the child verifies the environment this session declared, so
            # both the declaration and this host's live permission must reach it.
            "mt5_bridge_account_environment": (
                self.settings.mt5_bridge_account_environment
            ),
            "mt5_bridge_allow_live": self.settings.mt5_bridge_allow_live,
        }
        process = self._context.Process(
            target=worker_main,
            args=(child, payload),
            name=f"mt5-{self.request.account_id}",
            daemon=True,
        )
        process.start()
        child.close()
        self._process = process
        self._connection = parent
        self._started_at = datetime.now(timezone.utc)

    @property
    def alive(self) -> bool:
        return bool(self._process is not None and self._process.is_alive())

    def call(self, command: str, args: Mapping[str, Any] | None = None) -> Any:
        if not self.alive or self._connection is None:
            raise WorkerError("the terminal process is not running")
        try:
            self._connection.send({"command": command, "args": dict(args or {})})
        except (BrokenPipeError, OSError) as exc:
            self.last_error = type(exc).__name__
            raise WorkerError("the terminal process stopped accepting requests") from exc
        self.requests += 1
        if not wait([self._connection], timeout=self.call_timeout):
            self.last_error = f"{command} timed out"
            self.stop(force=True)
            raise WorkerTimeout(
                f"the terminal did not answer {command!r} within "
                f"{self.call_timeout:.0f}s; the process was stopped so it can be "
                "recovered"
            )
        try:
            reply = self._connection.recv()
        except EOFError as exc:
            self.last_error = "the terminal process exited"
            raise WorkerError("the terminal process exited during a request") from exc
        if not isinstance(reply, Mapping):
            raise WorkerError("the terminal process sent an unexpected reply")
        if reply.get("ok"):
            return reply.get("result")
        code = str(reply.get("code") or "WORKER_ERROR")
        message = str(reply.get("message") or "")
        status = int(reply.get("status") or 502)
        raise _refusal(code, message, status)

    def stop(self, *, force: bool = False) -> None:
        connection, self._connection = self._connection, None
        process, self._process = self._process, None
        if connection is not None:
            try:
                if not force:
                    connection.send({"command": "shutdown", "args": {}})
            except (BrokenPipeError, OSError):
                force = True
            finally:
                try:
                    connection.close()
                except OSError:  # pragma: no cover - teardown
                    pass
        if process is not None:
            process.join(timeout=5 if not force else 2)
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)

    def health(self) -> dict[str, Any]:
        return {
            "pid": None if self._process is None else self._process.pid,
            "alive": self.alive,
            "started_at": (
                None if self._started_at is None else self._started_at.isoformat()
            ),
            "requests": self.requests,
            "last_error": self.last_error,
        }


def _refusal(code: str, message: str, status: int) -> BridgeError:
    """Rebuild the child's refusal as the matching local error type."""

    from .terminal import (
        AccountMismatch,
        InvalidArgument,
        InvalidOrder,
        LiveAccountRefused,
        OrderOutcomeUnknown,
        SymbolNotAllowed,
        TerminalNotAuthenticated,
        TerminalUnavailable,
    )

    table: dict[str, type[BridgeError]] = {
        "ACCOUNT_MISMATCH": AccountMismatch,
        "LIVE_ACCOUNT_REFUSED": LiveAccountRefused,
        "SYMBOL_NOT_ALLOWED": SymbolNotAllowed,
        "INVALID_ORDER": InvalidOrder,
        "INVALID_ARGUMENT": InvalidArgument,
        "ORDER_OUTCOME_UNKNOWN": OrderOutcomeUnknown,
        "TERMINAL_NOT_AUTHENTICATED": TerminalNotAuthenticated,
        "TERMINAL_UNAVAILABLE": TerminalUnavailable,
    }
    error_type = table.get(code)
    if error_type is None:
        error = WorkerError(message or code)
        error.code = code
        error.status = status
        return error
    return error_type(message or code)
