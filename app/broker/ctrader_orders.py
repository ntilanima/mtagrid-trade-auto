"""cTrader Open API execution messages (orders, stops, closes).

This module is deliberately separate from the read-only trendbar
implementation in :mod:`app.broker.ctrader_transport`: that transport can
only send market-data requests, and it must stay that way.  Here we encode
the documented execution messages and parse the execution events.

Payload type numbers come from the cTrader Open API ``.proto`` definitions.
Writing an order needs a **separate Spotware approval for the orders scope**
in addition to the application approval, and the adapter still refuses unless
that approval is recorded.

**Volume units.**  cTrader expresses ``ProtoOANewOrderReq.volume`` in cents of
the traded asset, and ``ProtoOASymbol.lotSize`` is the number of those cents in
one lot (``10_000_000`` for a 100,000-unit FX lot, where ``minVolume`` is
``100_000`` = 0.01 lots).  ``lots * 100`` is therefore **not** a valid volume:
the conversion always goes through the broker's own ``lotSize``.

**Market-order stops.**  ``ProtoOANewOrderReq.stopLoss``/``takeProfit`` are
absolute prices and are documented as unsupported for MARKET orders.  A market
order therefore carries ``relativeStopLoss``/``relativeTakeProfit`` in
1/100,000 of a price unit, so the position can never exist without its stop.

**Execution events.**  ``ProtoOAExecutionEvent`` carries ``executionType``,
``order``, ``deal``, ``position`` and ``errorCode`` at the **top level**.  There
is no ``executionReport`` wrapper in the protocol; reading one was the original
gap that made every real reply decode as a protocol error.
"""

from __future__ import annotations

import math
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
    "CTRADER_READ_REQUEST_TYPES",
    "DEFAULT_LOT_SIZE_CENTS",
    "DEAL_LIST_MAX_PERIOD_DAYS",
    "DEAL_LIST_REQ",
    "DEAL_LIST_RES",
    "EXECUTION_EVENT",
    "MARKET_ORDER_TYPES",
    "ORDER_ERROR_EVENT",
    "RELATIVE_PRICE_SCALE",
    "decode_deal_list_response",
    "decode_execution_event",
    "encode_deal_list_request",
    "execution_type_name",
    "order_type_name",
    "trade_side_name",
    "encode_amend_stop_take_profit",
    "encode_cancel_order",
    "encode_close_position",
    "encode_new_order",
    "lots_to_volume_units",
    "position_from_event",
    "volume_units_to_lots",
]

# ProtoOAPayloadType values used by execution.
NEW_ORDER_REQ = 2106
CANCEL_ORDER_REQ = 2108
AMEND_ORDER_REQ = 2109
AMEND_POSITION_SLTP_REQ = 2110
CLOSE_POSITION_REQ = 2111
EXECUTION_EVENT = 2126
ORDER_ERROR_EVENT = 2132
#: Realised deal history. Read-only: it changes nothing, which is why it is
#: allowed on the orders session but never treated as an order message.
DEAL_LIST_REQ = 2133
DEAL_LIST_RES = 2134

#: cTrader answers at most this many days of deals in one ``ProtoOADealListReq``.
DEAL_LIST_MAX_PERIOD_DAYS = 7

#: Request types that only *read* realised deals. They are permitted on the
#: orders session (the approval covers the trading connection) but they must not
#: invalidate the position snapshot the way an order does.
CTRADER_READ_REQUEST_TYPES = frozenset({DEAL_LIST_REQ})

#: Request types that build a *market* order with a protective bracket.
MARKET_ORDER_TYPES = frozenset({"MARKET", "MARKET_RANGE"})

#: ``ProtoOASymbol.lotSize`` for a standard 100,000-unit FX lot, expressed in
#: the cents the protocol uses.  Only a fallback: the adapter always prefers the
#: broker's own value fetched through ``ProtoOASymbolByIdReq``.
DEFAULT_LOT_SIZE_CENTS = 10_000_000.0

#: ``relativeStopLoss``/``relativeTakeProfit`` are in 1/100,000 of a price.
RELATIVE_PRICE_SCALE = 100_000.0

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

