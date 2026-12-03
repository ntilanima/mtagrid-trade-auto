"""Process metrics for health and readiness endpoints.

A deliberately small registry: counters and gauges, no third-party exporter.
The figures are operational facts (how many orders were refused, how old the
newest candle is), never account data, and they are safe to serve without
authentication because they contain no identifiers or balances.

A Prometheus scrape endpoint is intentionally *not* provided yet: adding one
would add a dependency and an unauthenticated route for little benefit at this
stage.  ``docs/OPS`` records it as a future enhancement.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Any

__all__ = [
    "REGISTRY",
    "MetricsRegistry",
    "decrement",
    "gauge",
    "increment",
    "snapshot",
]


class MetricsRegistry:
    """Thread-safe counters, gauges and start time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Counter[str] = Counter()
        self._gauges: dict[str, float] = {}
        self._started_at = time.time()

    def incr(self, name: str, value: int = 1) -> None:
        with self._lock:
            self._counters[name] += int(value)

    def set(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = float(value)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "started_at": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._started_at)
                ),
                "uptime_seconds": round(time.time() - self._started_at, 1),
                "counters": dict(sorted(self._counters.items())),
                "gauges": dict(sorted(self._gauges.items())),
            }

    def reset(self) -> None:
        """Clear every figure.  Tests only: never call this in production."""

        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._started_at = time.time()


REGISTRY = MetricsRegistry()


def increment(name: str, value: int = 1) -> None:
    REGISTRY.incr(name, value)


def decrement(name: str, value: int = 1) -> None:
    REGISTRY.incr(name, -int(value))


def gauge(name: str, value: float) -> None:
    REGISTRY.set(name, value)


def snapshot() -> dict[str, Any]:
    return REGISTRY.snapshot()
