"""One execution engine for both brokers.

The engine is the only place that turns a strategy signal into a broker
order.  It is responsible for everything that must not differ per broker:

* **Routing.** ``MT5_ONLY``, ``CTRADER_ONLY`` or ``HYBRID``.  A signal is
  never sent to both brokers unless ``HYBRID_DUAL_EXECUTION`` is enabled,
  and each broker always sees the same deterministic idempotency key.
* **Rebasing.** Prices come from that broker's quote, never from the other
  platform's price.  Only the signal's risk and reward *distances* carry
  across adapters.
* **Independent risk.** Each broker has its own equity, open risk and daily
  counters; a rejection on one account does not resize the other.
* **Idempotency.** The ledger reserves the key before the broker is
  contacted, so a retry or restart cannot duplicate an order.
* **Kill switch.** Halted means no new order, while protective management
  (stops, break-even, closes) keeps working.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.broker.base import BrokerAdapter
from app.broker.errors import (
    BrokerConnectionError,
    BrokerError,
    BrokerNotConfigured,
    BrokerRejected,
    BrokerTimeout,
    ExecutionDisabled,
    RiskLimitBreached,
)
from app.broker.models import (
    AccountInfo,
    ExecutionMode,
    OrderRequest,
    OrderResult,
    OrderSide,
    OrderStatus,
    OrderType,
    PendingOrder,
    Position,
    Quote,
    ReconciliationReport,
    RoutingMode,
)
from app.config import Settings, settings
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.authorisation_token import (
    AuthorisationExpectation,
    InMemoryConsumptionRegistry,
    verify_authorisation,
)

from app.execution.control import (
    CONTROL_STATE_UNAVAILABLE,
    GLOBAL_SCOPE,
    DatabaseExecutionControl,
    ExecutionControlStore,
    InMemoryExecutionControl,
)
from app.execution.events import (
    DatabaseExecutionEventStore,
    ExecutionEvent,
    ExecutionEventStore,
    InMemoryExecutionEventStore,
)
from app.observability.chain import audit_chain

from app.execution.state import (
    DatabaseExecutionStore,
    ExecutionStore,
    LedgerEntry,
    entry_position_id,
)
from app.execution.tracker import PositionTracker, SyncResult
from app.observability import metrics
from app.observability.notifications import notify
from app.risk.gate import RiskContext, RiskDecision, evaluate_signal
from app.risk.sizing import pip_value_per_lot
from app.strategies.base import TradeSignal

__all__ = [
    "BrokerRejection",
    "ExecutionEngine",
    "ExecutionReport",
    "ManagementAction",
    "ManagementRules",
    "build_adapters",
]

logger = logging.getLogger(__name__)

#: Codes that describe a standing condition rather than one attempt. Recording
#: them once per order keeps the lifecycle log readable when the same signal is
#: evaluated on every cycle of a halted or paused engine.
_IDEMPOTENT_CODES = frozenset(
    {
        "DUPLICATE",
        "KILL_SWITCH",
        "EXECUTION_PAUSED",
        "RESEARCH_ONLY",
        "LOW_CONFIDENCE",
    }
)


def build_adapters(config: Settings | None = None) -> dict[str, BrokerAdapter]:
    """Create the adapters the configured routing needs — from the registry.

    A deployment's ``.env`` is not an account.  This used to build
    ``MT5Adapter(config)`` / ``CTraderExecutionAdapter(config)`` straight from
    the environment, so an engine (and the console) could hold a session for an
    account that no ``trading_accounts`` row described.  Now each routed broker
    must resolve to a registered account with its own credentials
    (:func:`app.execution.account_sessions.resolve`), and a broker with none is
    simply absent from the mapping — the caller reports the refusal instead of
    trading something the operator never registered.

    The import is local so that a research process that never trades never
    imports the order path.
    """

    from app.execution.account_sessions import build_registered_adapters

    adapters, _provenance = build_registered_adapters(config or settings)
    return adapters



def _side(direction: str) -> OrderSide:
    value = (direction or "").strip().upper()
    if value == "BUY":
        return OrderSide.BUY
    if value == "SELL":
        return OrderSide.SELL
    raise BrokerRejected(
        f"direction {direction!r} cannot be executed", code="INVALID_DIRECTION"
    )


def _signal_id(signal: TradeSignal) -> str:
    return (
        f"{signal.strategy}:{signal.symbol}:{signal.timeframe}:"
        f"{signal.bar_time.isoformat()}"
    )


def _client_order_id(signal_id: str, broker: str) -> str:
    """Deterministic idempotency key: same signal and broker, same key."""

    digest = hashlib.sha256(f"{signal_id}|{broker}".encode()).hexdigest()
    return f"sg-{digest[:37]}"


@dataclass(frozen=True)
class BrokerRejection:
    broker: str
    code: str
    message: str

    def to_dict(self) -> dict:
        return {"broker": self.broker, "code": self.code, "message": self.message}


@dataclass(frozen=True)
class ExecutionReport:
    accepted: bool
    mode: str
    results: tuple[OrderResult, ...] = ()
    rejections: tuple[BrokerRejection, ...] = ()
    decision: RiskDecision | None = None
    duplicates: tuple[str, ...] = ()
    halted: bool = False

    def to_dict(self) -> dict:
        return {
            "accepted": self.accepted,
            "mode": self.mode,
            "halted": self.halted,
            "results": [result.to_dict() for result in self.results],
            "rejections": [item.to_dict() for item in self.rejections],
            "duplicates": list(self.duplicates),
            "risk": (
                None
                if self.decision is None
                else {
                    "approved": self.decision.approved,
                    "status": self.decision.status,
                    "codes": list(self.decision.codes),
                    "lots": self.decision.lots,
                    "planned_loss": self.decision.planned_loss,
                }
            ),
        }


@dataclass(frozen=True)
class ManagementRules:
    """Break-even, trailing, partial profit taking and holding limits.

    Every threshold is expressed in R (multiples of the position's own risk),
    so the rules mean the same thing for both brokers.
    """

    break_even_at_r: float = 1.0
    trail_at_r: float = 1.5
    trail_distance_r: float = 0.5
    partial_at_r: float = 1.0
    partial_fraction: float = 0.5
    max_holding_hours: float = 48.0

    def __post_init__(self) -> None:
        for name, value in (
            ("break_even_at_r", self.break_even_at_r),
            ("trail_at_r", self.trail_at_r),
            ("trail_distance_r", self.trail_distance_r),
            ("partial_at_r", self.partial_at_r),
            ("partial_fraction", self.partial_fraction),
            ("max_holding_hours", self.max_holding_hours),
        ):
            if value <= 0:
                raise ValueError(f"{name} must be greater than 0")
        if not 0 < self.partial_fraction < 1:
            raise ValueError("partial_fraction must be between 0 and 1")


@dataclass(frozen=True)
class ManagementAction:
    broker: str
    position_id: str
    action: str
    detail: str
    result: OrderResult | None = None

    def to_dict(self) -> dict:
        return {
            "broker": self.broker,
            "position_id": self.position_id,
            "action": self.action,
            "detail": self.detail,
            "accepted": None if self.result is None else self.result.accepted,
        }


@dataclass
class _BrokerState:
    day: date
    baseline: float
    trades: int = 0


class ExecutionEngine:
    """Route a signal to one broker, with independent risk and idempotency."""

    def __init__(
        self,
        adapters: Mapping[str, BrokerAdapter] | None = None,
        *,
        store: ExecutionStore | None = None,
        authorisation: ExecutionAuthorisation | None = None,
        config: Settings | None = None,
        mode: ExecutionMode | None = None,
        realised_pnl_provider: Callable[[str], float] | None = None,
        tracker: PositionTracker | None = None,
        control: ExecutionControlStore | None = None,
        events: ExecutionEventStore | None = None,
        scope: str = GLOBAL_SCOPE,
        account_id: str = "",
    ) -> None:

        self.config = config or settings
        self.authorisation = authorisation or ExecutionAuthorisation.from_settings(
            self.config
        )
        if store is None:
            raise ValueError(
                "an ExecutionStore is required: duplicate protection must survive a "
                "restart, so there is no implicit in-memory default"
            )
        self.store = store
        self.adapters: dict[str, BrokerAdapter] = dict(
            adapters if adapters is not None else build_adapters(self.config)
        )
        if not self.adapters:
            raise BrokerNotConfigured(
                f"no broker adapter matches BROKER_ROUTING={self.config.broker_routing}"
            )

        if mode is None:
            mode = (
                ExecutionMode.LIVE
                if self.authorisation.live_allowed
                else ExecutionMode.DEMO
                if self.authorisation.demo_allowed
                else ExecutionMode.PAPER
            )
        self.mode = mode
        # The tracker, when present, is the authority for realised P&L and
        # therefore for the daily loss limit.  The callable is the legacy
        # research hook and is only consulted without a tracker.
        self.tracker = tracker
        self._realised_pnl = realised_pnl_provider
        self._halted = False
        self._halt_reason = ""
        self._state: dict[str, _BrokerState] = {}

        # The kill switch and the daily counter must outlive the process.  A
        # durable ledger implies durable control state; an in-memory ledger (a
        # unit test or the simulated terminal) gets matching in-memory control.
        self.scope = scope
        #: M1: the account this engine trades, when it is one account's engine. The
        #: console's shared engine has none, and a token it cannot attribute is refused
        #: rather than assumed.
        self.account_id = str(account_id or "").strip()
        self._authorisations = InMemoryConsumptionRegistry()

        self.control: ExecutionControlStore = control or (
            DatabaseExecutionControl()
            if isinstance(store, DatabaseExecutionStore)
            else InMemoryExecutionControl()
        )
        self._control_error = ""
        # The lifecycle log follows the ledger: a durable ledger implies a
        # durable audit trail. An in-memory ledger (tests, the simulated
        # terminal) gets a matching in-memory log.
        self.events: ExecutionEventStore = events or (
            DatabaseExecutionEventStore()
            if isinstance(store, DatabaseExecutionStore)
            else InMemoryExecutionEventStore()
        )
        self._event_error = ""
        #: M2: the hash-linked trail's own failure state. Kept separate from
        #: ``_event_error`` so the entry gate can report *which* trail failed.
        self._chain_error = ""
        #: Last reconciliation fingerprint per broker, so a repeated identical
        #: mismatch is not appended to the audit trail on every poll.
        self._reconcile_seen: dict[str, tuple[str, ...]] = {}
        #: A signal refused before an order existed is identified by its signal,
        #: not by an order id. Polling a halted engine would otherwise append the
        #: same refusal on every cycle and bury the real history.
        self._event_dedupe: set[tuple[str, str, str]] = set()
        try:
            record = self.control.load(self.scope)
        except Exception as exc:  # fail closed: unknown state is "halted"
            self._halted = True
            self._halt_reason = CONTROL_STATE_UNAVAILABLE
            self._control_error = type(exc).__name__
            logger.error(
                "Execution control state is unavailable; starting halted",
                extra={
                    "event": "control_state_unavailable",
                    "reason": type(exc).__name__,
                },
            )
        else:
            if record.halted:
                self._halted = True
                self._halt_reason = record.halt_reason or "persisted"
                logger.warning(
                    "Execution engine restored a persisted kill switch",
                    extra={
                        "event": "kill_switch_restored",
                        "reason": self._halt_reason,
                    },
                )

    def _authorisation_required(self) -> bool:
        """Whether a signed authorisation is mandatory for this submission.

        Live is always true: the token is the only artefact that proves a component
        other than the submitter authorised this exact order. Demo is opt-in through
        ``EXECUTION_AUTHORISATION_REQUIRED``, because the issuing supervisor lands in
        M7 and a demo deployment must keep working until then.
        """

        if self.mode is ExecutionMode.LIVE:
            return True
        return bool(
            getattr(self.config, "execution_authorisation_required", False)
        )

    # --- lifecycle ----------------------------------------------------
    @property
    def halted(self) -> bool:


        return self._halted

    @property
    def halt_reason(self) -> str:
        return self._halt_reason

    @property
    def control_error(self) -> str:
        """Name of the last control-store failure, or an empty string."""

        return self._control_error

    @property
    def event_error(self) -> str:
        """Name of the last lifecycle-log failure, or an empty string.

        A failure here is reported, never raised: the audit trail must not be
        able to block a protective close.
        """

        return self._event_error

    # --- lifecycle log --------------------------------------------------
    def _event(
        self,
        client_order_id: str,
        stage: str,
        outcome: str,
        *,
        broker: str = "",
        symbol: str = "",
        side: str = "",
        code: str = "",
        message: str = "",
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        """Append one lifecycle event. Never raises."""

        if not (client_order_id or "").strip():
            return
        # Codes that describe a *state of the signal*, not a new attempt: the
        # same signal polled repeatedly must not append the same finding.
        atomic = stage == "signal" or (code or "") in _IDEMPOTENT_CODES
        if atomic:
            key = (client_order_id, stage, code or "")
            if key in self._event_dedupe:
                return
            if self._event_already_recorded(client_order_id, stage, code or ""):
                # A previous process already wrote this standing event.
                self._event_dedupe.add(key)
                return
            self._event_dedupe.add(key)
            if len(self._event_dedupe) > 5_000:  # pragma: no cover - long session
                self._event_dedupe.clear()
                self._event_dedupe.add(key)
        try:
            self.events.append(
                ExecutionEvent(
                    client_order_id=client_order_id,
                    broker=(broker or "").strip().lower(),
                    stage=stage,
                    outcome=outcome,
                    symbol=symbol or "",
                    side=(side or "").lower(),
                    code=code or "",
                    message=message or "",
                    detail=dict(detail or {}),
                )
            )
        except Exception as exc:  # an audit outage must not stop trading
            self._event_error = type(exc).__name__
            metrics.increment("execution_event_failures")
            logger.error(
                "Execution event could not be recorded",
                extra={
                    "event": "execution_event_failed",
                    "stage": stage,
                    "client_order_id": client_order_id,
                    "reason": type(exc).__name__,
                },
            )
        # M2: the hash-linked mirror. A failure here is recorded in its own field so the
        # entry gate can refuse *new* entries while a protective close still proceeds.
        record = audit_chain.record(
            stage,
            outcome,
            client_order_id=client_order_id,
            broker=(broker or "").strip().lower(),
            symbol=symbol or "",
            side=(side or "").lower(),
            code=code or "",
            mode=self.mode.value,
        )
        if record is None:
            self._chain_error = "audit chain append failed"

    def _event_already_recorded(
        self, client_order_id: str, stage: str, code: str
    ) -> bool:
        """The durable half of the guard: survives a restart.

        A store that cannot answer is treated as "not recorded", so the audit
        keeps the event instead of silently dropping it.
        """

        checker = getattr(self.events, "has", None)
        if not callable(checker):
            return False
        try:
            return bool(checker(client_order_id, stage, code))
        except Exception:  # pragma: no cover - audit store unavailable
            return False

    def _client_id_for_position(self, broker: str, position_id: str) -> str:
        """The ledger order behind a broker position, or a synthetic key."""

        try:
            for entry in self.store.open_entries(broker):
                if position_id in (entry.broker_order_id, entry_position_id(entry)):
                    return entry.client_order_id
        except Exception:  # pragma: no cover - ledger unavailable
            pass
        return f"position:{broker}:{position_id}"

    def daily_state(self) -> dict[str, dict]:
        """Per-broker day baseline and order count, without side effects."""

        today = datetime.now(timezone.utc).date()
        result: dict[str, dict] = {}
        for name, adapter in self.adapters.items():
            if not adapter.is_connected:
                continue
            state = self._state.get(name)
            fresh = state is not None and state.day == today
            baseline = (
                float(state.baseline)
                if fresh and state is not None
                else float(adapter.account_info().equity)
            )
            # The counter is read from the durable control record when this
            # process has not counted a trade yet, so a restart does not make
            # the dashboard claim "0 trades" for a day that already traded.
            if fresh and state is not None:
                trades_today = int(state.trades)
                counter_source = "memory"
            else:
                try:
                    trades_today = int(self.control.trades_on(name, today))
                    counter_source = "persisted"
                except Exception:  # pragma: no cover - control store failure
                    trades_today = 0
                    counter_source = "unavailable"
            daily = self.tracker.daily(name) if self.tracker is not None else None
            result[name] = {
                "day": today.isoformat(),
                "baseline_equity": round(baseline, 2),
                "trades_today": trades_today,
                "trades_today_source": counter_source,
                "max_daily_trades": self.config.max_daily_trades,
                "opening_balance": None if daily is None else daily["opening_balance"],
                "realised_pnl": None if daily is None else daily["realised_pnl"],
                "peak_equity": None if daily is None else daily["peak_equity"],
                "source": "reconciled" if daily is not None else "unavailable",
            }
        return result

    def connect_all(self) -> dict[str, AccountInfo]:
        """Connect every configured adapter and report which ones came up."""

        connected: dict[str, AccountInfo] = {}
        for name, adapter in self.adapters.items():
            #: A socket timeout leaves the broker state unknown and is usually
            #: transient (a slow handshake), so it gets one retry. Every other
            #: refusal is deterministic and is not retried.
            for attempt in (1, 2):
                try:
                    connected[name] = adapter.connect()
                    break
                except BrokerTimeout as exc:
                    if attempt == 2:
                        logger.warning(
                            "Broker did not connect within the timeout",
                            extra={
                                "event": "broker_connect_timeout",
                                "broker": name,
                                "code": exc.code,
                                "attempts": attempt,
                            },
                        )
                    else:
                        logger.warning(
                            "Broker connect timed out; retrying once",
                            extra={"event": "broker_connect_retry", "broker": name},
                        )
                except BrokerError as exc:
                    logger.warning(
                        "Broker did not connect",
                        extra={
                            "event": "broker_connect_failed",
                            "broker": name,
                            "code": exc.code,
                        },
                    )
                    break
        if self.tracker is not None:
            # Establish the day's realised-P&L baseline as soon as an account
            # is reachable; a submission fails closed if this did not happen.
            for name in connected:
                try:
                    self.sync(name)
                except Exception as exc:  # pragma: no cover - broker or schema
                    # Connecting stays possible; submission fails closed until
                    # a baseline exists, so this cannot hide the limit.
                    logger.warning(
                        "Position tracking failed after connect",
                        extra={
                            "event": "tracking_failed",
                            "broker": name,
                            "error": type(exc).__name__,
                        },
                    )
        return connected

    def disconnect_all(self) -> None:
        for adapter in self.adapters.values():
            try:
                adapter.disconnect()
            except BrokerError:  # pragma: no cover - best effort teardown
                logger.warning(
                    "Broker did not disconnect cleanly",
                    extra={"event": "broker_disconnect_failed"},
                )

    def kill_switch(self, reason: str = "manual") -> None:
        """Stop all new orders.  Protective management keeps working.

        The state is written to the control store *before* the in-memory flag is
        trusted, so a restart cannot re-arm an engine that an operator halted.
        If the write fails the flag is still set: an in-memory halt is safer
        than no halt, and the engine reports the persistence failure.
        """

        self._halted = True
        self._halt_reason = reason
        persisted = True
        try:
            self.control.halt(self.scope, reason)
        except Exception as exc:
            persisted = False
            self._control_error = type(exc).__name__
            logger.error(
                "Kill switch could not be persisted",
                extra={
                    "event": "kill_switch_not_persisted",
                    "reason": type(exc).__name__,
                },
            )
        metrics.increment("kill_switch_engaged")
        logger.warning(
            "Execution kill switch engaged",
            extra={
                "event": "kill_switch",
                "reason": reason,
                "mode": self.mode.value,
            },
        )
        notify(
            "kill_switch",
            "Execution kill switch engaged: no new orders will be accepted.",
            reason=reason,
            persisted=persisted,
        )

    def release_kill_switch(self) -> None:
        """Clear the kill switch, refusing to claim success if it is not saved."""

        try:
            self.control.release(self.scope)
        except Exception as exc:
            logger.error(
                "Kill switch could not be released durably",
                extra={
                    "event": "kill_switch_release_failed",
                    "reason": type(exc).__name__,
                },
            )
            raise BrokerConnectionError(
                "The kill switch could not be persisted as released; it stays "
                "engaged so a restart cannot silently re-arm trading."
            ) from exc
        self._halted = False
        self._halt_reason = ""
        self._control_error = ""
        metrics.increment("kill_switch_released")
        logger.warning(
            "Execution kill switch released", extra={"event": "kill_switch_released"}
        )

    # --- read surface -------------------------------------------------
    def accounts(self) -> dict[str, dict]:
        """Dashboard-safe account payloads, keyed by adapter name."""

        payloads: dict[str, dict] = {}
        for name, adapter in self.adapters.items():
            if not adapter.is_connected:
                continue
            try:
                # A fill or a close moves the balance, so the dashboard must not
                # show the snapshot taken at connect time.
                payloads[name] = adapter.refresh_account().to_public_dict()
            except BrokerError:  # pragma: no cover - one broker may be down
                payloads[name] = adapter.account_info().to_public_dict()
        return payloads

    def quotes(self, symbol: str) -> dict[str, Quote]:
        result: dict[str, Quote] = {}
        for name, adapter in self.adapters.items():
            if not adapter.is_connected:
                continue
            try:
                result[name] = adapter.quote(symbol)
            except BrokerError:  # pragma: no cover - one broker may be down
                continue
        return result

    def positions(self, broker: str | None = None) -> list[Position]:
        names = [broker] if broker else list(self.adapters)
        positions: list[Position] = []
        for name in names:
            adapter = self.adapters.get(name)
            if adapter is not None and adapter.is_connected:
                positions.extend(adapter.positions())
        return positions

    def pending_orders(self, broker: str | None = None) -> list[PendingOrder]:
        names = [broker] if broker else list(self.adapters)
        orders: list[PendingOrder] = []
        for name in names:
            adapter = self.adapters.get(name)
            if adapter is not None and adapter.is_connected:
                orders.extend(adapter.pending_orders())
        return orders

    def status(self) -> dict:
        return {
            "mode": self.mode.value,
            "halted": self._halted,
            "halt_reason": self._halt_reason,
            "authorisation": self.authorisation.describe(),
            "controls": {
                "scope": self.scope,
                "durable": bool(getattr(self.control, "durable", False)),
                "control_error": self._control_error,
            },
            "brokers": sorted(self.adapters),
            "connected": sorted(
                name for name, adapter in self.adapters.items() if adapter.is_connected
            ),
            "open_positions": len(self.positions()),
            "pending_orders": len(self.pending_orders()),
        }

    # --- submission ---------------------------------------------------
    def submit(
        self,
        signal: TradeSignal | None,
        *,
        confidence: float | None = None,
        min_confidence: float = 0.0,
        quotes: Mapping[str, Quote] | None = None,
        authorisation: Any | None = None,
        authorisation_account: str | None = None,
    ) -> ExecutionReport:

        """Execute one signal on the configured broker(s).

        ``authorisation`` is the signed, single-use token a supervisor issues (M1).
        A live submission always requires one; a demo submission requires one when
        ``EXECUTION_AUTHORISATION_REQUIRED`` is true.
        """

        if signal is None:
            raise ValueError("submit requires a signal; use evaluate_signal for HOLD")
        if signal.expired():
            self._event(
                f"signal:{_signal_id(signal)}",
                "risk",
                "rejected",
                symbol=signal.symbol,
                side=signal.direction,
                code="SIGNAL_EXPIRED",
                message="the signal's validity window has passed",
            )
            return ExecutionReport(
                accepted=False,
                mode=self.mode.value,
                rejections=(
                    BrokerRejection(
                        "*",
                        "SIGNAL_EXPIRED",
                        "the signal's validity window has passed",
                    ),
                ),
                halted=self._halted,
            )
        if confidence is not None and confidence < min_confidence:
            self._event(
                f"signal:{_signal_id(signal)}",
                "risk",
                "rejected",
                symbol=signal.symbol,
                side=signal.direction,
                code="LOW_CONFIDENCE",
                message=f"confidence {confidence:.2f} is below {min_confidence:.2f}",
                detail={
                    "confidence": float(confidence),
                    "minimum": float(min_confidence),
                    "strategy": signal.strategy,
                },
            )
            return ExecutionReport(
                accepted=False,
                mode=self.mode.value,
                rejections=(
                    BrokerRejection(
                        "*",
                        "LOW_CONFIDENCE",
                        f"confidence {confidence:.2f} is below {min_confidence:.2f}",
                    ),
                ),
                halted=self._halted,
            )
        if self._halted:
            self._event(
                f"signal:{_signal_id(signal)}",
                "risk",
                "rejected",
                symbol=signal.symbol,
                side=signal.direction,
                code="KILL_SWITCH",
                message=f"trading is halted ({self._halt_reason or 'manual'})",
                detail={"halt_reason": self._halt_reason},
            )
            return ExecutionReport(
                accepted=False,
                mode=self.mode.value,
                rejections=(
                    BrokerRejection(
                        "*",
                        "KILL_SWITCH",
                        f"trading is halted ({self._halt_reason or 'manual'})",
                    ),
                ),
                halted=True,
            )

        # Runtime restrictions.  These can only stop orders, never start them.
        try:
            from app.runtime_config.service import runtime

            if runtime.execution_paused():
                self._event(
                    f"signal:{_signal_id(signal)}",
                    "risk",
                    "rejected",
                    symbol=signal.symbol,
                    side=signal.direction,
                    code="EXECUTION_PAUSED",
                    message="order submission is paused by the runtime settings",
                )
                return ExecutionReport(
                    accepted=False,
                    mode=self.mode.value,
                    rejections=(
                        BrokerRejection(
                            "*",
                            "EXECUTION_PAUSED",
                            "order submission is paused by the runtime settings",
                        ),
                    ),
                    halted=True,
                )
            if runtime.routing().mode == "research_only":
                self._event(
                    f"signal:{_signal_id(signal)}",
                    "risk",
                    "rejected",
                    symbol=signal.symbol,
                    side=signal.direction,
                    code="RESEARCH_ONLY",
                    message="routing is set to research_only: no broker order will be sent",
                )
                return ExecutionReport(
                    accepted=False,
                    mode=self.mode.value,
                    rejections=(
                        BrokerRejection(
                            "*",
                            "RESEARCH_ONLY",
                            "routing is set to research_only: no broker order will be sent",
                        ),
                    ),
                    halted=False,
                )
        except Exception:  # pragma: no cover - settings store unavailable
            logger.warning(
                "Runtime restrictions could not be read; the deployment gates still apply",
                extra={"event": "settings_unavailable_at_submit"},
            )

        try:
            self.authorisation.require(self.mode)
        except BrokerError as exc:
            self._event(
                f"signal:{_signal_id(signal)}",
                "authorisation",
                "rejected",
                symbol=signal.symbol,
                side=signal.direction,
                code=exc.code,
                message=str(exc),
                detail={"mode": self.mode.value},
            )
            raise

        results: list[OrderResult] = []
        rejections: list[BrokerRejection] = []
        duplicates: list[str] = []
        decision: RiskDecision | None = None

        for adapter in self._targets():
            try:
                result, decision, duplicate = self._submit_one(
                    adapter, signal, quotes, authorisation, authorisation_account
                )


            except RiskLimitBreached as exc:
                rejections.append(
                    BrokerRejection(adapter.name, exc.code, str(exc))
                )
            except BrokerError as exc:
                rejections.append(
                    BrokerRejection(adapter.name, exc.code, str(exc))
                )
            else:
                if duplicate:
                    duplicates.append(adapter.name)
                if result is not None:
                    results.append(result)

        return ExecutionReport(
            accepted=any(result.accepted for result in results),
            mode=self.mode.value,
            results=tuple(results),
            rejections=tuple(rejections),
            decision=decision,
            duplicates=tuple(duplicates),
            halted=self._halted,
        )

    def _targets(self) -> list[BrokerAdapter]:
        routing = self.authorisation.routing
        if routing is RoutingMode.MT5_ONLY:
            names = ["mt5"]
        elif routing is RoutingMode.CTRADER_ONLY:
            names = ["ctrader"]
        else:
            primary = self.config.hybrid_primary
            secondary = "ctrader" if primary == "mt5" else "mt5"
            names = [primary]
            # Dual execution has to be opted into: a single signal is never
            # sent to both platforms by default.
            if self.authorisation.dual_execution:
                names.append(secondary)

        selected = [
            self.adapters[name]
            for name in names
            if name in self.adapters and self.authorisation.permits_broker(name)
        ]
        if not selected:
            denied = {
                name: self.authorisation.deny_reason(name)
                for name in names
                if name in self.adapters
            }
            raise ExecutionDisabled(
                "no configured broker is authorised for order submission: "
                + ", ".join(f"{name}={reason}" for name, reason in denied.items())
            )
        return selected

    def _submit_one(
        self,
        adapter: BrokerAdapter,
        signal: TradeSignal,
        quotes: Mapping[str, Quote] | None,
        authorisation: Any | None = None,
        authorisation_account: str | None = None,
    ) -> tuple[OrderResult | None, RiskDecision | None, bool]:


        if not adapter.is_connected:
            raise BrokerConnectionError(f"{adapter.name} is not connected")

        signal_id = _signal_id(signal)
        client_order_id = _client_order_id(signal_id, adapter.name)
        self._event(
            client_order_id,
            "signal",
            "info",
            broker=adapter.name,
            symbol=signal.symbol,
            side=signal.direction,
            code="SIGNAL",
            message=(
                f"{signal.strategy} {signal.direction} {signal.symbol} "
                f"{signal.timeframe}"
            ),
            detail={
                "strategy": signal.strategy,
                "timeframe": signal.timeframe,
                "entry": signal.entry_price,
                "stop": signal.stop_price,
                "target": signal.target_price,
                "bar_time": signal.bar_time.isoformat(),
                "reasons": list(signal.reasons or ()),
            },
        )
        now = datetime.now(timezone.utc)
        reservation = LedgerEntry(
            client_order_id=client_order_id,
            broker=adapter.name,
            symbol=signal.symbol,
            signal_id=signal_id,
            side=(signal.direction or "").strip().lower(),
            status="reserved",
            mode=self.mode.value,
            request={
                "strategy": signal.strategy,
                "bar_time": signal.bar_time.isoformat(),
            },
            created_at=now,
            updated_at=now,
        )
        # The reservation is committed *before* the broker is contacted.  If
        # the outcome is ambiguous the reservation stays open, so a retry
        # reconciles instead of resending the same signal.
        if not self.store.reserve(reservation):
            self._event(
                client_order_id,
                "submission",
                "info",
                broker=adapter.name,
                symbol=signal.symbol,
                side=signal.direction,
                code="DUPLICATE",
                message=(
                    "this signal already has a ledger row for this broker; no "
                    "second order was sent"
                ),
            )
            return adapter.order_result(client_order_id), None, True

        self._event(
            client_order_id,
            "submission",
            "pending",
            broker=adapter.name,
            symbol=signal.symbol,
            side=signal.direction,
            code="RESERVED",
            message=(
                "idempotency key committed before the risk gate runs and before "
                "the broker is contacted"
            ),
            detail={"mode": self.mode.value, "before_risk_gate": True},
        )

        spec = adapter.instrument(signal.symbol)
        side = _side(signal.direction)
        quote = (quotes or {}).get(adapter.name) or adapter.quote(signal.symbol)

        # --- M2: an unattributable entry is not sent ---------------------------
        #
        # Until now a lifecycle-log outage was recorded and trading continued, by
        # explicit design ("an audit outage must not stop trading"). That reasoning
        # protects a *protective close*, and it is kept for exactly that: this gate
        # sits in the entry path only. A new position that cannot be attributed is
        # refused, because the case where the record is missing is the case where
        # somebody will need it.
        if getattr(self, "_event_error", "") or getattr(self, "_chain_error", ""):
            reason = self._event_error or self._chain_error
            message = (
                "the audit trail is unavailable, so a new entry cannot be recorded "
                f"({reason}); protective closes remain available"
            )
            #: ``authorisation`` is the fixed-vocabulary stage for "this order lacks
            #: what it needs to proceed": an unattributable entry is refused there, not
            #: at a stage the console does not render (an invented stage name made the
            #: refusal itself degrade to a validation error).
            self._reject(reservation, "AUDIT_UNAVAILABLE", message, stage="authorisation")
            raise BrokerRejected(message, code="AUDIT_UNAVAILABLE")



        # Only distances travel between platforms: the entry comes from this
        # broker's own quote, never from the other platform's price.
        risk_distance = abs(float(signal.entry_price) - float(signal.stop_price))
        reward_distance = abs(float(signal.target_price) - float(signal.entry_price))
        sign = side.sign
        entry = quote.entry_price(side)
        stop = spec.normalise_price(entry - sign * risk_distance)
        target = spec.normalise_price(entry + sign * reward_distance)

        rebased = replace(
            signal,
            entry_price=spec.normalise_price(entry),
            stop_price=stop,
            target_price=target,
        )

        if self.tracker is not None:
            # The daily loss limit is only meaningful against a reconciled
            # baseline, so refuse rather than trade with an unknown P&L.
            try:
                self.sync(adapter.name)
            except Exception as exc:
                message = (
                    "the daily P&L baseline could not be reconciled, so the "
                    "daily loss limit cannot be enforced"
                )
                self._reject(
                    reservation,
                    "DAILY_STATE_UNAVAILABLE",
                    message,
                    stage="risk",
                )
                raise RiskLimitBreached(
                    message, codes=("DAILY_STATE_UNAVAILABLE",)
                ) from exc

        try:
            context = self._risk_context(adapter, spec, quote, signal.symbol, rebased)
        except BrokerError as exc:
            # The daily baseline or counter is unavailable: fail closed with a
            # audited rejection instead of trading with an unknown limit.
            self._reject(reservation, exc.code, str(exc))
            raise
        decision = evaluate_signal(rebased, context, self.config)
        if not decision.approved or decision.sizing is None:
            metrics.increment("risk_rejections")
            notify(
                "risk_rejected",
                "The risk gate refused a signal; no order was sent.",
                broker=adapter.name,
                symbol=signal.symbol,
                code=decision.display_code,
            )
            self._reject(
                reservation,
                "RISK_LIMIT",
                "risk gate blocked the trade: " + "; ".join(decision.reasons),
                stage="risk",
            )
            raise RiskLimitBreached(
                "risk gate blocked the trade: " + "; ".join(decision.reasons),
                codes=decision.codes,
            )

        self._event(
            client_order_id,
            "risk",
            "ok",
            broker=adapter.name,
            symbol=spec.symbol,
            side=side.value,
            code="RISK_APPROVED",
            message=(
                f"risk approved {decision.sizing.lots:.2f} lots, worst case "
                f"{decision.planned_loss:.2f} inside a "
                f"{decision.risk_amount:.2f} budget"
            ),
            detail={
                "lots": decision.sizing.lots,
                "risk_amount": decision.risk_amount,
                "planned_loss": decision.planned_loss,
                "checks": dict(decision.checks or {}),
            },
        )

        volume = spec.normalise_volume(decision.sizing.lots)
        if volume <= 0:
            self._reject(
                reservation,
                "POSITION_SIZE",
                f"sized volume {decision.sizing.lots:.4f} is below the "
                f"{adapter.name} minimum of {spec.volume_min}",
                stage="risk",
            )
            raise RiskLimitBreached(
                f"sized volume {decision.sizing.lots:.4f} is below the "
                f"{adapter.name} minimum of {spec.volume_min}",
                codes=("POSITION_SIZE",),
            )

        request = OrderRequest(
            client_order_id=client_order_id,
            signal_id=signal_id,
            symbol=spec.symbol,
            side=side,
            order_type=OrderType.MARKET,
            volume=volume,
            stop_price=stop,
            target_price=target,
            reference_price=spec.normalise_price(entry),
            strategy=signal.strategy,
            comment=(signal.strategy or "autotrader")[:31],
        )

        # --- M1: the executor independently verifies what it is about to send ---
        #
        # Everything the order carries is now known, so the comparison is against the
        # real order rather than a proposal. A live order always needs a token; a demo
        # order needs one when the deployment asks for it, so the demo path rehearses
        # the same contract.
        if self._authorisation_required() or authorisation is not None:
            #: Which account is this order for? The per-account engine knows; the
            #: shared console engine only knows if it was told. An unknown identity is
            #: a refusal, never a wildcard: verifying a token against itself would be
            #: no verification at all.
            executor_account = (authorisation_account or self.account_id or "").strip()
            if not executor_account:
                message = (
                    "this engine does not know which account the order belongs to, so "
                    "it cannot verify an execution authorisation"
                )
                self._reject(reservation, "AUTHORISATION_MALFORMED", message)
                raise BrokerRejected(message, code="AUTHORISATION_MALFORMED")
            verdict = verify_authorisation(
                authorisation,
                AuthorisationExpectation(
                    account_id=executor_account,
                    broker=adapter.name,

                    environment=self.mode.value,
                    instrument=spec.symbol,
                    direction=side.value,
                    volume=float(volume),
                    client_order_id=client_order_id,
                    stop_price=stop,
                    target_price=target,
                    kill_switch_halted=self._halted,
                    permitted=True,
                    audit_available=not self._event_error,
                ),
                config=self.config,
                registry=self._authorisations,
                consume=True,
            )
            if not verdict.ok:
                self._reject(reservation, verdict.code, verdict.message, stage="authorisation")
                raise BrokerRejected(verdict.message, code=verdict.code)
            self._event(
                client_order_id,
                "authorisation",
                "ok",
                broker=adapter.name,
                symbol=spec.symbol,
                side=side.value,
                code="AUTHORISATION_VERIFIED",
                message=verdict.message,
                detail={"authz_id": verdict.authz_id, **dict(verdict.detail or {})},
            )

        try:
            result = adapter.submit_market_order(request)
        except BrokerRejected as exc:
            # A deterministic refusal is safe to retry on a later bar; a
            # connection failure is not, and leaves the reservation open.
            self._reject(reservation, exc.code, str(exc))
            raise
        self.store.update(
            LedgerEntry.from_request(
                request, broker=adapter.name, mode=self.mode.value
            ).with_result(result)
        )
        #: Record the new position in the tracker immediately.  A close that the
        #: broker performs later (stop, target, manual) is detected by comparing a
        #: previous sync with the current book; without this first observation the
        #: position was invisible to reconciliation and its ledger row stayed open
        #: forever.
        if self.tracker is not None and result.accepted:
            try:
                self.sync(adapter.name)
            except Exception as exc:  # pragma: no cover - tracking is follow-up
                logger.warning(
                    "Position tracking failed after a fill",
                    extra={
                        "event": "tracking_failed",
                        "broker": adapter.name,
                        "error": type(exc).__name__,
                    },
                )
        self._event(
            client_order_id,
            "acknowledgement",
            "ok" if result.accepted else "rejected",
            broker=adapter.name,
            symbol=spec.symbol,
            side=side.value,
            code=result.code or result.status.value,
            message=result.message or result.status.value,
            detail={
                "status": result.status.value,
                "broker_order_id": result.broker_order_id,
                "filled_volume": result.filled_volume,
                "average_price": result.average_price,
            },
        )
        if result.is_fill:
            filled = (
                "" if result.average_price is None
                else f" at {result.average_price:g}"
            )
            self._event(
                client_order_id,
                "position",
                "ok",
                broker=adapter.name,
                symbol=spec.symbol,
                side=side.value,
                code="POSITION_OPENED",
                message=f"the broker filled {result.filled_volume:g} lots{filled}",
                detail={
                    "broker_order_id": result.broker_order_id,
                    "filled_volume": result.filled_volume,
                    "average_price": result.average_price,
                    "stop": request.stop_price,
                    "target": request.target_price,
                },
            )
        self._state_for(adapter).trades += 1
        try:
            self.control.record_trade(adapter.name, datetime.now(timezone.utc).date())
        except Exception as exc:
            # The cap cannot be trusted once the counter fails to persist, so
            # trading stops rather than silently exceeding MAX_DAILY_TRADES.
            logger.error(
                "Daily trade counter could not be persisted; halting",
                extra={
                    "event": "trade_counter_unavailable",
                    "reason": type(exc).__name__,
                },
            )
            self.kill_switch("trade counter unavailable")
        metrics.increment("orders_submitted")
        notify(
            "signal_generated",
            "A signal was executed on the demo/paper path.",
            broker=adapter.name,
            symbol=spec.symbol,
            mode=self.mode.value,
            client_order_id=client_order_id,
        )

        logger.info(
            "Order submitted",
            extra={
                "event": "order_submitted",
                "broker": adapter.name,
                "mode": self.mode.value,
                "symbol": spec.symbol,
                "status": result.status.value,
                "client_order_id": client_order_id,
            },
        )
        if not result.accepted:
            raise BrokerRejected(
                result.message or "the broker rejected the order",
                code=result.code or "REJECTED",
            )
        return result, decision, False

    def _reject(
        self,
        reservation: LedgerEntry,
        code: str,
        message: str,
        *,
        stage: str = "submission",
    ) -> None:
        """Close a reservation with a reason instead of leaving it ambiguous."""

        self.store.update(
            replace(
                reservation,
                status="rejected",
                code=code,
                message=message,
                updated_at=datetime.now(timezone.utc),
            )
        )
        self._event(
            reservation.client_order_id,
            stage,
            "rejected",
            broker=reservation.broker,
            symbol=reservation.symbol,
            side=reservation.side,
            code=code,
            message=message,
        )

    # --- closing ------------------------------------------------------
    def _state_for(self, adapter: BrokerAdapter) -> _BrokerState:
        today = datetime.now(timezone.utc).date()
        state = self._state.get(adapter.name)
        if state is None or state.day != today:
            account = adapter.account_info()
            # A restart must not reset the daily count: the cap is read back
            # from the durable control record.  An unreadable counter refuses
            # the submission instead of starting again from zero.
            try:
                persisted = int(self.control.trades_on(adapter.name, today))
            except Exception as exc:
                self._control_error = type(exc).__name__
                raise BrokerRejected(
                    "the persisted daily trade counter could not be read, so "
                    "MAX_DAILY_TRADES cannot be enforced",
                    code=CONTROL_STATE_UNAVAILABLE,
                ) from exc
            state = _BrokerState(
                day=today, baseline=float(account.equity), trades=persisted
            )
            self._state[adapter.name] = state
        return state

    def _risk_context(
        self,
        adapter: BrokerAdapter,
        spec,
        quote: Quote,
        symbol: str,
        signal: TradeSignal | None = None,
    ) -> RiskContext:
        # A connect-time snapshot predates any close or fill, so sizing and the
        # drawdown breaker must read the broker's current balance/equity.
        account = adapter.refresh_account()
        state = self._state_for(adapter)
        starting_balance = max(float(state.baseline), 1e-9)
        realised = 0.0
        week_realised: float | None = None
        peak_equity: float | None = None
        consecutive: int | None = None
        if self.tracker is not None:
            daily = self.tracker.daily(adapter.name)
            if daily is not None:
                # Realised P&L is the broker's own balance movement, and the
                # baseline is the balance at the day's first reconciliation.
                starting_balance = max(float(daily["opening_balance"]), 1e-9)
                realised = float(daily["realised_pnl"])
                peak_equity = float(daily["peak_equity"] or 0.0) or None
            week = self.tracker.week_to_date(adapter.name)
            if week is not None:
                week_realised = float(week["realised_pnl"])
                week_peak = float(week["peak_equity"] or 0.0)
                if week_peak > 0:
                    peak_equity = max(peak_equity or 0.0, week_peak)
            consecutive = self.tracker.consecutive_losses(adapter.name)
        elif self._realised_pnl is not None:
            realised = float(self._realised_pnl(adapter.name))

        positions = adapter.positions()
        month_realised: float | None = None
        if self.tracker is not None:
            month = self.tracker.month_to_date(adapter.name)
            if month is not None:
                month_realised = float(month["realised_pnl"])

        session_ok: bool | None = None
        session_reason = ""
        try:
            from app.runtime_config.service import runtime

            session_ok, session_reason = runtime.session_ok()
        except Exception:  # pragma: no cover - defaults keep the previous behaviour
            session_ok = None

        symbol_open = sum(1 for position in positions if position.symbol == symbol)
        quote_time = quote.time
        if quote_time.tzinfo is None:  # pragma: no cover - defensive
            quote_time = quote_time.replace(tzinfo=timezone.utc)
        quote_age = max(
            0.0,
            (datetime.now(timezone.utc) - quote_time).total_seconds() / 60.0,
        )
        slippage: float | None = None
        if signal is not None:
            try:
                side = _side(signal.direction)
                slippage = abs(
                    float(quote.entry_price(side)) - float(signal.entry_price)
                ) / float(spec.pip_size)
            except BrokerError:  # pragma: no cover - malformed direction
                slippage = None
        return RiskContext(
            equity=float(account.equity),
            starting_balance=starting_balance,
            open_positions=len(positions),
            open_risk_amount=self._open_risk(adapter),
            day_realized_pnl=realised,
            trades_today=state.trades,
            symbol_has_open_position=bool(adapter.positions_for(symbol)),
            spread_pips=quote.spread_pips(spec),
            week_realized_pnl=week_realised,
            month_realized_pnl=month_realised,
            peak_equity=peak_equity,
            consecutive_losses=consecutive,
            quote_age_minutes=quote_age,
            open_symbols=tuple(position.symbol for position in positions),
            symbol_open_count=symbol_open,
            session_ok=session_ok,
            session_reason=session_reason,
            margin_available=account.margin_available,
            margin_used=account.margin_used,
            leverage=(
                float(account.leverage) if getattr(account, "leverage", 0.0) else None
            ),
            estimated_slippage_pips=slippage,
        )

    def _open_risk(self, adapter: BrokerAdapter) -> float:
        """Open risk in account currency, per broker account.

        Uses pip value rather than notional so the figure is comparable with
        the per-trade budget the sizing layer produces.
        """

        total = 0.0
        for position in adapter.positions():
            risk_distance = position.risk_distance
            if not risk_distance:
                continue
            try:
                spec = adapter.instrument(position.symbol)
            except BrokerError:  # pragma: no cover - unknown instrument
                continue
            risk_pips = risk_distance / spec.pip_size
            total += (
                risk_pips
                * pip_value_per_lot(position.symbol, self.config)
                * float(position.volume)
            )
        return round(total, 4)

    # --- management ---------------------------------------------------
    def manage(
        self,
        broker: str,
        rules: ManagementRules | None = None,
        *,
        now: datetime | None = None,
    ) -> list[ManagementAction]:
        """Break-even, trail, take partial profit and time out positions.

        Management stays available while the kill switch is engaged, because
        protecting or closing an open position reduces risk.
        """

        adapter = self.adapters.get(broker)
        if adapter is None or not adapter.is_connected:
            raise BrokerConnectionError(f"{broker} is not connected")
        rules = rules or ManagementRules()
        moment = now or datetime.now(timezone.utc)
        actions: list[ManagementAction] = []

        for position in adapter.positions():
            spec = adapter.instrument(position.symbol)
            if not position.protected:
                actions.append(
                    ManagementAction(
                        broker=broker,
                        position_id=position.position_id,
                        action="UNPROTECTED",
                        detail="the broker holds no stop loss for this position",
                    )
                )
                continue

            risk = position.risk_distance or 0.0
            if risk <= 0:  # pragma: no cover - protected implies a stop
                continue

            quote = adapter.quote(position.symbol)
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
                            broker,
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
                            broker,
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
                            broker,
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
                            broker,
                            position.position_id,
                            "TIME_EXIT",
                            f"held for {held.total_seconds() / 3600.0:.1f}h",
                            result,
                        )
                    )

        if self.tracker is not None and any(
            action.action in ("PARTIAL_PROFIT", "TIME_EXIT")
            and action.result is not None
            and action.result.accepted
            for action in actions
        ):
            # A realised close moves the balance, so refresh the day's figure
            # before the next signal is measured against the loss limit.
            self.sync(broker)

        for action in actions:
            if action.result is None:
                continue
            self._event(
                self._client_id_for_position(broker, action.position_id),
                "modification" if action.action != "UNPROTECTED" else "risk",
                "ok" if action.result.accepted else "rejected",
                broker=broker,
                code=action.action,
                message=action.detail,
                detail={
                    "position_id": action.position_id,
                    "accepted": action.result.accepted,
                    "price": action.result.average_price,
                    "volume": action.result.filled_volume,
                },
            )

        return actions

    # --- risk preview --------------------------------------------------
    def risk_preview(
        self, signal: TradeSignal, *, broker: str | None = None
    ) -> RiskDecision:
        """Evaluate the risk gate **without sending anything**.

        This is the same rebase-and-evaluate the submission path performs, so a
        caller can refuse a plan before the broker is contacted (for example a
        manual ticket whose sized volume is larger than the operator intended).
        """

        names = [broker] if broker else sorted(self.adapters)
        adapter = self.adapters.get(names[0]) if names else None
        if adapter is None or not adapter.is_connected:
            raise BrokerConnectionError("no connected broker to size against")

        spec = adapter.instrument(signal.symbol)
        side = _side(signal.direction)
        quote = adapter.quote(signal.symbol)
        risk_distance = abs(float(signal.entry_price) - float(signal.stop_price))
        reward_distance = abs(float(signal.target_price) - float(signal.entry_price))
        sign = side.sign
        entry = quote.entry_price(side)
        rebased = replace(
            signal,
            entry_price=spec.normalise_price(entry),
            stop_price=spec.normalise_price(entry - sign * risk_distance),
            target_price=spec.normalise_price(entry + sign * reward_distance),
        )
        context = self._risk_context(adapter, spec, quote, signal.symbol, rebased)
        return evaluate_signal(rebased, context, self.config)

    def _realised_costs(
        self, adapter: BrokerAdapter, position_id: str
    ) -> dict[str, float | None]:
        """Sum the broker's own realised numbers for a closed position.

        ``None`` for anything the broker did not report. Reading the history must
        never fail a close that already happened at the broker, so a failure here
        degrades to "unknown" rather than raising.
        """

        totals: dict[str, list[float]] = {"profit": [], "commission": [], "swap": []}
        try:
            records = adapter.trade_history(days=2)
        except Exception as exc:  # pragma: no cover - broker history unavailable
            logger.warning(
                "Realised costs could not be read after a close",
                extra={
                    "event": "realised_costs_unavailable",
                    "broker": adapter.name,
                    "reason": type(exc).__name__,
                },
            )
            return {"profit": None, "commission": None, "swap": None}
        matching = [
            record for record in records if str(record.position_id) == str(position_id)
        ]
        # A broker that reports both the entry and the exit leg already includes
        # the round-trip commission in the closing leg, so summing both would
        # double count. Prefer the closing legs; fall back to every matching
        # deal only when the broker marks none (an older MT5 deal, say).
        closing = [record for record in matching if record.closed]
        selected = closing or matching
        for record in selected:
            for key in totals:
                value = getattr(record, key, None)
                if value is not None:
                    totals[key].append(float(value))
        return {
            key: (round(sum(values), 2) if values else None)
            for key, values in totals.items()
        }

    def close_position(
        self, broker: str, position_id: str, volume: float | None = None
    ) -> OrderResult:
        """Close a position and mark its reservation closed when it is flat."""

        adapter = self.adapters.get(broker)
        if adapter is None or not adapter.is_connected:
            raise BrokerConnectionError(f"{broker} is not connected")
        client_order_id = self._client_id_for_position(broker, position_id)
        result = adapter.close_position(position_id, volume)
        costs: dict[str, float | None] = {
            "profit": None,
            "commission": None,
            "swap": None,
        }
        if result.accepted:
            costs = self._realised_costs(adapter, position_id)
        if volume is None and result.accepted:
            for entry in self.store.open_entries(broker):
                # cTrader reports a different id for the order and the position,
                # so both are checked before the row is marked closed.
                if position_id in (
                    entry.broker_order_id,
                    entry_position_id(entry),
                ):
                    self.store.update(
                        replace(
                            entry,
                            status="closed",
                            # Realised money is written only when the broker
                            # reported it; NULL means "not reported", which is
                            # not the same as a zero.
                            profit=costs["profit"],
                            commission=costs["commission"],
                            swap=costs["swap"],
                            updated_at=datetime.now(timezone.utc),
                        )
                    )
                    break
            if self.tracker is not None:
                try:
                    self.tracker.record_close(
                        broker, position_id, result.average_price
                    )
                except Exception:  # pragma: no cover - audit only
                    logger.warning(
                        "Could not record the exit for auditing",
                        extra={"event": "tracked_exit_failed", "broker": broker},
                    )
        self._event(
            client_order_id,
            "closure",
            "ok" if result.accepted else "rejected",
            broker=broker,
            code=result.code or result.status.value,
            message=result.message or result.status.value,
            detail={
                "position_id": position_id,
                "volume": result.filled_volume,
                "price": result.average_price,
                "partial": volume is not None,
                "profit": costs["profit"],
                "commission": costs["commission"],
                "swap": costs["swap"],
            },
        )
        return result

    def sync(self, broker: str) -> SyncResult:
        """Reconcile the broker's positions into the position tracker.

        This is the only write path for realised P&L, so calling it after a
        close and before every signal is what keeps the daily loss limit a
        broker fact rather than a provider's number.
        """

        adapter = self.adapters.get(broker)
        if adapter is None or not adapter.is_connected:
            raise BrokerConnectionError(f"{broker} is not connected")
        if self.tracker is None:
            raise BrokerNotConfigured("no position tracker is configured")
        # The cached snapshot predates any close, so refresh the balance before
        # deriving the day's realised P&L from it.
        account = adapter.refresh_account()
        return self.tracker.sync(
            broker,
            adapter.positions(),
            account,
            environment=adapter.environment.value,
        )

    def reconcile(
        self,
        broker: str,
        local_positions: Sequence[Position] | None = None,
    ) -> ReconciliationReport:
        """Compare the broker's live positions with the local ledger."""

        adapter = self.adapters.get(broker)
        if adapter is None or not adapter.is_connected:
            raise BrokerConnectionError(f"{broker} is not connected")

        sync_result = self.sync(broker) if self.tracker is not None else None
        broker_positions = {item.position_id: item for item in adapter.positions()}
        tracked = (
            [entry for entry in self.store.open_entries(broker)]
            if local_positions is None
            else [
                LedgerEntry(
                    client_order_id=item.position_id,
                    broker=broker,
                    symbol=item.symbol,
                    status="submitted",
                    broker_order_id=item.position_id,
                    volume=float(item.volume),
                )
                for item in local_positions
            ]
        )
        # --- close ledger rows the broker has already closed -------------------
        #
        # ``sync()`` is the authority for what disappeared from the broker: it
        # remembers the positions it saw on the previous pass.  Without this, an
        # order the broker closed (a stop, a target or a manual close) stayed
        # "submitted" in the ledger forever and every poll reported it as a
        # ``reconcile_mismatch``.  Only positions that the tracker has already
        # declared closed are touched, so a reservation whose outcome is still
        # unknown is never silently written off.
        if sync_result is not None:
            closed_now = {item.position_id: item for item in sync_result.closed}
            remaining: list[LedgerEntry] = []
            for entry in tracked:
                position_id = str(
                    entry_position_id(entry) or entry.broker_order_id or ""
                )
                if entry.status == "reserved":
                    #: The broker may never have received it; only the submission
                    #: path knows what that ambiguity means.
                    remaining.append(entry)
                    continue
                if not position_id or position_id in broker_positions:
                    remaining.append(entry)
                    continue
                closed = closed_now.get(position_id)
                self.store.update(
                    replace(
                        entry,
                        status="closed",
                        # A per-position figure is audit only; NULL means the
                        # broker did not report one, never zero.
                        profit=None if closed is None else closed.realised_pnl,
                        updated_at=datetime.now(timezone.utc),
                    )
                )
                self._event(
                    entry.client_order_id,
                    "reconciliation",
                    "ok",
                    broker=broker,
                    symbol=entry.symbol,
                    code="POSITION_CLOSED",
                    message=(
                        "the broker position is gone; the ledger row was closed "
                        "from reconciliation"
                    ),
                    detail={"position_id": position_id},
                )
            tracked = remaining

        local_ids: set[str] = set()
        for entry in tracked:
            if entry.broker_order_id:
                local_ids.add(entry.broker_order_id)
            recorded = entry_position_id(entry)
            if recorded:
                local_ids.add(recorded)

        matched = tuple(
            sorted(item for item in broker_positions if item in local_ids)
        )
        broker_only = tuple(
            sorted(item for item in broker_positions if item not in local_ids)
        )
        local_only = tuple(
            sorted(
                entry.client_order_id
                for entry in tracked
                if (entry.broker_order_id or entry_position_id(entry))
                and entry.broker_order_id not in broker_positions
                and entry_position_id(entry) not in broker_positions
            )
        )
        unprotected = tuple(
            sorted(
                item.position_id
                for item in broker_positions.values()
                if not item.protected
            )
        )
        report = ReconciliationReport(
            broker=broker,
            matched=matched,
            broker_only=broker_only,
            local_only=local_only,
            unprotected=unprotected,
            daily=None if sync_result is None else sync_result.to_dict(),
        )
        # Only a *new* mismatch is worth an audit event: the panel reconciles on
        # demand, and re-appending the same finding on every poll would bury the
        # real history in noise.
        fingerprint = (tuple(broker_only), tuple(local_only), tuple(unprotected))
        if fingerprint != self._reconcile_seen.get(broker):
            self._reconcile_seen[broker] = fingerprint
            for client_order_id in local_only:
                self._event(
                    client_order_id,
                    "reconciliation",
                    "uncertain",
                    broker=broker,
                    code="BROKER_POSITION_MISSING",
                    message=(
                        "the ledger holds this order open but the broker has no "
                        "matching position"
                    ),
                )
            for position_id in broker_only:
                self._event(
                    f"position:{broker}:{position_id}",
                    "reconciliation",
                    "uncertain",
                    broker=broker,
                    code="UNTRACKED_BROKER_POSITION",
                    message=(
                        "the broker holds a position the ledger never reserved"
                    ),
                    detail={"position_id": position_id},
                )
            for position_id in unprotected:
                self._event(
                    f"position:{broker}:{position_id}",
                    "reconciliation",
                    "rejected",
                    broker=broker,
                    code="UNPROTECTED_POSITION",
                    message="the broker position carries no stop loss",
                    detail={"position_id": position_id},
                )
        if not report.clean:
            logger.warning(
                "Broker and local state disagree",
                extra={
                    "event": "reconcile_mismatch",
                    "broker": broker,
                    "broker_only": len(broker_only),
                    "local_only": len(local_only),
                },
            )
        return report