#: ``ProtoOAExecutionType`` numeric values.  The proxy sends enums as numbers in
#: JSON, so both spellings have to be understood.
_EXECUTION_TYPE_BY_ID = {
    2: "ORDER_ACCEPTED",
    3: "ORDER_FILLED",
    4: "ORDER_REPLACED",
    5: "ORDER_CANCELLED",
    6: "ORDER_EXPIRED",
    7: "ORDER_REJECTED",
    8: "ORDER_CANCEL_REJECTED",
    9: "SWAP",
    10: "DEPOSIT_WITHDRAW",
    11: "ORDER_PARTIAL_FILL",
    12: "BONUS_DEPOSIT_WITHDRAW",
}

#: ``ProtoOATradeSide`` numeric values (BUY = 1, SELL = 2).
_SIDE_BY_ID = {1: "BUY", 2: "SELL"}

#: ``ProtoOAOrderType`` numeric values.
_ORDER_TYPE_BY_ID = {
    1: "MARKET",
    2: "LIMIT",
    3: "STOP",
    4: "STOP_LOSS_TAKE_PROFIT",
    5: "MARKET_RANGE",
    6: "STOP_LIMIT",
}


def _enum_name(value: Any, table: Mapping[int, str]) -> str:
    """Accept either an enum name or the numeric value the proxy sends."""

    text = str(value if value is not None else "").strip().upper()
    if text.isdigit():
        return table.get(int(text), text)
    return text


def execution_type_name(value: Any) -> str:
    return _enum_name(value, _EXECUTION_TYPE_BY_ID)


def trade_side_name(value: Any) -> str:
    """``BUY``/``SELL`` from either the name or ``1``/``2``."""

    return _enum_name(value, _SIDE_BY_ID)


def order_type_name(value: Any) -> str:
    return _enum_name(value, _ORDER_TYPE_BY_ID)


# ProtoOAOrderType
_ORDER_TYPES = {
    OrderType.MARKET: "MARKET",
    OrderType.LIMIT: "LIMIT",
    OrderType.STOP: "STOP",
}

