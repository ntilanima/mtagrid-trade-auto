"""Spawning and stopping one engine child process.

The supervisor owns the *decision* to run an engine; this module owns the operating
system part of it.  It is deliberately tiny and injectable so process mode can be
tested without launching real children, while the real implementation is a plain
``subprocess.Popen`` of ``python -m app.engines.runner``.

The child inherits the environment (database URL, credentials key, broker settings)
because it must reach the same database and the same broker as the API process.  It
receives **no** engine state through arguments other than its id: the record is the
contract.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = ["ProcessEngineRunner", "ProcessHandle"]


@dataclass
class ProcessHandle:
    engine_id: str
    process: Any

    @property
    def pid(self) -> int | None:
        return getattr(self.process, "pid", None)

    def poll(self) -> int | None:
        return self.process.poll()

    def wait(self, timeout: float | None = None) -> int | None:
        return self.process.wait(timeout=timeout)


class ProcessEngineRunner:
    """Start and stop engine children with ``subprocess``."""

    def __init__(
        self,
        *,
        python: str | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        popen: Callable[..., Any] | None = None,
        command: Callable[[str], list[str]] | None = None,
        log_path: str | None = None,
    ) -> None:
        self.python = python or sys.executable
        self.cwd = cwd or os.getcwd()
        self.env = env
        self._popen = popen or subprocess.Popen
        self._command = command or self._default_command
        self.log_path = log_path

    def _default_command(self, engine_id: str) -> list[str]:
        return [self.python, "-m", "app.engines.runner", "--engine", engine_id]

    def start(self, engine_id: str) -> ProcessHandle:
        env = dict(self.env or os.environ)
        # One process per engine: a stray import in a child must not fork again.
        env.setdefault("ENGINE_RUNNER", "process")
        kwargs: dict[str, Any] = {
            "cwd": self.cwd,
            "env": env,
            "stdin": subprocess.DEVNULL,
            # Its own session, so stopping the API service does not orphan it and
            # a Ctrl-C in a terminal does not hit every child twice.
            "start_new_session": True,
        }
        if self.log_path:
            handle = open(self.log_path, "ab", buffering=0)
            kwargs["stdout"] = handle
            kwargs["stderr"] = handle
        else:
            kwargs["stdout"] = subprocess.DEVNULL
            kwargs["stderr"] = subprocess.DEVNULL
        process = self._popen(self._command(engine_id), **kwargs)
        return ProcessHandle(engine_id=engine_id, process=process)

    def stop(self, handle: ProcessHandle, *, timeout: float = 10.0) -> int | None:
        """Ask the child to stop, then insist.  Returns its exit code if known."""

        process = handle.process
        if process.poll() is not None:
            return process.poll()
        try:
            process.terminate()
        except Exception:  # noqa: BLE001 - already gone
            return process.poll()
        try:
            return process.wait(timeout=timeout)
        except Exception:  # noqa: BLE001 - timeout or platform quirk
            try:
                process.kill()
                return process.wait(timeout=5)
            except Exception:  # noqa: BLE001
                return process.poll()

    def alive(self, handle: ProcessHandle) -> bool:
        return handle.process.poll() is None
