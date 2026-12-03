"""Safety guards shared by every layer of MtaaGrid Auto.

The platform is research and paper-trading only.  These helpers make that
constraint explicit and testable:

* :func:`validate_safety` refuses to boot an unsafe configuration.
* :func:`safety_status` exposes the mode to the dashboard and API.
* :data:`FORBIDDEN_REQUEST_PATTERN` blocks any request that tries to reach
  an order, execution or funding endpoint.
"""

from __future__ import annotations

import re

from app.broker.models import Environment, ExecutionMode
from app.config import ALLOWED_TRADING_MODES, Settings, settings

PAPER_LABEL = "PAPER"
RESEARCH_LABEL = "RESEARCH"

#: Requests matching this pattern are refused by the API middleware.  It is
#: intentionally broad: no such route exists, and none may be added silently.
FORBIDDEN_REQUEST_PATTERN = re.compile(
    r"(^|/)(orders?|execute|execution|live|withdraw|withdrawal|deposit|funding|transfer)(/|$)",
    re.IGNORECASE,
)


class SafetyViolation(RuntimeError):
    """Raised when a configuration or action would break the safety contract."""


def validate_safety(config: Settings | None = None) -> dict:
    """Validate the safety contract and return a status payload.

    Raises :class:`SafetyViolation` when the configuration is unsafe.  The
    application calls this during startup so it can never serve requests in
    an unsafe state.
    """

    cfg = config or settings
    problems: list[str] = []

    if cfg.live_trading_enabled:
        problems.append("live_trading_enabled must be false")
    if cfg.execution_enabled:
        problems.append("execution_enabled must be false (no execution code exists)")
    if cfg.trading_mode not in ALLOWED_TRADING_MODES:
        problems.append(f"trading_mode must be one of {ALLOWED_TRADING_MODES}")
    if cfg.account_currency not in ("USD", "KES"):
        problems.append("account_currency must be USD or KES")
    if cfg.ctrader_api_approved and not cfg.ctrader_is_demo:
        # A live cTrader account is never authorized by configuration alone.
        problems.append("ctrader_is_demo must be true; live accounts are not supported")

    if problems:
        raise SafetyViolation("Unsafe configuration: " + "; ".join(problems))

    return safety_status(cfg)


def safety_status(config: Settings | None = None) -> dict:
    cfg = config or settings
    # Imported here to avoid a circular import at module load time.
    from app.execution.authorisation import ExecutionAuthorisation

    authorisation = ExecutionAuthorisation.from_settings(cfg)
    mode = (
        ExecutionMode.LIVE
        if authorisation.environment is Environment.LIVE
        else ExecutionMode.DEMO
    )
    return {
        "mode": cfg.trading_mode,
        "live_trading_enabled": False,
        "execution_enabled": False,
        # This reports the live capability of the opt-in execution layer.  It
        # is False unless EXECUTION_LAYER_ENABLED is set, so the research API
        # cannot place an order and neither can the layer by accident.
        "order_placement_available": authorisation.permits(mode),
        "simulated_only": not authorisation.broker_order_capable,
        "all_adapters_simulated": authorisation.simulated_only,
        #: True only when the live phrase and a live environment are both set.
        #: It is reported, never assumed: the adapters still refuse a live
        #: account and this build supports demo execution only.
        "real_money_authorised": authorisation.live_allowed,
        "broker_permissions": {
            name: {
                "permitted": authorisation.permits_broker(name),
                "reason": authorisation.deny_reason(name),
            }
            for name in ("mt5", "ctrader")
        },
        "execution_layer": authorisation.describe(),
        "paper_label": PAPER_LABEL,
        "research_label": RESEARCH_LABEL,
        "notice": (
            "The opt-in execution layer is enabled: it can submit demo broker "
            "orders. Live orders stay locked."
            if authorisation.broker_order_capable
            else (
                "MtaaGrid Auto is research and paper-trading software. "
                "No order can be routed to a broker and no live account is used."
            )
        ),
    }
