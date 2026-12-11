"""Re-open the broker session after a restart.

The runtime engine is process-local and only the console's Connect button used
to create it, so a restart left the autotrade scheduler ticking
``NOT_READY:IDLE`` indefinitely. When the scheduler itself is enabled, "keep
automation running" necessarily includes reconnecting the registered account;
this module performs that one best-effort attempt at startup.

It reuses the console's own connect path, so every gate (authorisation,
registry, routing, account selection) applies exactly as it does for a click.
A failure is logged and reported, never raised: an unreachable broker must not
stop the API from starting.
"""

from __future__ import annotations

import logging
from typing import Any

from app.config import Settings, settings

__all__ = ["connect_registered_accounts"]

logger = logging.getLogger(__name__)


def connect_registered_accounts(config: Settings | None = None) -> dict[str, Any]:
    """Connect the registered accounts once, or explain why it was skipped."""

    cfg = config or settings
    if not cfg.autotrade_scheduler_enabled or not cfg.autotrade_auto_connect:
        return {"attempted": False, "connected": [], "problems": []}

    #: Imported here: the router imports the runtime this module reads, and the
    #: application imports the router at module load.
    from app.api import routes_autotrader

    try:
        result = routes_autotrader.connect_autotrader(None)
    except Exception as exc:  # noqa: BLE001 - startup must survive any refusal
        detail = getattr(exc, "detail", None) or str(exc)
        logger.error(
            "Autotrade auto-connect failed at startup",
            extra={
                "event": "autotrade_autoconnect_failed",
                "reason": type(exc).__name__,
            },
        )
        return {"attempted": True, "connected": [], "problems": [detail]}

    connected = sorted(result.get("connected") or [])
    problems = result.get("problems") or []
    if connected:
        logger.info(
            "Autotrade auto-connected at startup",
            extra={
                "event": "autotrade_autoconnect",
                "brokers": connected,
                "problems": len(problems),
            },
        )
    else:
        logger.warning(
            "Autotrade auto-connect found no broker to open",
            extra={"event": "autotrade_autoconnect_empty", "problems": len(problems)},
        )
    return {"attempted": True, "connected": connected, "problems": problems}
