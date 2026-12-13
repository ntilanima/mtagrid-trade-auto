"""Per-account order submission, reusing the shared risk gate and ledger.

M2/M3 gave each account its own adapter.  This is the piece that turns a
strategy signal into an order *for that account* without inventing a second risk
engine:

1. :func:`app.risk.gate.evaluate_signal` is applied to a context built from the
   account's own broker data;
2. the request gets a deterministic ``client_order_id`` (account + symbol +
   timeframe + bar time + strategy), so re-evaluating the same bar cannot submit
   twice;
3. the ledger row is reserved **before** the broker is called, and carries the
   account id;
4. only then is the adapter asked to submit.

Nothing here can be switched on by a signal: the adapter was already built
inside the execution-layer gates, the durable kill switch is checked on every
call, and a paper-mode engine reaches this class through the *ledger* adapter —
it fills a simulated book with the same gate and the same exposure cap, and no
broker is contacted.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from app.broker.base import BrokerAdapter
from app.broker.errors import BrokerConnectionError, BrokerError
from app.observability import notifications
from app.broker.models import (
    OrderRequest,
    OrderResult,
    OrderSide,
    OrderStatus,
    OrderType,
)
from app.config import Settings, settings
from app.execution.control import GLOBAL_SCOPE, DatabaseExecutionControl
from app.execution.authorisation_token import (
    AuthorisationExpectation,
    InMemoryConsumptionRegistry,
    verify_authorisation,
)
from app.execution.state import DatabaseExecutionStore, LedgerEntry, entry_position_id

from app.risk.account_sizing import broker_pip_value, size_for_instrument
from app.risk.exposure import compute_exposure, project_order
from app.risk.gate import RiskContext, RiskDecision, evaluate_signal
from app.strategies.base import TradeSignal

__all__ = ["AccountExecutionEngine", "ExecutionOutcome"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExecutionOutcome:
    """One attempt to act on a signal, with the reason it ended that way."""

    status: str
    code: str = ""
    message: str = ""
    client_order_id: str = ""
    decision: RiskDecision | None = None
    order_result: OrderResult | None = None
    #: The account's exposure after (or instead of) this order, when it was
    #: measured. ``None`` means the check did not run.
    exposure: dict[str, Any] | None = None

    @property
    def order_submitted(self) -> bool:
        return self.status in ("submitted", "filled", "placed")

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "code": self.code,
            "message": self.message,
            "client_order_id": self.client_order_id,
            "decision": None if self.decision is None else self.decision.to_dict(),
            "order": None if self.order_result is None else self.order_result.to_dict(),
            "exposure": self.exposure,
        }


def status_label(result: OrderResult) -> str:
    """Human wording for an order result, used in notification text."""

    if result.status.value == "filled":
        return f"filled {result.filled_volume or 0:.2f} lots"
    if result.accepted:
        return "accepted"
    return f"not accepted ({result.code or 'no code'})"


def deterministic_client_order_id(
    *, account_id: str, signal: TradeSignal, timeframe: str, strategy: str
) -> str:
    """Stable id for one bar's signal on one account.

    ``TradeSignal`` carries the bar time, so a second tick on the same closed
    bar produces the same id and the ledger refuses the duplicate.
    """

    bar = getattr(signal, "bar_time", None) or getattr(signal, "timestamp", None)
    token = "|".join(
        [
            account_id[:8],
            strategy,
            signal.symbol,
            (timeframe or "").upper(),
            str(getattr(signal, "direction", "")),
            bar.isoformat() if isinstance(bar, datetime) else str(bar or ""),
        ]
    )
    return "eng-" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]


class AccountExecutionEngine:
    """Submit one account's orders through the shared gate and ledger."""

    def __init__(
        self,
        adapter: BrokerAdapter,
        account_id: str,
        *,
        store: DatabaseExecutionStore | None = None,
        control: DatabaseExecutionControl | None = None,
        config: Settings | None = None,
        strategy: str | None = None,
        mode: str = "demo",
        engine_id: str | None = None,
    ) -> None:
        self.adapter = adapter
        self.account_id = account_id
        self.engine_id = str(engine_id or "") or None
        self.store = store or DatabaseExecutionStore()
        self.control = control or DatabaseExecutionControl()
        self.config = config or settings
        #: The account's strategy, from its registry row. The default is the
        #: registry's own — a literal here would silently rename a strategy.
        if strategy is None:
            from app.strategies import DEFAULT_STRATEGY

            strategy = DEFAULT_STRATEGY
        self.strategy = strategy
        #: The account's execution mode, recorded on every ledger row. It used to
        #: be the literal ``"demo"`` for every account, which mislabelled both a
        #: live order and a paper fill.
        self.mode = str(mode or "").strip().lower() or "demo"
        self.submissions = 0
        #: M1: in-process replay protection. The *durable* half of single use is the
        #: ledger's unique ``(broker, client_order_id)`` reservation above, which the
        #: authorisation is bound to; this registry keeps a second, cheap guard so a
        #: replayed token is refused as a replay even if the ledger row was pruned.
        self._authorisations = InMemoryConsumptionRegistry()
        #: M3: the portfolio-wide guard, when the caller supplies one. ``None`` keeps
        #: the previous per-account-only behaviour, so this is additive rather than a
        #: silent change to every existing engine.
        self.portfolio: Any | None = None


    def _publish_live(
        self,
        event_type: str,
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
        message: str = "",
        detail: dict[str, Any] | None = None,
        order_id: str | None = None,
        signal_id: str | None = None,
        position_id: str | None = None,
    ) -> None:
        """Publish an executor event. Monitoring never blocks an order."""

        simulated = self.adapter.name == "paper"
        label = "PAPER / SIMULATED" if simulated else (
            "MT5 DEMO" if self.adapter.name == "mt5" else "cTRADER DEMO"
        )
        payload = {
            "mode": self.mode,
            "broker": self.adapter.name,
            "label": label,
            "simulated": simulated,
        }
        payload.update(detail or {})
        try:
            from app.live.events import publish_event

            publish_event(
                event_type,
                account_id=self.account_id,
                engine_id=self.engine_id,
                symbol=symbol,
                timeframe=timeframe,
                source="EXECUTOR",
                message=message,
                detail=payload,
                order_id=order_id,
                signal_id=signal_id,
                position_id=position_id,
            )
        except Exception:  # noqa: BLE001 - the order path is already decided
            logger.warning(
                "Executor live event failed",
                extra={
                    "event": "executor_live_event_failed",
                    "type": event_type,
                    "account": self.account_id,
                },
            )


    @property
    def account_scope(self) -> str:
        """The durable halt scope that belongs to this account alone."""

        return f"account:{self.account_id}"

    def _kill_switch_reason(self) -> str | None:
        """The deployment-wide halt, or this account's own halt.

        Two scopes exist so a breach on one account stops that account without
        stopping the platform, and the global switch still stops everything.
        An unreadable state counts as halted: unknown is not permission.
        """

        for scope in (GLOBAL_SCOPE, self.account_scope):
            try:
                record = self.control.load(scope)
            except Exception as exc:  # noqa: BLE001 - unknown state is halted
                logger.error(
                    "Kill switch state could not be read",
                    extra={
                        "event": "kill_switch_unavailable",
                        "scope": scope,
                        "reason": type(exc).__name__,
                    },
                )
                return "CONTROL_STATE_UNAVAILABLE"
            if record.halted:
                label = "this account" if scope != GLOBAL_SCOPE else "the deployment"
                return f"{record.halt_reason or 'halted'} ({label})"
        return None

    # --- execution -----------------------------------------------------
    def decide(self, signal: TradeSignal, context: RiskContext) -> RiskDecision:
        """Apply the shared gate with **this account's** sizing, and return the decision.

        Extracted so a cycle supervisor can obtain the decision *before* the order is
        built: the authorised volume has to be known before a token can bind it, and
        re-deriving it later inside :meth:`execute` would let the two disagree.
        """

        account = self.adapter.account_info()
        currency = account.currency or self.config.account_currency
        instrument = self.adapter.instrument(signal.symbol)
        #: Measure the gap between the plan and what can actually be filled, and
        #: carry the broker's margin/leverage into the gate.  A missing reading
        #: stays ``None`` so the rule is skipped, not fabricated.
        slippage: float | None = None
        try:
            side = OrderSide.BUY if signal.direction.upper() == "BUY" else OrderSide.SELL
            #: A paper adapter quotes its active context. Set the timeframe before
            #: asking, or an H1/D1 entry is compared with an M1 close and the
            #: resulting "slippage" is a different instrument's timeframe, not a
            #: market move.
            attach = getattr(self.adapter, "attach_order_context", None)
            if callable(attach):
                attach(timeframe=signal.timeframe, strategy=self.strategy)
            quote = self.adapter.quote(signal.symbol)
            slippage = abs(
                float(quote.entry_price(side)) - float(signal.entry_price)
            ) / float(instrument.pip_size)
        except BrokerError:  # pragma: no cover - quote unavailable
            slippage = None
        context = replace(
            context,
            margin_available=account.margin_available,
            margin_used=account.margin_used,
            leverage=(
                float(account.leverage) if getattr(account, "leverage", 0.0) else None
            ),
            estimated_slippage_pips=slippage,
        )
        per_pip = broker_pip_value(
            signal.symbol, instrument, account_currency=currency, config=self.config
        )

        def sizer(target: TradeSignal, equity: float, costs_per_lot: float):
            return size_for_instrument(
                target,
                equity,
                costs_per_lot,
                instrument=instrument,
                account_currency=currency,
                config=self.config,
            )

        # The gate is shared, but the size and the pip value are this account's:
        # its broker's volume grid decides whether the risk budget is expressible
        # at all.
        return evaluate_signal(
            signal,
            context,
            self.config,
            sizer=sizer,
            pip_value=lambda _symbol: per_pip,
        )

    def execute(
        self,
        signal: TradeSignal,
        *,
        context: RiskContext,
        timeframe: str,
        authorisation: Any | None = None,
        decision: RiskDecision | None = None,
        authorised_volume: float | None = None,
    ) -> ExecutionOutcome:
        """Gate, reserve, verify, submit, record.  Never raises for a broker refusal.

        ``authorisation`` is the signed token a supervisor issues (M1). A **live**
        order always requires one; a demo order requires one when
        ``EXECUTION_AUTHORISATION_REQUIRED`` is true, so the demo path can rehearse the
        same contract the live path enforces.

        ``decision`` lets a supervised cycle hand over the decision it already took, so
        the gate is not evaluated twice and the token cannot disagree with a second
        evaluation. ``authorised_volume`` is the size the supervisor's portfolio stage
        settled on; when it is supplied the executor does **not** re-apply the
        portfolio guard (it was applied before the token was issued) and it submits at
        exactly that size.
        """

        if signal.expired():
            return ExecutionOutcome(
                status="blocked",
                code="SIGNAL_EXPIRED",
                message=(
                    "the signal's validity window has passed; a late bar is not a "
                    "current plan"
                ),
            )

        halted = self._kill_switch_reason()
        if halted is not None:
            notifications.notify_async(
                "kill_switch",
                f"An order for {signal.symbol} was refused by a halt",
                account=self.account_id[:8],
                symbol=signal.symbol,
                reason=halted,
            )
            return ExecutionOutcome(
                status="blocked", code="KILL_SWITCH", message=halted
            )

        account = self.adapter.account_info()
        currency = account.currency or self.config.account_currency
        instrument = self.adapter.instrument(signal.symbol)
        if decision is None:
            decision = self.decide(signal, context)
        if not decision.approved:
            return ExecutionOutcome(
                status="blocked",
                code=decision.display_code,
                message="; ".join(decision.reasons) or "the risk gate refused the signal",
                decision=decision,
            )

        reference = signal.entry_price
        if reference is None or reference <= 0:  # pragma: no cover - defensive
            return ExecutionOutcome(
                status="blocked", code="NO_REFERENCE_PRICE", message="no entry price"
            )
        side = OrderSide.BUY if signal.direction.upper() == "BUY" else OrderSide.SELL
        client_order_id = deterministic_client_order_id(
            account_id=self.account_id,
            signal=signal,
            timeframe=timeframe,
            strategy=self.strategy,
        )
        #: The size that will actually be sent. A supervised cycle supplies the
        #: already-reduced figure so the token and the order cannot disagree.
        lots = float(authorised_volume) if authorised_volume is not None else decision.lots
        try:
            request = OrderRequest(
                client_order_id=client_order_id,
                signal_id=signal.signal_id
                or f"{signal.symbol}-{timeframe}-{getattr(signal, 'bar_time', '')}",
                symbol=signal.symbol,
                side=side,
                volume=lots,
                stop_price=signal.stop_price,
                target_price=signal.target_price,
                order_type=OrderType.MARKET,
                reference_price=reference,
                strategy=self.strategy,
            )
        except ValueError as exc:
            return ExecutionOutcome(
                status="blocked",

                code="INVALID_ORDER",
                message=str(exc),
                decision=decision,
            )

        # Exposure is a hard, separate limit: the price-based gate cannot see how
        # much notional the account already carries.
        report = compute_exposure(
            self.adapter.positions(),
            resolver=self.adapter.instrument,
            equity=context.equity,
            currency=currency,
            config=self.config,
        )
        projection = project_order(
            report,
            symbol=signal.symbol,
            volume=decision.lots,
            price=reference,
            spec=instrument,
            config=self.config,
        )
        exposure_view = {
            "now": report.to_dict(),
            "projection": projection,
        }
        if not projection["ok"]:
            notifications.notify_async(
                "exposure_blocked",
                f"{signal.symbol} was refused by an exposure cap",
                account=self.account_id[:8],
                symbol=signal.symbol,
                code=projection["code"],
            )
            return ExecutionOutcome(
                status="blocked",
                code=projection["code"],
                message=projection["message"],
                decision=decision,
                exposure=exposure_view,
            )

        # --- M3: the portfolio decides before the ledger does --------------------
        #
        # The per-account gate just approved this trade. This asks whether the
        # *platform* can carry it: two accounts on correlated pairs pass their own
        # gates and breach the aggregate one. The guard may only reduce, never
        # enlarge, so the order that reaches the broker is never bigger than the one
        # the account was sized for.
        #
        # A supervised cycle has already run this stage (and bound its result into the
        # authorisation), so re-running it here could only disagree with the token.
        if self.portfolio is not None and authorised_volume is None:

            verdict = self.portfolio.evaluate(
                symbol=signal.symbol,
                side=signal.direction,
                volume=float(decision.lots),
                price=reference,
                account_id=self.account_id,
                environment=self.mode,
                planned_loss=float(decision.planned_loss),
                spec=instrument,
            )
            if not verdict.ok:
                notifications.notify_async(
                    "portfolio_blocked",
                    f"{signal.symbol} was refused by a portfolio cap",
                    account=self.account_id[:8],
                    symbol=signal.symbol,
                    codes=",".join(verdict.codes),
                )
                return ExecutionOutcome(
                    status="blocked",
                    code=(verdict.codes[0] if verdict.codes else "PORTFOLIO_BLOCKED"),
                    message="; ".join(verdict.reasons)
                    or "the portfolio guard refused the order",
                    decision=decision,
                )
            if verdict.volume is not None and verdict.volume < float(request.volume):
                request = replace(request, volume=float(verdict.volume))

        entry = LedgerEntry.from_request(
            request, broker=self.adapter.name, mode=self.mode, account_id=self.account_id
        )

        if not self.store.reserve(entry):
            return ExecutionOutcome(
                status="duplicate",
                code="DUPLICATE_ORDER",
                message="this bar's signal was already reserved for this account",
                client_order_id=client_order_id,
                decision=decision,
            )

        # --- M1: verify the signed authorisation before any broker call --------
        #
        # The ledger reservation above is the *durable* half of single use: the token
        # is bound to this ``client_order_id``, and the unique
        # ``(broker, client_order_id)`` constraint means a replay cannot reserve
        # twice. This is the *verifying* half: whether a separate component
        # authorised this exact order.
        required = self.mode == "live" or bool(
            getattr(self.config, "execution_authorisation_required", False)
        )
        if required or authorisation is not None:
            verdict = verify_authorisation(
                authorisation,
                AuthorisationExpectation(
                    account_id=self.account_id,
                    broker=self.adapter.name,
                    environment=self.mode,
                    instrument=signal.symbol,
                    direction=signal.direction,
                    #: The volume the executor is about to send, not the one the gate
                    #: originally sized: a token that authorised 0.10 must not be
                    #: presented against a 0.05 order, and vice versa.
                    volume=float(request.volume),

                    client_order_id=client_order_id,
                    stop_price=signal.stop_price,
                    target_price=signal.target_price,
                    kill_switch_halted=False,
                    permitted=True,
                ),
                config=self.config,
                registry=self._authorisations,
                consume=True,
            )
            if not verdict.ok:
                self.store.update(
                    entry.with_result(
                        OrderResult(
                            broker=self.adapter.name,
                            client_order_id=client_order_id,
                            status=OrderStatus.REJECTED,
                            accepted=False,
                            code=verdict.code,
                            message=verdict.message,
                        )
                    )
                )
                notifications.notify_async(
                    "order_refused",
                    f"{signal.symbol} was refused: {verdict.code}",
                    account=self.account_id[:8],
                    symbol=signal.symbol,
                    code=verdict.code,
                )
                self._publish_live(
                    "ORDER_REJECTED",
                    symbol=signal.symbol,
                    timeframe=timeframe,
                    order_id=client_order_id,
                    signal_id=request.signal_id,
                    message=f"{signal.symbol} refused before submission: {verdict.message}",
                    detail={"code": verdict.code, "volume": float(request.volume)},
                )
                return ExecutionOutcome(
                    status="blocked",
                    code=verdict.code,
                    message=verdict.message,
                    client_order_id=client_order_id,
                    decision=decision,
                )

        try:
            #: An adapter that keeps its own book (the paper ledger) is told the
            #: timeframe, strategy and risk this fill belongs to; a broker adapter
            #: ignores it because the wire carries that in the payload.
            attach = getattr(self.adapter, "attach_order_context", None)
            if callable(attach):
                attach(
                    timeframe=timeframe,
                    strategy=self.strategy,
                    risk_amount=float(decision.risk_amount),
                    bar_time=getattr(signal, "bar_time", None),
                )
            self._publish_live(
                "ORDER_PREPARED",
                symbol=signal.symbol,
                timeframe=timeframe,
                order_id=client_order_id,
                signal_id=request.signal_id,
                message=f"{signal.symbol} order prepared for adapter submission",
                detail={
                    "side": side.value.upper(),
                    "volume": float(request.volume),
                    "order_type": request.order_type.value,
                    "reference_price": reference,
                    "stop_price": signal.stop_price,
                    "target_price": signal.target_price,
                    "strategy": self.strategy,
                },
            )
            self._publish_live(
                "ORDER_SUBMITTED",
                symbol=signal.symbol,
                timeframe=timeframe,
                order_id=client_order_id,
                signal_id=request.signal_id,
                message=(
                    f"{side.value.upper()} {request.volume} {signal.symbol} "
                    f"submitted at {reference}"
                ),
                detail={
                    "side": side.value.upper(),
                    "volume": float(request.volume),
                    "order_type": request.order_type.value,
                    "reference_price": reference,
                    "stop_price": signal.stop_price,
                    "target_price": signal.target_price,
                    "strategy": self.strategy,
                },
            )
            result = self.adapter.submit_order(request)
        except BrokerError as exc:
            # The broker refused before any fill could exist.  The ledger keeps
            # the refusal so the same bar is not retried automatically.
            self.store.update(
                entry.with_result(
                    OrderResult(
                        broker=self.adapter.name,
                        client_order_id=client_order_id,
                        status=OrderStatus.REJECTED,
                        accepted=False,
                        code=getattr(exc, "code", type(exc).__name__),
                        message=str(exc),
                    )
                )
            )
            notifications.notify_async(
                "order_rejected",
                f"{signal.symbol} was rejected by the broker: {exc}",
                account=self.account_id[:8],
                symbol=signal.symbol,
                code=getattr(exc, "code", type(exc).__name__),
            )
            self._publish_live(
                "ORDER_REJECTED",
                symbol=signal.symbol,
                timeframe=timeframe,
                order_id=client_order_id,
                signal_id=request.signal_id,
                message=f"{signal.symbol} rejected by the broker: {exc}",
                detail={
                    "code": getattr(exc, "code", type(exc).__name__),
                    "error": str(exc),
                    "volume": float(request.volume),
                },
            )
            return ExecutionOutcome(
                status="rejected",
                code=getattr(exc, "code", type(exc).__name__),
                message=str(exc),
                client_order_id=client_order_id,
                decision=decision,
            )

        self.store.update(entry.with_result(result))
        self.submissions += 1
        raw = dict(getattr(result, "raw", None) or {})
        fill_detail = {
            "status": result.status.value,
            "filled_volume": float(result.filled_volume or 0.0),
            "average_price": result.average_price,
            "commission": result.commission,
            "swap": result.swap,
            "profit": result.profit,
            "broker_order_id": result.broker_order_id,
            "position_id": raw.get("position_id") or result.broker_order_id,
            "code": result.code,
            "message": result.message,
            "slippage": raw.get("slippage"),
            "latency_ms": raw.get("latency_ms"),
            "spread": raw.get("spread"),
        }
        if result.accepted:
            self._publish_live(
                "ORDER_ACCEPTED",
                symbol=signal.symbol,
                timeframe=timeframe,
                order_id=client_order_id,
                signal_id=request.signal_id,
                position_id=str(raw.get("position_id") or result.broker_order_id or ""),
                message=(
                    f"{signal.symbol} accepted by {self.adapter.name}: "
                    f"{status_label(result)}"
                ),
                detail=fill_detail,
            )
        if result.status.value == "filled":
            self._publish_live(
                "ORDER_FILLED",
                symbol=signal.symbol,
                timeframe=timeframe,
                order_id=client_order_id,
                signal_id=request.signal_id,
                position_id=str(raw.get("position_id") or result.broker_order_id or ""),
                message=(
                    f"{result.filled_volume or request.volume} {signal.symbol} filled "
                    f"at {result.average_price}"
                ),
                detail=fill_detail,
            )
            if self.adapter.name != "paper":
                self._publish_live(
                    "POSITION_OPENED",
                    symbol=signal.symbol,
                    timeframe=timeframe,
                    order_id=client_order_id,
                    signal_id=request.signal_id,
                    position_id=str(result.broker_order_id or ""),
                    message=(
                        f"{side.value.upper()} {result.filled_volume or request.volume} "
                        f"{signal.symbol} opened on {self.adapter.name} demo"
                    ),
                    detail={
                        "side": side.value.upper(),
                        "volume": float(result.filled_volume or request.volume),
                        "entry_price": result.average_price,
                        "stop_price": signal.stop_price,
                        "target_price": signal.target_price,
                        "strategy": self.strategy,
                        "risk_amount": float(decision.risk_amount),
                    },
                )
        elif not result.accepted:
            self._publish_live(
                "ORDER_REJECTED",
                symbol=signal.symbol,
                timeframe=timeframe,
                order_id=client_order_id,
                signal_id=request.signal_id,
                message=(
                    f"{signal.symbol} was not accepted: "
                    f"{result.code or 'no code'}"
                ),
                detail=fill_detail,
            )
        notifications.notify_async(
            "order_submitted",
            f"{signal.symbol} {side.value.upper()} {decision.lots} lots: {status_label(result)}",
            account=self.account_id[:8],
            symbol=signal.symbol,
            lots=decision.lots,
            broker_order=result.broker_order_id,
        )
        status = (
            "filled"
            if result.status.value == "filled"
            else "placed"
            if result.accepted
            else "rejected"
        )
        return ExecutionOutcome(
            status=status,
            code=result.code,
            message=result.message,
            client_order_id=client_order_id,
            decision=decision,
            order_result=result,
            exposure=exposure_view,
        )

    # --- position management -------------------------------------------
    def manage(
        self, rules: Any | None = None, *, now: datetime | None = None
    ) -> list[Any]:
        """Break-even, trail, take partial profit and time out this account's book.

        The rules are shared with the console's engine, so an engine process and a
        console cycle protect a position the same way.  Management is deliberately
        independent of the entry gate and of the scheduler: an engine whose runner
        loop is the only clock must still move a stop and time a position out.
        """

        from app.execution.engine import ManagementAction, ManagementRules

        adapter = self.adapter
        if not adapter.is_connected:
            raise BrokerConnectionError(f"{adapter.name} is not connected")
        rules = rules or ManagementRules()
        moment = now or datetime.now(timezone.utc)
        actions: list[ManagementAction] = []

        for position in adapter.positions():
            spec = adapter.instrument(position.symbol)
            if not position.protected:
                actions.append(
                    ManagementAction(
                        broker=adapter.name,
                        position_id=position.position_id,
                        action="UNPROTECTED",
                        detail="the broker holds no stop loss for this position",
                    )
                )
                continue

            risk = position.risk_distance or 0.0
            if risk <= 0:
                continue

            quote_for = getattr(adapter, "quote_for", None)
            timeframe = str(
                (getattr(position, "raw", None) or {}).get("timeframe") or ""
            )
            quote = (
                quote_for(position.symbol, timeframe)
                if callable(quote_for) and timeframe
                else adapter.quote(position.symbol)
            )
            price = quote.bid if position.side is OrderSide.BUY else quote.ask
            sign = position.side.sign
            r_multiple = (price - position.entry_price) * sign / risk
            current_stop = position.stop_price or 0.0

            if r_multiple >= rules.break_even_at_r:
                candidate = position.entry_price
                if (candidate - current_stop) * sign > 1e-12:
                    result = adapter.set_stop_loss(position.position_id, candidate)
                    actions.append(
                        ManagementAction(
                            adapter.name,
                            position.position_id,
                            "BREAK_EVEN",
                            f"moved the stop to the entry at {r_multiple:.2f}R",
                            result,
                        )
                    )
                    current_stop = candidate

            if r_multiple >= rules.trail_at_r:
                candidate = price - sign * risk * rules.trail_distance_r
                if (candidate - current_stop) * sign > 1e-12:
                    result = adapter.set_stop_loss(position.position_id, candidate)
                    actions.append(
                        ManagementAction(
                            adapter.name,
                            position.position_id,
                            "TRAILING_STOP",
                            f"trailed the stop at {r_multiple:.2f}R",
                            result,
                        )
                    )

            if (
                r_multiple >= rules.partial_at_r
                and float(position.volume) > spec.volume_min
            ):
                volume = spec.normalise_volume(
                    float(position.volume) * rules.partial_fraction
                )
                if volume > 0:
                    result = adapter.close_position(position.position_id, volume)
                    actions.append(
                        ManagementAction(
                            adapter.name,
                            position.position_id,
                            "PARTIAL_PROFIT",
                            f"closed {volume:.2f} lots at {r_multiple:.2f}R",
                            result,
                        )
                    )

            if position.opened_at is not None:
                held = moment - position.opened_at
                if held > timedelta(hours=rules.max_holding_hours):
                    result = adapter.close_position(position.position_id)
                    actions.append(
                        ManagementAction(
                            adapter.name,
                            position.position_id,
                            "TIME_EXIT",
                            f"held for {held.total_seconds() / 3600.0:.1f}h",
                            result,
                        )
                    )

        if any(
            action.action in ("PARTIAL_PROFIT", "TIME_EXIT")
            and action.result is not None
            and action.result.accepted
            for action in actions
        ):
            self.reconcile_positions()
        return actions

    def reconcile_positions(self) -> list[str]:
        """Close ledger rows whose broker position has gone away.

        Returns the ``client_order_id`` values that were closed.  A row still in
        ``reserved`` is left alone: the broker may never have received it, and the
        submission path owns that ambiguity.  Every other open row that names a
        position (or an order the broker acknowledged) is a position the broker no
        longer holds, so it is closed here rather than reported as a mismatch on
        every tick.
        """

        adapter = self.adapter
        if not adapter.is_connected:
            raise BrokerConnectionError(f"{adapter.name} is not connected")
        live = {str(item.position_id) for item in adapter.positions()}
        closed: list[str] = []
        for entry in self.store.open_entries(adapter.name):
            #: The ledger is per broker, not per account, so a shared broker name
            #: must not let this account close another account's rows.
            if entry.account_id and entry.account_id != self.account_id:
                continue
            if entry.status == "reserved":
                continue
            position_id = entry_position_id(entry) or entry.broker_order_id
            if not position_id or str(position_id) in live:
                continue
            self.store.update(
                replace(
                    entry,
                    status="closed",
                    updated_at=datetime.now(timezone.utc),
                )
            )
            closed.append(entry.client_order_id)
        if closed:
            logger.info(
                "Closed ledger rows for positions the broker no longer holds",
                extra={
                    "event": "account_reconcile_closed",
                    "account": self.account_id,
                    "count": len(closed),
                },
            )
        return closed

    def reconcile(self) -> dict[str, Any]:
        """A small reconciliation summary for the engine record and the console."""

        live = self.adapter.positions()
        closed = self.reconcile_positions()
        return {
            "open_positions": len(live),
            "closed_ledger_rows": closed,
            "unprotected": [
                item.position_id for item in live if not item.protected
            ],
        }
