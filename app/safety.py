"""Safety guards shared by every layer of MtaaGrid Auto.

The platform runs research and paper trading by default, and can place a broker
order only through the opt-in execution layer. These helpers make that contract
explicit and testable:

* :func:`validate_safety` refuses to boot an unsafe configuration (an incomplete
  live conjunction, the retired research flag, a live cTrader declaration that
  the deployment does not permit).
* :func:`safety_status` exposes the mode to the dashboard and API, including
  *which* live condition is missing rather than an opaque "no".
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
        gaps = cfg.live_blocking_reasons
        if gaps:
            problems.append("live trading is incomplete: " + "; ".join(gaps))
    if cfg.execution_enabled:
        problems.append(
            "execution_enabled must be false (it is the retired research switch; "
            "the execution layer's permission is EXECUTION_LAYER_ENABLED)"
        )
    #: M0: the label may no longer understate the fact. A paper deployment that
    #: carries a live execution environment is refused at boot, because nothing in
    #: the execution path reads ``trading_mode`` and the label would otherwise
    #: decide nothing while the environment decided everything.
    problems.extend(cfg.paper_live_conflict_reasons)
    if cfg.trading_mode not in ALLOWED_TRADING_MODES:
        problems.append(f"trading_mode must be one of {ALLOWED_TRADING_MODES}")

    if cfg.account_currency not in ("USD", "KES"):
        problems.append("account_currency must be USD or KES")
    if (
        cfg.ctrader_api_approved
        and not cfg.ctrader_is_demo
        and not cfg.live_trading_permitted
    ):
        # A live cTrader account is never authorised by one flag.
        problems.append(
            "ctrader_is_demo=false requires the full live conjunction "
            "(Settings.live_trading_permitted)"
        )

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
        "live_trading_enabled": cfg.live_trading_enabled,
        "execution_enabled": cfg.execution_enabled,
        #: AM-1 the conjunction; M0 adds the label/environment contradiction, which
        #: is refused at boot and reported here so a console can show *why*.
        "live_trading_permitted": cfg.live_trading_permitted,
        "live_blocking_reasons": cfg.live_blocking_reasons,
        "paper_live_conflict_reasons": cfg.paper_live_conflict_reasons,

        # This reports the live capability of the opt-in execution layer.  It
        # is False unless EXECUTION_LAYER_ENABLED is set, so the research API
        # cannot place an order and neither can the layer by accident.
        "order_placement_available": authorisation.permits(mode),
        "simulated_only": not authorisation.broker_order_capable,
        "all_adapters_simulated": authorisation.simulated_only,
        #: True only when the conjunction holds at both the deployment and the
        #: execution layer. It is reported, never assumed.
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
            "LIVE trading is permitted by this deployment: every AM-1 condition "
            "holds and an individual account must still be authorised, with a "
            "released kill switch, before an order is submitted."
            if authorisation.live_allowed
            else (
                "Demo execution only. Live orders need the full AM-1 conjunction; "
                "the missing conditions are listed in live_blocking_reasons."
                if authorisation.broker_order_capable
                else (
                    "MtaaGrid Auto is research and paper-trading software. "
                    "No order can be routed to a broker and no live account is used."
                )
            )
        ),
    }
