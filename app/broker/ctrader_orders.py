"""cTrader Open API execution messages (orders, stops, closes).

This module is deliberately separate from the read-only trendbar
implementation in :mod:`app.broker.ctrader_transport`: that transport can
only send market-data requests, and it must stay that way.  Here we encode
the documented execution messages and parse the execution events.

Payload type numbers come from the cTrader Open API ``.proto`` definitions.
Writing an order needs a **separate Spotware approval for the orders scope**
in addition to the application approval, and the adapter still refuses unless
that approval is recorded.

Volumes are encoded in units of 0.01 lots, as the protocol requires, so a
``0.10`` lot order is sent as ``10``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.broker.ctrader_protocol import CTraderProtocolError
from app.broker.models import (
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    TimeInForce,
)

__all__ = [
    "CTRADER_EXECUTION_REQUEST_TYPES",
    "decode_execution_event",
    "encode_amend_stop_take_profit",
    "encode_cancel_order",
    "encode_close_position",
    "encode_new_order",
    "lots_to_volume_units",
    "volume_units_to_lots",
]

# ProtoOAPayloadType values used by execution.
NEW_ORDER_REQ = 2106
CANCEL_ORDER_REQ = 2108
AMEND_ORDER_REQ = 2109
AMEND_POSITION_SLTP_REQ = 2110
CLOSE_POSITION_REQ = 2111
EXECUTION_EVENT = 2126

#: The only payload types this module can produce.  Funding, deposits and
#: withdrawals are absent, exactly as in the read-only transport.
CTRADER_EXECUTION_REQUEST_TYPES = frozenset(
    {
        NEW_ORDER_REQ,
        CANCEL_ORDER_REQ,
        AMEND_ORDER_REQ,
        AMEND_POSITION_SLTP_REQ,
        CLOSE_POSITION_REQ,
    }
)

# ProtoOAOrderType
_ORDER_TYPES = {
    OrderType.MARKET: "MARKET",
    OrderType.LIMIT: "LIMIT",
    OrderType.STOP: "STOP",
}

_TIME_IN_FORCE = {
    TimeInForce.GTC: "GTC",
    TimeInForce.DAY: "DAY",
    TimeInForce.IOC: "IOC",
    TimeInForce.FOK: "FOK",
}

# ProtoOAExecutionType (execution report enum names)
_EXECUTION_STATUS = {
    "ORDER_ACCEPTED": OrderStatus.SUBMITTED,
    "ORDER_FILLED": OrderStatus.FILLED,
    "ORDER_PARTIAL_FILL": OrderStatus.PARTIAL,
    "ORDER_REPLACED": OrderStatus.SUBMITTED,
    "ORDER_REJECTED": OrderStatus.REJECTED,
    "ORDER_CANCELLED": OrderStatus.CANCELLED,
    "ORDER_EXPIRED": OrderStatus.CANCELLED,
    "ORDER_DELETED": OrderStatus.CANCELLED,
}


def lots_to_volume_units(lots: float) -> int:
    """Lots to protocol volume units (0.01 lot = 1 unit)."""

    units = int(round(float(lots) * 100.0))
    if units <= 0:
        raise ValueError("volume must be greater than 0 lots")
    return units


def volume_units_to_lots(units: Any) -> float:
    try:
        value = int(units)
    except (TypeError, ValueError) as exc:
        raise CTraderProtocolError("execution volume is not an integer") from exc
    if value < 0:
        raise CTraderProtocolError("execution volume must not be negative")
    return round(value / 100.0, 2)


def encode_new_order(
    request: OrderRequest,
    *,
    account_id: int,
    symbol_id: int,
) -> dict[str, Any]:
    """Build a ``ProtoOANewOrderReq`` payload.

    The protective stop is included in the same message as the entry, so the
    position cannot exist without a stop even for the moment between two
    calls.
    """

    payload: dict[str, Any] = {
        "ctidTraderAccountId": int(account_id),
        "symbolId": int(symbol_id),
        "orderType": _ORDER_TYPES[request.order_type],
        "tradeSide": "BUY" if request.side is OrderSide.BUY else "SELL",
        "volume": lots_to_volume_units(request.volume),
        "stopLoss": float(request.stop_price),
        "comment": (request.comment or request.strategy or "autotrader")[:120],
        "clientOrderId": request.client_order_id,
        "timeInForce": _TIME_IN_FORCE[request.time_in_force],
    }
    if request.target_price is not None:
        payload["takeProfit"] = float(request.target_price)
    if request.order_type is OrderType.MARKET:
        payload["orderType"] = "MARKET"
    else:
        if request.price is None:  # pragma: no cover - OrderRequest forbids it
            raise CTraderProtocolError("a pending order needs a price")
        payload["limitPrice" if request.order_type is OrderType.LIMIT else "stopPrice"] = (
            float(request.price)
        )
    return payload


def encode_amend_stop_take_profit(
    *,
    account_id: int,
    position_id: int,
    stop_price: float | None = None,
    target_price: float | None = None,
) -> dict[str, Any]:
    """Build a ``ProtoOAAmendPositionSLTPReq`` payload."""

    if stop_price is None and target_price is None:
        raise ValueError("an amendment needs a stop or a target")
    payload: dict[str, Any] = {
        "ctidTraderAccountId": int(account_id),
        "positionId": int(position_id),
    }
    if stop_price is not None:
        payload["stopLoss"] = float(stop_price)
    if target_price is not None:
        payload["takeProfit"] = float(target_price)
    return payload


def encode_close_position(
    *,
    account_id: int,
    position_id: int,
    volume: float | None = None,
) -> dict[str, Any]:
    """Build a ``ProtoOAClosePositionReq`` payload."""

    payload: dict[str, Any] = {
        "ctidTraderAccountId": int(account_id),
        "positionId": int(position_id),
    }
    if volume is not None:
        payload["volume"] = lots_to_volume_units(volume)
    return payload


def encode_cancel_order(
    *,
    account_id: int,
    order_id: int,
) -> dict[str, Any]:
    """Build a ``ProtoOAOrderCancelReq`` payload."""

    return {
        "ctidTraderAccountId": int(account_id),
        "orderId": int(order_id),
    }


def decode_execution_event(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten a ``ProtoOAExecutionEvent`` into the adapter's vocabulary.

    Returns the broker order id, the status, the filled volume in lots and the
    price, or raises when the event does not describe an execution.
    """

    report = payload.get("executionReport")
    if not isinstance(report, Mapping):
        raise CTraderProtocolError("execution event has no executionReport")

    execution_type = str(report.get("executionType", "")).upper()
    status = _EXECUTION_STATUS.get(execution_type)
    if status is None:
        raise CTraderProtocolError(
            f"unknown executionType {execution_type!r}"
        )

    order_id = report.get("orderId")
    if order_id is None and report.get("positionId") is not None:
        order_id = report["positionId"]

    price = report.get("executionPrice")
    return {
        "status": status,
        "broker_order_id": None if order_id is None else str(order_id),
        "position_id": (
            None if report.get("positionId") is None else str(report["positionId"])
        ),
        "filled_volume": (
            volume_units_to_lots(report["volume"])
            if report.get("volume") is not None
            else 0.0
        ),
        "average_price": None if price is None else float(price),
        "code": execution_type,
        "message": str(
            report.get("rejectReason") or report.get("errorCode") or execution_type
        ),
    }


def position_from_event(
    payload: Mapping[str, Any],
    *,
    symbol: str,
    broker: str,
) -> Position | None:
    """Build a :class:`Position` from a filled execution event, if possible."""

    report = payload.get("executionReport")
    if not isinstance(report, Mapping):
        return None
    details = report.get("order")
    if not isinstance(details, Mapping):
        return None
    position_id = report.get("positionId")
    volume = details.get("volume")
    side = str(details.get("tradeSide", "")).upper()
    stop = details.get("stopLoss")
    target = details.get("takeProfit")
    if position_id is None or volume is None or side not in ("BUY", "SELL"):
        return None
    entry = report.get("executionPrice")
    if entry is None:
        return None
    return Position(
        broker=broker,
        position_id=str(position_id),
        symbol=symbol,
        side=OrderSide.BUY if side == "BUY" else OrderSide.SELL,
        volume=volume_units_to_lots(volume),
        entry_price=float(entry),
        stop_price=float(stop) if stop else None,
        target_price=float(target) if target else None,
    )
