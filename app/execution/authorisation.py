"""Layered authorisation for broker execution.

The execution layer is the only part of MtaaGrid Auto that can move money, so
it is gated by independent switches that all have to be set deliberately:

===========  =============================================  ==================================
Gate         Setting                                        Default
===========  =============================================  ==================================
Layer        ``EXECUTION_LAYER_ENABLED=true``               ``false``
Environment  ``EXECUTION_ENVIRONMENT=demo``                    ``demo``
Live         ``EXECUTION_ENVIRONMENT=live`` *and*              impossible
             ``LIVE_TRADING_ACKNOWLEDGEMENT`` equal to
             :data:`LIVE_ACKNOWLEDGEMENT_PHRASE`
Dual         ``HYBRID_DUAL_EXECUTION=true`` with               both off
             ``BROKER_ROUTING=hybrid``
cTrader      ``CTRADER_EXECUTION_ENABLED=true`` and            off
             ``CTRADER_API_APPROVED=true``
===========  =============================================  ==================================

Nothing here can be flipped by a strategy, an indicator, an AI response or a
HTTP request body: the gates come from the process environment, and a refusal
raises rather than returning a falsy value a caller might ignore.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass

from app.broker.errors import ExecutionDisabled, LiveTradingRefused
from app.broker.models import Environment, ExecutionMode, RoutingMode
from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE, Settings, settings

__all__ = [
    "LIVE_ACKNOWLEDGEMENT_PHRASE",
    "ExecutionAuthorisation",
]


@dataclass(frozen=True)
class ExecutionAuthorisation:
    """The resolved authorisation state of the execution layer."""

    layer_enabled: bool
    environment: Environment
    acknowledgement_ok: bool
    routing: RoutingMode = RoutingMode.MT5_ONLY
    dual_execution: bool = False
    ctrader_execution_enabled: bool = False

    @property
    def demo_allowed(self) -> bool:
        """Demo orders need only the layer switch."""

        return self.layer_enabled

    @property
    def live_allowed(self) -> bool:
        """Live orders need the layer switch, live environment and the phrase."""

        return (
            self.layer_enabled
            and self.environment is Environment.LIVE
            and self.acknowledgement_ok
        )

    @property
    def broker_order_capable(self) -> bool:
        return self.demo_allowed

    def permits(self, mode: ExecutionMode) -> bool:
        """Whether ``mode`` may send an order right now."""

        if mode is ExecutionMode.LIVE:
            return self.live_allowed
        if mode is ExecutionMode.DEMO:
            return self.demo_allowed
        # BACKTEST and PAPER never reach a broker.
        return False

    def require(self, mode: ExecutionMode) -> None:
        """Raise :class:`BrokerError` unless ``mode`` is authorised."""

        if self.permits(mode):
            return
        if mode is ExecutionMode.LIVE:
            raise LiveTradingRefused(
                "Live trading is locked. It needs EXECUTION_LAYER_ENABLED=true, "
                "EXECUTION_ENVIRONMENT=live and LIVE_TRADING_ACKNOWLEDGEMENT to be "
                "exactly the documented phrase.",
            )
        raise ExecutionDisabled(
            "The execution layer is disabled. Set EXECUTION_LAYER_ENABLED=true only "
            "for a demo account you are willing to trade.",
        )

    def describe(self) -> dict:
        """Dashboard-safe payload: booleans only, never the phrase."""

        mode = (
            ExecutionMode.LIVE
            if self.environment is Environment.LIVE
            else ExecutionMode.DEMO
        )
        return {
            "layer_enabled": self.layer_enabled,
            "environment": self.environment.value,
            "routing": self.routing.value,
            "dual_execution": self.dual_execution,
            "live_allowed": self.live_allowed,
            "demo_allowed": self.demo_allowed,
            "permits_orders": self.permits(mode),
            "ctrader_execution_enabled": self.ctrader_execution_enabled,
            "acknowledgement_ok": self.acknowledgement_ok,
        }

    @classmethod
    def from_settings(cls, config: Settings | None = None) -> "ExecutionAuthorisation":
        cfg = config or settings
        environment = Environment(cfg.execution_environment)
        acknowledgement = cfg.live_trading_acknowledgement.get_secret_value()
        return cls(
            layer_enabled=bool(cfg.execution_layer_enabled),
            environment=environment,
            acknowledgement_ok=hmac.compare_digest(
                acknowledgement.strip(), LIVE_ACKNOWLEDGEMENT_PHRASE
            ),
            routing=RoutingMode(cfg.broker_routing),
            dual_execution=bool(cfg.hybrid_dual_execution),
            ctrader_execution_enabled=bool(cfg.ctrader_execution_enabled),
        )
