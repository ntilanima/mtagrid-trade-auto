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
    """The resolved authorisation state of the execution layer.

    Seven controls are resolved independently so that no single flag can
    authorize a real order:

    1. ``trading_mode`` — research/paper/live, and ``live`` only while the
       conjunction holds (enforced by ``Settings``);
    2. ``global_execution_enabled`` — the legacy research switch, pinned false;
    3. ``layer_enabled`` — ``EXECUTION_LAYER_ENABLED``;
    4. ``environment`` — demo or live broker environment;
    5. ``acknowledgement_ok`` — the exact live-trading phrase;
    6. ``ctrader_execution_enabled`` — the broker-specific orders approval;
    7. ``mt5_simulated`` / ``ctrader_simulated`` — whether the adapter can reach
       a real order book at all.
    """

    layer_enabled: bool
    environment: Environment
    acknowledgement_ok: bool
    routing: RoutingMode = RoutingMode.MT5_ONLY
    dual_execution: bool = False
    ctrader_execution_enabled: bool = False
    ctrader_api_approved: bool = False
    ctrader_is_demo: bool = True
    ctrader_credentials_present: bool = False
    global_execution_enabled: bool = False
    mt5_simulated: bool = True
    ctrader_simulated: bool = True
    #: The deployment's AM-1 conjunction (`Settings.live_trading_permitted`).
    #: Consumed here rather than re-derived: one implementation, one truth.
    live_permitted: bool = False
    #: The deployment's own label (`TRADING_MODE`). M0 makes it a *control*: a
    #: paper or research deployment may not send a live order even when every
    #: layer gate and every AM-1 condition holds. The default is the safe label so
    #: an object built without one cannot accidentally authorise real money.
    trading_mode: str = "paper"

    @property
    def demo_allowed(self) -> bool:
        """Demo orders need only the layer switch."""

        return self.layer_enabled and not self.global_execution_enabled

    @property
    def live_allowed(self) -> bool:
        """Live orders need the deployment conjunction *and* the layer gates.

        Both halves are checked: the deployment's ten conditions
        (`live_permitted`) and this layer's own environment/acknowledgement
        state. A caller cannot satisfy one and skip the other.
        """

        return (
            self.layer_enabled
            and not self.global_execution_enabled
            and self.live_permitted
            and self.environment is Environment.LIVE
            and self.acknowledgement_ok
        )

    @property
    def trading_mode_allows_live(self) -> bool:
        """Whether ``TRADING_MODE`` names live at all.

        ``paper`` and ``research`` are refusals here, not descriptions. Until M0
        this setting was read by no execution path, so a deployment could label
        itself paper and still route a live order; `app/safety.py` now refuses to
        boot that combination, and this property refuses it at submission time as
        the second, independent half.
        """

        return (self.trading_mode or "").strip().lower() == "live"

    @property
    def live_execution_allowed(self) -> bool:
        """Live orders need the layer gates *and* a live label.

        ``live_allowed`` answers "is this deployment authorised for real money?".
        This answers the narrower "may an order be sent right now?", which is what
        :meth:`permits` must use.
        """

        return self.live_allowed and self.trading_mode_allows_live


    @property
    def broker_order_capable(self) -> bool:
        """True when this deployment may reach a broker order book at all."""

        return bool(self.demo_allowed or self.live_allowed)

    @property
    def simulated_only(self) -> bool:
        """True when no permitted adapter can reach a real order book."""

        return bool(self.mt5_simulated and self.ctrader_simulated)

    def permits_broker(self, broker: str) -> bool:
        """Whether this broker's adapter may submit anything right now.

        cTrader has its own orders-scope approval, so it stays refused even when
        the layer is on and MT5 is permitted.  An unknown broker is refused.

        AM-2: a **live** cTrader account is permitted once the live half of the
        conjunction is satisfied (``live_allowed``); it is no longer excluded by
        ``ctrader_is_demo`` alone.  A demo account still needs the demo half.
        """

        name = (broker or "").strip().lower()
        if not self.demo_allowed and not self.live_allowed:
            return False
        if name == "mt5":
            return True
        if name == "ctrader":
            # An orders-scope approval alone is not enough: market-data or
            # account-monitoring configuration must never imply execution.
            environment_ok = self.ctrader_is_demo or self.live_allowed
            return bool(
                self.ctrader_execution_enabled
                and self.ctrader_api_approved
                and environment_ok
                and (self.ctrader_simulated or self.ctrader_credentials_present)
            )
        return False

    def deny_reason(self, broker: str) -> str:
        name = (broker or "").strip().lower()
        if not self.layer_enabled:
            return "EXECUTION_LAYER_DISABLED"
        if self.global_execution_enabled:
            return "GLOBAL_EXECUTION_FLAG_SET"
        if name == "ctrader":
            if not self.ctrader_execution_enabled:
                return "CTRADER_EXECUTION_DISABLED"
            if not self.ctrader_api_approved:
                return "CTRADER_API_NOT_APPROVED"
            if not self.ctrader_is_demo and not self.live_allowed:
                return "CTRADER_LIVE_NOT_PERMITTED"
            if not self.ctrader_simulated and not self.ctrader_credentials_present:
                return "CTRADER_CREDENTIALS_MISSING"
        if name not in ("mt5", "ctrader"):
            return "UNKNOWN_BROKER"
        return "PERMITTED"

    def permits(self, mode: ExecutionMode) -> bool:
        """Whether ``mode`` may send an order right now.

        Live is gated twice on purpose: the layer/conjunction state
        (:attr:`live_allowed`) *and* the deployment's own label
        (:attr:`trading_mode_allows_live`). A paper-labelled deployment must never
        reach a live order book, even if every other switch is on.
        """

        if mode is ExecutionMode.LIVE:
            return self.live_execution_allowed
        if mode is ExecutionMode.DEMO:
            return self.demo_allowed
        # BACKTEST and PAPER never reach a broker.
        return False

    def require(self, mode: ExecutionMode) -> None:
        """Raise :class:`BrokerError` unless ``mode`` is authorised."""

        if self.permits(mode):
            return
        if mode is ExecutionMode.LIVE:
            if self.live_allowed and not self.trading_mode_allows_live:
                # Every layer gate and every AM-1 condition holds, and the
                # deployment still says it is not trading live. That is a refusal,
                # not a configuration detail.
                raise LiveTradingRefused(
                    "Live trading is refused because TRADING_MODE is "
                    f"{self.trading_mode!r}: this deployment is not labelled live. "
                    "A paper or research deployment cannot route a real-money "
                    "order, whatever else is enabled.",
                    code="TRADING_MODE_LOCKED",
                )
            raise LiveTradingRefused(
                "Live trading is not permitted. It needs every AM-1 condition: "
                "APP_ENV in staging/production, LIVE_TRADING_ENABLED, "
                "EXECUTION_LAYER_ENABLED, EXECUTION_ENVIRONMENT=live and "
                "LIVE_TRADING_ACKNOWLEDGEMENT equal to the documented phrase, "
                "with an authenticated API — plus TRADING_MODE=live, a "
                "live-authorised account and a released kill switch.",
            )
        raise ExecutionDisabled(
            "The execution layer is disabled. Set EXECUTION_LAYER_ENABLED=true only "
            "for a demo account you are willing to trade.",
        )


    def routes_broker(self, broker: str) -> bool:
        """Whether the configured routing would ever send this broker an order.

        ``mt5_only`` excludes cTrader and ``ctrader_only`` excludes MT5, no
        matter how many approvals are on.  Routing is reported separately from
        permission so a panel can never show "permitted" for an adapter the
        engine would never target.
        """

        if self.routing is RoutingMode.MT5_ONLY:
            return (broker or "").strip().lower() == "mt5"
        if self.routing is RoutingMode.CTRADER_ONLY:
            return (broker or "").strip().lower() == "ctrader"
        return (broker or "").strip().lower() in ("mt5", "ctrader")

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
            #: M0: the label is a control now, so the payload says which side of it
            #: the deployment is on. ``live_allowed`` can be true while
            #: ``live_execution_allowed`` is false — that pair is the finding.
            "trading_mode": self.trading_mode,
            "trading_mode_allows_live": self.trading_mode_allows_live,
            "live_execution_allowed": self.live_execution_allowed,
            "live_permitted": self.live_permitted,

            "demo_allowed": self.demo_allowed,
            "permits_orders": self.permits(mode),
            "ctrader_execution_enabled": self.ctrader_execution_enabled,
            "ctrader_api_approved": self.ctrader_api_approved,
            "ctrader_is_demo": self.ctrader_is_demo,
            "ctrader_credentials_present": self.ctrader_credentials_present,
            "acknowledgement_ok": self.acknowledgement_ok,
            "global_execution_enabled": self.global_execution_enabled,
            "all_adapters_simulated": self.simulated_only,
            "brokers": {
                name: {
                    "permitted": self.permits_broker(name),
                    "reason": self.deny_reason(name),
                    # Routing can exclude an otherwise-permitted adapter.
                    "routed": self.routes_broker(name),
                    # Whether this adapter can reach a real order book.
                    "simulated": (
                        self.mt5_simulated
                        if name == "mt5"
                        else self.ctrader_simulated
                    ),
                    # What the engine would actually do right now.
                    "effective": self.permits_broker(name) and self.routes_broker(name),
                }
                for name in ("mt5", "ctrader")
            },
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
            ctrader_api_approved=bool(cfg.ctrader_api_approved),
            ctrader_is_demo=bool(cfg.ctrader_is_demo),
            ctrader_credentials_present=bool(cfg.ctrader_credentials_present),
            global_execution_enabled=bool(cfg.execution_enabled),
            mt5_simulated=bool(cfg.mt5_simulated),
            ctrader_simulated=bool(cfg.ctrader_execution_simulated),
            live_permitted=bool(cfg.live_trading_permitted),
            trading_mode=str(cfg.trading_mode or ""),
        )

