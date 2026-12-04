"""Whether automation could actually place an order right now.

The header chip used to be ``not kill_switch.halted``. That is true with no
broker connected and the autotrade opt-in off, so it claimed readiness the
system did not have.

Readiness is derived from the **account scopes** instead. There are five —
``paper``, and ``demo``/``live`` for each broker — and only a broker scope can
take an order, so:

* the paper ledger is *not* part of the decision. Paper availability says
  nothing about automation and is reported separately;
* a scope counts only when it is reachable in *its own* environment, permitted
  and routed. A demo session never makes a live scope ready, and a live scope
  never borrows a demo one.

Three states, so a missing prerequisite is visible rather than reported as
readiness:

===========  ==========================================================
``ready``    nothing halted, an engine session exists, the autotrade opt-in
             is on, and at least one broker scope is reachable+permitted+routed
``idle``     not halted, but a prerequisite is missing (reasons say which)
``halted``   the kill switch is engaged
===========  ==========================================================
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.execution.authorisation import ExecutionAuthorisation

__all__ = ["ACCOUNT_SCOPE_IDS", "automation_readiness"]

#: The same order the console shows. Paper is first for display, and excluded
#: from the readiness decision below.
ACCOUNT_SCOPE_IDS = (
    "paper",
    "ctrader_demo",
    "ctrader_live",
    "mt5_demo",
    "mt5_live",
)

_LABELS = {
    "ready": "AUTOMATION READY",
    "idle": "AUTOMATION IDLE",
    "halted": "TRADING HALTED",
}


def automation_readiness(
    *,
    authorisation: ExecutionAuthorisation,
    halted: bool,
    engine_connected: bool,
    cycle_enabled: bool,
    session_environments: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve the automation state from broker scopes, never from paper.

    ``session_environments`` maps a broker to the environment its session is
    actually in (``{"ctrader": "demo"}``), which is what makes a scope
    *reachable*. An absent broker has no session.
    """

    sessions = {
        str(name): str(environment)
        for name, environment in (session_environments or {}).items()
    }

    ready: list[str] = []
    blocked: dict[str, str] = {}
    for scope_id in ACCOUNT_SCOPE_IDS:
        if scope_id == "paper":
            continue
        broker, environment = scope_id.rsplit("_", 1)
        reachable = sessions.get(broker) == environment
        routed = authorisation.routes_broker(broker)

        #: Order matters: the first true reason is the one an operator can act
        #: on. "PERMITTED" must never appear as a *blocked* reason, which is what
        #: happens if a live scope is judged by the demo permission alone.
        if not routed:
            blocked[scope_id] = "NOT_ROUTED"
        elif environment == "live" and not authorisation.live_allowed:
            blocked[scope_id] = "LIVE_TRADING_LOCKED"
        elif not authorisation.permits_broker(broker):
            blocked[scope_id] = authorisation.deny_reason(broker) or "NOT_PERMITTED"
        elif not reachable:
            blocked[scope_id] = "NO_SESSION"
        else:
            ready.append(scope_id)

    reasons: list[str] = []
    if not engine_connected:
        reasons.append("NO_BROKER_SESSION")
    if not cycle_enabled:
        reasons.append("AUTOTRADE_DISABLED")
    if not ready:
        reasons.append("NO_ROUTED_ACCOUNT")

    if halted:
        state = "halted"
        detail = "The kill switch is engaged: new orders and paper entries are refused."
    elif reasons:
        state = "idle"
        detail = "Not halted, but automation cannot place an order yet: " + ", ".join(reasons) + "."
    else:
        state = "ready"
        detail = (
            "Ready on "
            + ", ".join(ready)
            + "; the kill switch is released and the autotrade opt-in is on."
        )

    return {
        "state": state,
        "label": _LABELS[state],
        "detail": detail,
        "reasons": reasons,
        "halted": bool(halted),
        "engine_connected": bool(engine_connected),
        "cycle_enabled": bool(cycle_enabled),
        #: Stated explicitly so nobody has to guess whether paper is in this.
        "paper_included": False,
        "accounts": {"ready": ready, "blocked": blocked},
    }