_TIME_IN_FORCE = {
    TimeInForce.GTC: "GOOD_TILL_CANCEL",
    TimeInForce.IOC: "IMMEDIATE_OR_CANCEL",
    TimeInForce.FOK: "FILL_OR_KILL",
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


def _lot_size(lot_size_cents: float | None) -> float:
    """The broker's lot size in protocol volume cents."""

    size = DEFAULT_LOT_SIZE_CENTS if lot_size_cents is None else float(lot_size_cents)
    if not math.isfinite(size) or size <= 0:
        raise CTraderProtocolError(
            "ProtoOASymbol.lotSize must be a positive number of volume cents"
        )
    return size


def lots_to_volume_units(lots: float, lot_size_cents: float | None = None) -> int:
    """Lots to protocol volume, which the API expresses in asset cents.

    ``ProtoOANewOrderReq.volume`` is *not* hundredths of a lot.  For a standard
    FX lot the broker reports ``lotSize = 10_000_000`` and
    ``minVolume = 100_000`` (0.01 lots), so 0.10 lots is sent as ``1_000_000``.
    Passing ``lot_size_cents`` from ``ProtoOASymbolByIdReq`` keeps the same code
    correct for an instrument with a different contract size.
    """

    size = _lot_size(lot_size_cents)
    units = int(round(float(lots) * size))
    if units <= 0:
        raise ValueError("volume must be greater than 0 lots")
    return units


def volume_units_to_lots(units: Any, lot_size_cents: float | None = None) -> float:
    size = _lot_size(lot_size_cents)
    try:
        value = int(units)
    except (TypeError, ValueError) as exc:
        raise CTraderProtocolError("execution volume is not an integer") from exc
    if value < 0:
        raise CTraderProtocolError("execution volume must not be negative")
    return round(value / size, 4)


def _time_in_force(request: OrderRequest, order_type: str) -> str:
    """Protocol enum name for ``request``'s time in force.

    A cTrader MARKET order is fill-or-cancel by nature, so a GTC request is
    coerced to ``IMMEDIATE_OR_CANCEL`` rather than sending a combination the
    broker rejects.  ``GOOD_TILL_DATE`` needs an ``expirationTimestamp`` this
    build does not set, so it is refused instead of silently becoming GTC.
    """

    if request.time_in_force is TimeInForce.DAY:
        raise CTraderProtocolError(
            "GOOD_TILL_DATE requires an expiration timestamp; this build only "
            "sends GOOD_TILL_CANCEL, IMMEDIATE_OR_CANCEL or FILL_OR_KILL"
        )
    if order_type in MARKET_ORDER_TYPES and request.time_in_force is TimeInForce.GTC:
        return "IMMEDIATE_OR_CANCEL"
    return _TIME_IN_FORCE[request.time_in_force]


def _relative_price(distance: float) -> int:
    """A price distance in ``relativeStopLoss`` units (1/100,000)."""

    return max(1, int(round(abs(float(distance)) * RELATIVE_PRICE_SCALE)))


def encode_new_order(
    request: OrderRequest,
    *,
    account_id: int,
    symbol_id: int,
    lot_size_cents: float | None = None,
) -> dict[str, Any]:
    """Build a ``ProtoOANewOrderReq`` payload.

    The protective stop is included in the same message as the entry, so the
    position cannot exist without a stop even for the moment between two
    calls.  For a MARKET order that means ``relativeStopLoss`` /
    ``relativeTakeProfit``: the protocol documents the absolute
    ``stopLoss``/``takeProfit`` as unsupported for market orders, and a broker
    that ignores them would leave the position unprotected.
    """

    order_type = _ORDER_TYPES[request.order_type]
    payload: dict[str, Any] = {
        "ctidTraderAccountId": int(account_id),
        "symbolId": int(symbol_id),
        "orderType": order_type,
        "tradeSide": "BUY" if request.side is OrderSide.BUY else "SELL",
        "volume": lots_to_volume_units(request.volume, lot_size_cents),
        "comment": (request.comment or request.strategy or "autotrader")[:512],
        "label": (request.client_order_id or "")[:100],
        "clientOrderId": request.client_order_id[:50],
        "timeInForce": _time_in_force(request, order_type),
    }

    reference = request.entry_reference
    if order_type in MARKET_ORDER_TYPES:
        payload["relativeStopLoss"] = _relative_price(reference - request.stop_price)
        if request.target_price is not None:
            payload["relativeTakeProfit"] = _relative_price(
                request.target_price - reference
            )
    else:
        payload["stopLoss"] = float(request.stop_price)
        if request.target_price is not None:
            payload["takeProfit"] = float(request.target_price)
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

    if volume is None:
        # ``ProtoOAClosePositionReq.volume`` is a *required* field: omitting it
        # makes the broker answer with a generic ProtoOAErrorRes.  The caller
        # resolves the open volume and passes it explicitly.
        raise ValueError("a close needs the volume to close, in lots")
    return {
        "ctidTraderAccountId": int(account_id),
        "positionId": int(position_id),
        "volume": lots_to_volume_units(volume),
    }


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


def _body(payload: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = payload.get(key)
    return value if isinstance(value, Mapping) else {}


def decode_execution_event(
    payload: Mapping[str, Any],
    *,
    lot_size_cents: float | None = None,
    money_digits: int | None = None,
) -> dict[str, Any]:
    """Flatten a ``ProtoOAExecutionEvent`` into the adapter's vocabulary.

    The real message has ``executionType``, ``order``, ``deal``, ``position``
    and ``errorCode`` at the **top level** — there is no ``executionReport``
    wrapper.  JSON delivers ``int64`` fields as strings, so every number is
    coerced rather than trusted as an int.
    """

    if not isinstance(payload, Mapping):
        raise CTraderProtocolError("execution event is not an object")

    execution_type = execution_type_name(payload.get("executionType"))
    status = _EXECUTION_STATUS.get(execution_type)
    if status is None:
        raise CTraderProtocolError(f"unknown executionType {execution_type!r}")

    order = _body(payload, "order")
    deal = _body(payload, "deal")
    position = _body(payload, "position")

    order_id = order.get("orderId")
    if order_id is None:
        order_id = position.get("positionId")

    executed = order.get("executedVolume")
    if executed in (None, "", 0, "0"):
        executed = deal.get("volume")
    filled = (
        volume_units_to_lots(executed, lot_size_cents)
        if executed not in (None, "", 0, "0")
        else 0.0
    )

    price = deal.get("executionPrice")
    if price in (None, 0, 0.0, "0"):
        price = order.get("executionPrice")
    try:
        average_price = None if price in (None, "", 0, 0.0, "0") else float(price)
    except (TypeError, ValueError):
        average_price = None

    error = payload.get("errorCode") or order.get("errorCode") or ""
    # cTrader sends money as an int64 scaled by ``moneyDigits``. Without that
    # scale the raw value would be wrong by orders of magnitude, so an
    # unscaleable commission is reported as unknown rather than guessed.
    commission = None
    raw_commission = deal.get("commission", payload.get("commission"))
    scale = money_digits if money_digits is not None else payload.get("moneyDigits")
    if raw_commission not in (None, "") and scale is not None:
        try:
            commission = round(float(raw_commission) / (10 ** int(scale)), 2)
        except (TypeError, ValueError):
            commission = None
    return {
        "status": status,
        "broker_order_id": None if order_id is None else str(order_id),
        "position_id": (
            None if position.get("positionId") is None else str(position["positionId"])
        ),
        "client_order_id": str(order.get("clientOrderId") or ""),
        "filled_volume": filled,
        "average_price": average_price,
        "commission": commission,
        "code": execution_type if not error else str(error),
        "message": str(error or execution_type),
        "error": "" if not error else str(error),
    }


def position_from_event(
    payload: Mapping[str, Any],
    *,
    symbol: str,
    broker: str,
    lot_size_cents: float | None = None,
) -> Position | None:
    """Build a :class:`Position` from a filled execution event, if possible."""

    position = _body(payload, "position")
    trade = _body(position, "tradeData")
    if not position or not trade:
        return None
    position_id = position.get("positionId")
    volume = trade.get("volume")
    side = trade_side_name(trade.get("tradeSide"))
    stop = position.get("stopLoss")
    target = position.get("takeProfit")
    if position_id is None or volume in (None, "", 0, "0") or side not in ("BUY", "SELL"):
        return None
    entry = position.get("price")
    if entry in (None, "", 0, 0.0, "0"):
        price = _body(payload, "deal").get("executionPrice")
        entry = price
    if entry is None:
        return None
    return Position(
        broker=broker,
        position_id=str(position_id),
        symbol=symbol,
        side=OrderSide.BUY if side == "BUY" else OrderSide.SELL,
        volume=volume_units_to_lots(volume, lot_size_cents),
        entry_price=float(entry),
        stop_price=None if stop in (None, "", 0, 0.0, "0") else float(stop),
        target_price=None if target in (None, "", 0, 0.0, "0") else float(target),
    )


# --- realised deal history (ProtoOADealListReq / ProtoOADealListRes) -----
def encode_deal_list_request(
    *,
    account_id: int,
    from_timestamp_ms: int,
    to_timestamp_ms: int,
    position_id: int | None = None,
    max_rows: int | None = None,
) -> dict[str, Any]:
    """``ProtoOADealListReq``: the realised deals inside a closed time window.

    cTrader bounds the window (``DEAL_LIST_MAX_PERIOD_DAYS``), so the caller
    clamps *before* asking rather than sending a request that must fail.
    ``positionId`` narrows the answer to one position, which is what the engine
    wants immediately after a close.
    """

    start = int(from_timestamp_ms)
    end = int(to_timestamp_ms)
    if end <= start:
        raise CTraderProtocolError("the deal window must end after it starts")
    if end - start > DEAL_LIST_MAX_PERIOD_DAYS * 86_400_000:
        raise CTraderProtocolError(
            "cTrader answers at most "
            f"{DEAL_LIST_MAX_PERIOD_DAYS} days of deals per request"
        )
    payload: dict[str, Any] = {
        "ctidTraderAccountId": int(account_id),
        "fromTimestamp": start,
        "toTimestamp": end,
    }
    if position_id is not None:
        payload["positionId"] = int(position_id)
    if max_rows is not None:
        payload["maxRows"] = max(1, int(max_rows))
    return payload


def _scaled_money(value: Any, digits: Any) -> float | None:
    """cTrader money is an int64 scaled by ``moneyDigits``; unscaled = unknown."""

    if value in (None, ""):
        return None
    if digits is None:
        # Without the scale the raw integer would be wrong by orders of
        # magnitude, so it is reported as unknown rather than guessed.
        return None
    try:
        return round(float(value) / (10 ** int(digits)), 2)
    except (TypeError, ValueError):
        return None


def _millis_to_seconds(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    # ProtoOADeal timestamps are milliseconds since the epoch; a value small
    # enough to be seconds already is left alone.
    return number / 1000.0 if number > 1e11 else number


def decode_deal_list_response(
    payload: Mapping[str, Any],
    *,
    lot_size_for: Any | None = None,
    money_digits: int | None = None,
) -> list[dict[str, Any]]:
    """Flatten ``ProtoOADealListRes.deal`` into plain records.

    ``lot_size_for`` is a callable taking the deal's ``symbolId`` and returning
    that symbol's ``ProtoOASymbol.lotSize`` in volume cents; volume is
    meaningless without it, and the protocol's units are not lots.
    """

    if not isinstance(payload, Mapping):
        raise CTraderProtocolError("the deal list response is not an object")
    rows = payload.get("deal") or []
    if isinstance(rows, Mapping):
        rows = [rows]
    if not isinstance(rows, list):
        raise CTraderProtocolError("the deal list field is not a list")

    records: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        symbol_id = int(row.get("symbolId") or 0)
        lot_size = None
        if callable(lot_size_for) and symbol_id:
            lot_size = lot_size_for(symbol_id)
        volume = row.get("filledVolume")
        if volume in (None, "", 0, "0"):
            volume = row.get("volume")
        try:
            lots = volume_units_to_lots(volume, lot_size)
        except CTraderProtocolError:
            continue
        price = row.get("executionPrice")
        try:
            price_value = 0.0 if price in (None, "", 0, 0.0, "0") else float(price)
        except (TypeError, ValueError):
            price_value = 0.0
        if lots <= 0 or price_value <= 0:
            continue
        digits = row.get("moneyDigits", payload.get("moneyDigits", money_digits))
        # A *closing* deal carries ``ProtoOAClosePositionDetail``: the realised
        # gross profit, the swap and the round-trip commission for the closed
        # volume. The deal-level ``commission`` on that same message is only the
        # closing leg, so summing both would double count — the detail wins.
        detail = row.get("closePositionDetail")
        detail = detail if isinstance(detail, Mapping) else None
        if detail is not None:
            detail_digits = detail.get("moneyDigits", digits)
            profit = _scaled_money(detail.get("grossProfit"), detail_digits)
            swap = _scaled_money(detail.get("swap"), detail_digits)
            commission = _scaled_money(detail.get("commission"), detail_digits)
            if commission is None:
                commission = _scaled_money(row.get("commission"), digits)
        else:
            profit = _scaled_money(row.get("profit"), digits)
            swap = _scaled_money(row.get("swap"), digits)
            commission = _scaled_money(row.get("commission"), digits)
        records.append(
            {
                "deal_id": row.get("dealId"),
                "order_id": row.get("orderId"),
                "position_id": (
                    None if row.get("positionId") is None else str(row["positionId"])
                ),
                "symbol_id": symbol_id,
                "side": trade_side_name(row.get("tradeSide")).lower(),
                "volume": lots,
                "price": price_value,
                "profit": profit,
                "commission": commission,
                "swap": swap,
                # cTrader folds fees into commission; there is no separate field.
                "fee": None,
                "closed": detail is not None,
                "entry_price": (
                    None
                    if detail is None
                    else detail.get("entryPrice")
                ),
                "time": _millis_to_seconds(
                    row.get("executionTimestamp") or row.get("createTimestamp")
                ),
                "comment": str(row.get("comment") or ""),
                # Kept for diagnosis: an operator reconciling a broker's numbers
                # needs to see the message, and a decoder must never be the
                # reason a field looks absent. The API strips it unless asked.
                "raw": dict(row),
            }
        )
    return records

