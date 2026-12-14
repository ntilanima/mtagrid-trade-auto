"""Applying a protective policy, in one place.

A policy stop has to do three things whatever is running the engine (a thread in the
API process or a child process of its own): record the pause durably, halt the
account's own scope, and announce it.  Duplicating that in the supervisor and the
runner would be two chances to disagree, so it lives here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from app.engines.service import EngineService
from app.engines.state import EngineState, EngineTransitionError
from app.execution.control import DatabaseExecutionControl
from app.observability import notifications

__all__ = ["apply_policy_stop"]

logger = logging.getLogger(__name__)


def apply_policy_stop(
    service: EngineService, engine_id: str, stop: Mapping[str, Any]
) -> str:
    """Pause the engine, halt its account scope, announce it.  Returns the code."""

    code = str(stop.get("code") or "POLICY")
    message = str(stop.get("message") or "")
    detail = f"{code}: {message}"[:200]
    try:
        service.transition(
            engine_id,
            EngineState.PAUSED,
            desired=EngineState.PAUSED,
            pause_reason=detail,
        )
    except EngineTransitionError:
        logger.warning(
            "Policy fired but the engine could not be paused",
            extra={"event": "policy_pause_refused", "engine": engine_id, "code": code},
        )
    try:
        account_id = service.get(engine_id)["account_id"]
        DatabaseExecutionControl().halt(f"account:{account_id}", detail)
    except Exception:  # noqa: BLE001 - the pause already happened; report the halt
        logger.exception(
            "Policy could not persist the account halt",
            extra={"event": "policy_halt_failed", "engine": engine_id, "code": code},
        )
    notifications.notify_async(
        "engine_policy_pause",
        f"Protective policy {code} paused the engine: {message}",
        engine=engine_id[:8],
        code=code,
    )
    logger.warning(
        "Engine paused by a protective policy",
        extra={"event": "engine_policy_pause", "engine": engine_id, "code": code},
    )
    return code
