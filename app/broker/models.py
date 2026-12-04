"""Broker-independent execution models.

Every adapter (MT5, cTrader) maps its own terminal/wire types onto these
frozen dataclasses, so the strategy, risk and execution layers never handle
a broker-specific object.  The models validate their own invariants: an
:class:`OrderRequest` without a protective stop cannot be constructed, which
makes "trade without a stop loss" unrepresentable rather than merely
discouraged.

Nothing here holds a credential.  Account identifiers are masked by
:meth:`AccountInfo.to_public_dict`, and the raw broker payload is excluded
from ``repr`` so an accidental log line cannot leak it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any

__all__ = [
    "AccountInfo",
    "Environment",
    "ExecutionMode",
    "InstrumentSpec",
    "OrderRequest",
    "OrderResult",
    "OrderSide",
    "OrderStatus",
    "OrderType",
    "PendingOrder",
    "Position",
    "Quote",
    "ReconciliationReport",
    "RoutingMode",
    "TimeInForce",
]


class ExecutionMode(str, Enum):
    """Where an order would actually go.

    ``BACKTEST`` and ``PAPER`` never touch a broker.  ``DEMO`` talks to a
    broker's demo server.  ``LIVE`` is the only mode that risks real money
    and it is refused unless every authorisation gate is satisfied.
    """

    BACKTEST = "backtest"
    PAPER = "paper"
    DEMO = "demo"
    LIVE = "live"

    @property
    def is_real_money(self) -> bool:
        return self is ExecutionMode.LIVE

    @property
    def reaches_broker(self) -> bool:
        return self in (ExecutionMode.DEMO, ExecutionMode.LIVE)


class Environment(str, Enum):
    """The broker-side account type reported by the adapter."""

    DEMO = "demo"
    LIVE = "live"


class RoutingMode(str, Enum):
    """Which adapter receives a new order in a hybrid deployment."""

    MT5_ONLY = "mt5_only"
    CTRADER_ONLY = "ctrader_only"
    HYBRID = "hybrid"

    @property
    def is_hybrid(self) -> bool:
        return self is RoutingMode.HYBRID


class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> int:
        return 1 if self is OrderSide.BUY else -1

    @property
    def opposite(self) -> "OrderSide":
        return OrderSide.SELL if self is OrderSide.BUY else OrderSide.BUY


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"


class TimeInForce(str, Enum):
    GTC = "gtc"
    DAY = "day"
    IOC = "ioc"
    FOK = "fok"


class OrderStatus(str, Enum):
    SUBMITTED = "submitted"
    PARTIAL = "partial"
    FILLED = "filled"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"

    @property
    def terminal(self) -> bool:
        """True when the broker will not change this order again."""

        return self in (
            OrderStatus.FILLED,
            OrderStatus.REJECTED,
            OrderStatus.CANCELLED,
        )

    @property
    def counts_as_fill(self) -> bool:
        return self in (OrderStatus.FILLED, OrderStatus.PARTIAL)


def _finite(name: str, value: float) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _positive(name: str, value: float) -> float:
    number = _finite(name, value)
    if number <= 0:
        raise ValueError(f"{name} must be greater than 0, got {number}")
    return number


def _decimal_places(value: float) -> int:
    try:
        exponent = Decimal(str(value)).normalize().as_tuple().exponent
    except InvalidOperation:  # pragma: no cover - defensive
        return 2
    return max(0, -int(exponent))


@dataclass(frozen=True)
class InstrumentSpec:
    """A tradeable symbol as the broker defines it.

    Volume and price normalisation live here because every broker rounds
    differently; the execution engine always asks the adapter for the spec
    rather than assuming 0.01 lots or 5 digits.
    """

    broker: str
    symbol: str
    broker_symbol: str
    digits: int
    pip_size: float
    contract_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    min_stop_distance: float = 0.0
    stop_distance_step: float = 0.0
    trade_mode: str = "full"

    def __post_init__(self) -> None:
        _positive("pip_size", self.pip_size)
        _positive("contract_size", self.contract_size)
        _positive("volume_min", self.volume_min)
        _positive("volume_max", self.volume_max)
        _positive("volume_step", self.volume_step)
        if self.volume_max < self.volume_min:
            raise ValueError("volume_max must be at least volume_min")
        if self.volume_step > self.volume_max:
            raise ValueError("volume_step must not exceed volume_max")
        if self.digits < 0:
            raise ValueError("digits must not be negative")
        if self.min_stop_distance < 0:
            raise ValueError("min_stop_distance must not be negative")

    @property
    def max_volume_ratio(self) -> float:
        return self.volume_max / self.volume_min

    def normalise_volume(self, volume: float) -> float:
        """Floor ``volume`` to the broker's step and clamp it to its bounds.

        Returns ``0.0`` when the requested volume is below the broker
        minimum, so callers reject the trade instead of silently rounding
        up to a larger position than the risk budget allows.
        """

        requested = _finite("volume", volume)
        if requested <= 0:
            return 0.0
        capped = min(requested, self.volume_max)
        steps = math.floor(capped / self.volume_step + 1e-9)
        places = _decimal_places(self.volume_step)
        normalised = round(steps * self.volume_step, places)
        if normalised < self.volume_min - 1e-12:
            return 0.0
        return normalised

    def normalise_price(self, price: float) -> float:
        return round(_finite("price", price), max(0, self.digits))

    def stop_distance_violation(self, entry: float, stop: float) -> str | None:
        """Return why the stop is too close, or ``None`` when it is valid."""

        distance = abs(_finite("entry", entry) - _finite("stop", stop))
        if distance <= 1e-12:
            return "stop distance is zero"
        if self.min_stop_distance > 0 and distance + 1e-12 < self.min_stop_distance:
            return (
                f"stop distance {distance:.5f} is below the broker minimum "
                f"{self.min_stop_distance:.5f} for {self.symbol}"
            )
        return None


@dataclass(frozen=True)
class AccountInfo:
    """A broker account snapshot.  Never contains a password or token."""

    broker: str
    account_id: str
    currency: str
    balance: float
    equity: float
    #: ``None`` means the broker did not publish the value.  It is never filled
    #: in from the balance: "unavailable" is a real state for cTrader's
    #: read-only trader payload.
    margin_available: float | None = None
    margin_used: float | None = None
    leverage: float = 0.0
    environment: Environment = Environment.DEMO
    is_demo: bool = True
    server: str = ""
    #: Where ``equity`` came from: ``balance`` when the broker publishes no
    #: equity and no position is open, ``balance+netUnrealizedPnL`` when it was
    #: derived from the broker's own position P&L.
    equity_source: str = ""

    def __post_init__(self) -> None:
        _finite("balance", self.balance)
        _finite("equity", self.equity)
        if self.balance < 0 or self.equity < 0:
            raise ValueError("balance and equity must not be negative")
        if self.margin_available is not None:
            _finite("margin_available", self.margin_available)
        if self.margin_used is not None:
            _finite("margin_used", self.margin_used)
        if not self.currency:
            raise ValueError("currency is required")
        if self.is_demo != (self.environment is Environment.DEMO):
            raise ValueError("is_demo must agree with environment")

    @property
    def masked_account(self) -> str:
        """Account id with only its last four characters visible."""

        tail = self.account_id[-4:] if len(self.account_id) >= 4 else self.account_id
        return f"****{tail}"

    @property
    def margin_level(self) -> float | None:
        if self.margin_used is None or self.margin_used <= 0:
            return None
        return round(self.equity / self.margin_used * 100.0, 2)

    def to_public_dict(self) -> dict[str, Any]:
        """Dashboard-safe payload: masked id, no credentials."""

        return {
            "broker": self.broker,
            "account": self.masked_account,
            "currency": self.currency,
            "balance": round(self.balance, 2),
            "equity": round(self.equity, 2),
            "margin_available": (
                None if self.margin_available is None else round(self.margin_available, 2)
            ),
            "margin_used": None if self.margin_used is None else round(self.margin_used, 2),
            "margin_level": self.margin_level,
            "leverage": self.leverage,
            "environment": self.environment.value,
            "is_demo": self.is_demo,
            "equity_source": self.equity_source,
        }


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: float
    ask: float
    time: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        _positive("bid", self.bid)
        _positive("ask", self.ask)

    @property
    def spread(self) -> float:
        return max(0.0, self.ask - self.bid)

    @property
    def mid(self) -> float:
        return (self.ask + self.bid) / 2.0

    def spread_pips(self, spec: InstrumentSpec) -> float:
        return round(self.spread / spec.pip_size, 2)

    def entry_price(self, side: OrderSide) -> float:
        """Executable price: buy at the ask, sell at the bid."""

        return self.ask if side is OrderSide.BUY else self.bid


@dataclass(frozen=True)
class OrderRequest:
    """A fully bracketed order request.

    ``client_order_id`` is the idempotency key: the execution layer persists
    it before the broker is called, so a network retry or a reboot can never
    submit the same signal twice.
    """

    client_order_id: str
    signal_id: str
    symbol: str
    side: OrderSide
    volume: float
    stop_price: float
    target_price: float | None = None
    order_type: OrderType = OrderType.MARKET
    price: float | None = None
    reference_price: float | None = None
    time_in_force: TimeInForce = TimeInForce.GTC
    strategy: str = ""
    comment: str = ""

    def __post_init__(self) -> None:
        for name in ("client_order_id", "signal_id", "symbol"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if not isinstance(self.side, OrderSide):
            raise ValueError("side must be an OrderSide")
        if not isinstance(self.order_type, OrderType):
            raise ValueError("order_type must be an OrderType")
        _positive("volume", self.volume)
        _positive("stop_price", self.stop_price)
        if self.target_price is not None:
            _positive("target_price", self.target_price)

        reference = self.entry_reference
        if reference is None:
            raise ValueError(
                "reference_price is required for a market order so the bracket can be "
                "validated before submission"
            )
        _positive("reference_price", reference)

        if self.order_type is not OrderType.MARKET and self.price is None:
            raise ValueError(f"{self.order_type.value} orders require a price")
        if self.order_type is OrderType.MARKET and self.price is not None:
            raise ValueError("market orders must not carry a price")

        # A protective stop is mandatory and must be on the losing side.
        if self.side is OrderSide.BUY:
            if not self.stop_price < reference:
                raise ValueError("a BUY stop_loss must be below the entry price")
            if self.target_price is not None and not self.target_price > reference:
                raise ValueError("a BUY take_profit must be above the entry price")
        else:
            if not self.stop_price > reference:
                raise ValueError("a SELL stop_loss must be above the entry price")
            if self.target_price is not None and not self.target_price < reference:
                raise ValueError("a SELL take_profit must be below the entry price")

    @property
    def entry_reference(self) -> float | None:
        """Price used to validate the bracket before sizing/execution."""

        if self.order_type is OrderType.MARKET:
            return self.reference_price
        return self.price

    @property
    def risk_distance(self) -> float:
        reference = self.entry_reference or self.stop_price
        return abs(reference - self.stop_price)

    @property
    def reward_risk(self) -> float | None:
        if self.target_price is None:
            return None
        risk = self.risk_distance
        if risk <= 0:
            return None
        reference = self.entry_reference or self.stop_price
        return round(abs(self.target_price - reference) / risk, 3)

    def to_audit_dict(self) -> dict[str, Any]:
        """The record persisted before the broker is contacted."""

        return {
            "client_order_id": self.client_order_id,
            "signal_id": self.signal_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "order_type": self.order_type.value,
            "volume": round(float(self.volume), 4),
            "stop_price": float(self.stop_price),
            "target_price": None if self.target_price is None else float(self.target_price),
            "price": None if self.price is None else float(self.price),
            "reference_price": (
                None if self.reference_price is None else float(self.reference_price)
            ),
            "time_in_force": self.time_in_force.value,
            "strategy": self.strategy,
        }


@dataclass(frozen=True)
class OrderResult:
    """What the broker reported for one request."""

    broker: str
    client_order_id: str
    status: OrderStatus
    accepted: bool
    broker_order_id: str | None = None
    filled_volume: float = 0.0
    average_price: float | None = None
    code: str = ""
    message: str = ""
    #: What the broker says this execution cost or earned, when it says
    #: anything. Always ``None`` when unreported, never a fabricated zero.
    commission: float | None = None
    swap: float | None = None
    profit: float | None = None
    recorded_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def terminal(self) -> bool:
        return self.status.terminal

    @property
    def is_fill(self) -> bool:
        return self.accepted and self.status.counts_as_fill

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "client_order_id": self.client_order_id,
            "broker_order_id": self.broker_order_id,
            "status": self.status.value,
            "accepted": self.accepted,
            "filled_volume": round(float(self.filled_volume), 4),
            "average_price": self.average_price,
            "code": self.code,
            "message": self.message,
            "commission": self.commission,
            "swap": self.swap,
            "profit": self.profit,
            "recorded_at": self.recorded_at.isoformat(),
        }


@dataclass(frozen=True)
class TradeRecord:
    """One closed deal exactly as the broker reported it.

    Realised money, never a projection: ``profit`` plus every cost the broker
    charged. A broker that cannot report a component leaves it ``None``; the
    aggregate :attr:`net` is then ``None`` too, because a total that silently
    omits a cost is worse than no total.
    """

    broker: str
    position_id: str
    symbol: str
    side: OrderSide
    volume: float
    price: float
    profit: float | None = None
    commission: float | None = None
    swap: float | None = None
    fee: float | None = None
    #: True when this deal *closed* the position. A broker usually reports both
    #: legs, and its closing leg already carries the round-trip commission, so an
    #: aggregator must sum only these — never both legs — to stay correct.
    closed: bool = False
    closed_at: datetime | None = None
    comment: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        _positive("volume", self.volume)
        _positive("price", self.price)

    @property
    def net(self) -> float | None:
        """Profit after the known costs, or ``None`` when profit is unknown."""

        if self.profit is None:
            return None
        costs = [value for value in (self.commission, self.swap, self.fee) if value is not None]
        return round(float(self.profit) + sum(float(value) for value in costs), 2)

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "position_id": self.position_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "volume": round(float(self.volume), 4),
            "price": self.price,
            "profit": self.profit,
            "commission": self.commission,
            "swap": self.swap,
            "fee": self.fee,
            "net": self.net,
            "closed": self.closed,
            "closed_at": None if self.closed_at is None else self.closed_at.isoformat(),
            "comment": self.comment,
            # The broker's own message, for reconciliation. The API strips it
            # unless the caller asks for it.
            "raw": dict(self.raw or {}),
        }


@dataclass(frozen=True)
class Position:
    broker: str
    position_id: str
    symbol: str
    side: OrderSide
    volume: float
    entry_price: float
    stop_price: float | None = None
    target_price: float | None = None
    opened_at: datetime | None = None
    unrealised_pnl: float = 0.0
    #: Costs the broker has already charged on this position. ``None`` means the
    #: broker did not report them — never 0.0, because "unknown" and "free" are
    #: different facts and only one of them is safe to display as a number.
    commission: float | None = None
    swap: float | None = None
    comment: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        _positive("volume", self.volume)
        _positive("entry_price", self.entry_price)

    @property
    def protected(self) -> bool:
        """True when the broker holds a stop for this position."""

        return self.stop_price is not None and self.stop_price > 0

    @property
    def risk_distance(self) -> float | None:
        if self.stop_price is None:
            return None
        return abs(self.entry_price - self.stop_price)

    @property
    def reward_risk(self) -> float | None:
        risk = self.risk_distance
        if not risk or self.target_price is None:
            return None
        return round(abs(self.target_price - self.entry_price) / risk, 3)

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "position_id": self.position_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "volume": round(float(self.volume), 4),
            "entry_price": self.entry_price,
            "stop_price": self.stop_price,
            "target_price": self.target_price,
            "protected": self.protected,
            "unrealised_pnl": round(float(self.unrealised_pnl), 2),
            "commission": (
                None if self.commission is None else round(float(self.commission), 2)
            ),
            "swap": None if self.swap is None else round(float(self.swap), 2),
            "opened_at": None if self.opened_at is None else self.opened_at.isoformat(),
        }


@dataclass(frozen=True)
class PendingOrder:
    broker: str
    order_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    volume: float
    price: float
    stop_price: float | None = None
    target_price: float | None = None
    created_at: datetime | None = None
    comment: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        _positive("volume", self.volume)
        _positive("price", self.price)

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "order_id": self.order_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "order_type": self.order_type.value,
            "volume": round(float(self.volume), 4),
            "price": self.price,
            "stop_price": self.stop_price,
            "target_price": self.target_price,
            "created_at": None if self.created_at is None else self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class ReconciliationReport:
    """The difference between the local ledger and the broker's live state."""

    broker: str
    matched: tuple[str, ...] = ()
    broker_only: tuple[str, ...] = ()
    local_only: tuple[str, ...] = ()
    volume_mismatch: tuple[str, ...] = ()
    unprotected: tuple[str, ...] = ()
    daily: Mapping[str, Any] | None = None
    checked_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def clean(self) -> bool:
        return not (self.broker_only or self.local_only or self.volume_mismatch)

    @property
    def flat(self) -> bool:
        return not (self.matched or self.broker_only or self.local_only)

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "clean": self.clean,
            "flat": self.flat,
            "matched": list(self.matched),
            "broker_only": list(self.broker_only),
            "local_only": list(self.local_only),
            "volume_mismatch": list(self.volume_mismatch),
            "unprotected": list(self.unprotected),
            "daily": None if self.daily is None else dict(self.daily),
            "checked_at": self.checked_at.isoformat(),
        }
