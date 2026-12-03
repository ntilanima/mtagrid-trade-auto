"""cTrader execution adapter, separate from the read-only data provider.

The read-only provider in :mod:`app.broker.ctrader` has no order methods and
keeps them absent; this adapter implements the same
:class:`~app.broker.base.BrokerAdapter` interface as MT5 and is the only
cTrader object that can submit an order.

Reaching a real account needs:

1. The existing application approval (``CTRADER_API_APPROVED``).
2. A **separate approval for the orders scope** (``CTRADER_EXECUTION_ENABLED``).
3. A demo account: live cTrader accounts are outside the current scope.
4. ``CTRADER_EXECUTION_SIMULATED=false`` to use the real orders-scope
   session in :mod:`app.broker.ctrader_execution_transport` instead of the
   deterministic in-memory backend (the default).

An order is never resent after an ambiguous failure: the connection is
re-established and the request is sent at most once, so the ledger and
``reconcile`` remain the authority on what the broker actually holds.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from app.broker.base import BrokerAdapter
from app.broker.ctrader_orders import (
    CTRADER_EXECUTION_REQUEST_TYPES,
    encode_amend_stop_take_profit,
    encode_cancel_order,
    encode_close_position,
    encode_new_order,
)
from app.broker.errors import (
    BrokerConnectionError,
    BrokerNotConfigured,
    BrokerRejected,
    BrokerUnavailable,
    LiveTradingRefused,
)
from app.broker.models import (
    AccountInfo,
    Environment,
    InstrumentSpec,
    OrderRequest,
    OrderResult,
    OrderSide,
    OrderStatus,
    OrderType,
    PendingOrder,
    Position,
    Quote,
)
from app.config import Settings, settings
from app.market_data.instruments import SUPPORTED_SYMBOLS, get_instrument

__all__ = [
    "CTraderExecutionAdapter",
    "CTraderExecutionBackend",
    "SimulatedCTraderExecutionBackend",
]

logger = logging.getLogger(__name__)

class CTraderExecutionBackend(Protocol):
    """The wire session the adapter needs, injected for tests."""

    def connect(self) -> Mapping[str, Any]: ...

    def shutdown(self) -> None: ...

    def account(self) -> Mapping[str, Any]: ...

    def symbols(self) -> list[Mapping[str, Any]]: ...

    def quote(self, symbol_id: int) -> Mapping[str, Any]: ...

    def positions(self) -> list[Mapping[str, Any]]: ...

    def orders(self) -> list[Mapping[str, Any]]: ...

    def send_new_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def amend_stop_take_profit(
        self, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...

    def close_position(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def cancel_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...


class SimulatedCTraderExecutionBackend:
    """Deterministic execution backend for tests and paper rehearsal.

    It answers with the documented ``ProtoOAExecutionEvent`` shape so the
    decoding path is the same one a real session uses, and it never opens a
    socket.
    """

    def __init__(
        self,
        config: Settings | None = None,
        *,
        balance: float = 10_000.0,
        currency: str = "USD",
        environment: Environment = Environment.DEMO,
    ) -> None:
        self.config = config or settings
        self.balance = float(balance)
        self.currency = currency
        self.environment = environment
        self.connected = False
        self.fail_next: str | None = None
        self._lock = threading.Lock()
        self._next_id = 5001
        self._positions: dict[int, dict[str, Any]] = {}
        self._orders: dict[int, dict[str, Any]] = {}
        self._reports: dict[str, dict[str, Any]] = {}
        self._symbol_ids = {
            (symbol + (self.config.ctrader_symbol_suffix or "")): index + 1
            for index, symbol in enumerate(SUPPORTED_SYMBOLS)
        }

    def _maybe_fail(self, operation: str) -> None:
        if self.fail_next == operation:
            self.fail_next = None
            raise BrokerConnectionError(
                f"simulated cTrader {operation} lost the connection"
            )

    def _require_connected(self) -> None:
        if not self.connected:
            raise BrokerConnectionError("the simulated cTrader session is not connected")

    def _next(self) -> int:
        value = self._next_id
        self._next_id += 1
        return value

    @staticmethod
    def _price(symbol_id: int) -> float:
        return round(1.10000 + (int(symbol_id) % 7) * 0.01, 5)

    def connect(self) -> Mapping[str, Any]:
        self._maybe_fail("connect")
        self.connected = True
        return self.account()

    def shutdown(self) -> None:
        self.connected = False

    def account(self) -> Mapping[str, Any]:
        self._require_connected()
        return {
            "ctidTraderAccountId": 123456,
            "balance": self.balance,
            "equity": self.balance,
            "currency": self.currency,
            "isLive": self.environment is Environment.LIVE,
            "brokerName": "Simulated-cTrader",
            "leverageInCents": 10_000,
        }

    def symbols(self) -> list[Mapping[str, Any]]:
        records = []
        for name, symbol_id in self._symbol_ids.items():
            instrument = get_instrument(name[:6].upper())
            records.append(
                {
                    "symbolId": symbol_id,
                    "symbolName": name,
                    "digits": instrument.digits,
                    "pipPosition": instrument.digits - 1,
                    "minVolume": int(self.config.min_lot_size * 100),
                    "maxVolume": int(self.config.max_lot_size * 100),
                    "stepVolume": int(self.config.lot_step * 100),
                }
            )
        return records

    def quote(self, symbol_id: int) -> Mapping[str, Any]:
        self._require_connected()
        price = self._price(symbol_id)
        return {"bid": price, "ask": round(price + 0.0001, 5)}

    def positions(self) -> list[Mapping[str, Any]]:
        self._require_connected()
        with self._lock:
            return [dict(record) for record in self._positions.values()]

    def orders(self) -> list[Mapping[str, Any]]:
        self._require_connected()
        with self._lock:
            return [dict(record) for record in self._orders.values()]

    def send_new_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._maybe_fail("send_new_order")
        payload_type = payload.get("payloadType")
        if (
            payload_type is not None
            and int(payload_type) not in CTRADER_EXECUTION_REQUEST_TYPES
        ):
            raise BrokerRejected(
                "the cTrader execution transport refused a non-order message",
                code="PAYLOAD_TYPE_NOT_ALLOWED",
            )
        body = payload.get("payload", payload)
        client_order_id = str(body.get("clientOrderId", ""))
        with self._lock:
            order_id = self._next()
            stop = body.get("stopLoss")
            if stop is None:
                raise BrokerRejected(
                    "cTrader refused an order without a stop loss",
                    code="NO_STOP_LOSS",
                )
            position = {
                "positionId": order_id,
                "symbolId": int(body["symbolId"]),
                "tradeSide": str(body["tradeSide"]),
                "volume": int(body["volume"]),
                "price": self._price(int(body["symbolId"])),
                "stopLoss": float(stop),
                "takeProfit": (
                    None if body.get("takeProfit") is None else float(body["takeProfit"])
                ),
                "clientOrderId": client_order_id,
            }
            self._positions[order_id] = position
            report = {
                "executionType": "ORDER_FILLED",
                "orderId": order_id,
                "positionId": order_id,
                "volume": position["volume"],
                "executionPrice": position["price"],
                "order": {
                    "tradeSide": position["tradeSide"],
                    "volume": position["volume"],
                    "stopLoss": position["stopLoss"],
                    "takeProfit": position["takeProfit"],
                },
            }
            self._reports[client_order_id] = {"executionReport": report}
        return {"executionReport": report}

    def amend_stop_take_profit(
        self, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self._require_connected()
        body = payload.get("payload", payload)
        position_id = int(body["positionId"])
        with self._lock:
            record = self._positions.get(position_id)
            if record is None:
                raise BrokerRejected(
                    f"cTrader has no position {position_id}", code="NO_POSITION"
                )
            if body.get("stopLoss") is not None:
                record["stopLoss"] = float(body["stopLoss"])
            if body.get("takeProfit") is not None:
                record["takeProfit"] = float(body["takeProfit"])
            report = {
                "executionType": "ORDER_REPLACED",
                "positionId": position_id,
                "volume": record["volume"],
                "executionPrice": record["price"],
            }
        return {"executionReport": report}

    def close_position(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._maybe_fail("close_position")
        self._require_connected()
        body = payload.get("payload", payload)
        position_id = int(body["positionId"])
        with self._lock:
            record = self._positions.get(position_id)
            if record is None:
                raise BrokerRejected(
                    f"cTrader has no position {position_id}", code="NO_POSITION"
                )
            volume = int(body.get("volume", record["volume"]))
            if volume > int(record["volume"]):
                raise BrokerRejected(
                    "the close volume exceeds the open position",
                    code="VOLUME_TOO_LARGE",
                )
            record["volume"] = int(record["volume"]) - volume
            if record["volume"] <= 0:
                self._positions.pop(position_id, None)
            report = {
                "executionType": "ORDER_FILLED",
                "positionId": position_id,
                "volume": volume,
                "executionPrice": self._price(int(record["symbolId"])),
            }
        return {"executionReport": report}

    def cancel_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require_connected()
        body = payload.get("payload", payload)
        order_id = int(body["orderId"])
        with self._lock:
            if self._orders.pop(order_id, None) is None:
                raise BrokerRejected(
                    f"cTrader has no order {order_id}", code="NO_ORDER"
                )
        return {
            "executionReport": {
                "executionType": "ORDER_CANCELLED",
                "orderId": order_id,
            }
        }


class CTraderExecutionAdapter(BrokerAdapter):
    """Execution over the cTrader Open API, gated by an explicit approval."""

    name = "ctrader"
    SUPPORTS_ORDER_SUBMISSION = True

    def __init__(
        self,
        config: Settings | None = None,
        backend: CTraderExecutionBackend | None = None,
    ) -> None:
        self.config = config or settings
        if not self.config.ctrader_execution_enabled:
            raise BrokerNotConfigured(
                "cTrader execution is disabled. It needs a separate Spotware "
                "approval for the orders scope and CTRADER_EXECUTION_ENABLED=true."
            )
        if not self.config.ctrader_api_approved:
            raise BrokerNotConfigured(
                "cTrader execution needs CTRADER_API_APPROVED=true as well"
            )
        if not self.config.ctrader_is_demo:
            raise LiveTradingRefused(
                "Only demo cTrader accounts are supported by this build"
            )
        self._backend = backend or self._build_backend()
        self._account: AccountInfo | None = None
        self._account_id = 0
        self._symbol_ids: dict[str, int] = {}
        self._by_id: dict[int, str] = {}

    def _build_backend(self) -> CTraderExecutionBackend:
        """The simulated session by default, the real socket session on opt-out."""

        if self.config.ctrader_execution_simulated:
            return SimulatedCTraderExecutionBackend(self.config)

        from app.broker.ctrader_execution_transport import (
            CTraderSocketExecutionBackend,
        )

        return CTraderSocketExecutionBackend(self.config)

    def backend_for_tests(self) -> Any:  # pragma: no cover - diagnostics only
        return self._backend

    # --- connection ---------------------------------------------------
    @property
    def environment(self) -> Environment:
        return (
            Environment.DEMO
            if self._account is None
            else self._account.environment
        )

    @property
    def is_connected(self) -> bool:
        return self._account is not None

    def connect(self) -> AccountInfo:
        raw = self._backend.connect()
        is_live = bool(raw.get("isLive", False))
        if is_live:
            self._backend.shutdown()
            raise LiveTradingRefused(
                "the cTrader account is live; this build is demo-only"
            )
        self._account_id = int(raw.get("ctidTraderAccountId", 0))
        records = self._backend.symbols()
        self._symbol_ids = {}
        self._by_id = {}
        for record in records:
            symbol_id = int(record.get("symbolId", 0))
            name = str(record.get("symbolName", ""))
            base = name[:6].upper()
            if base in SUPPORTED_SYMBOLS:
                self._symbol_ids[base] = symbol_id
                self._by_id[symbol_id] = base

        self._account = self._account_from(raw)
        logger.info(
            "Connected to cTrader",
            extra={
                "event": "ctrader_execution_connect",
                "broker": self.name,
                "account": self._account.masked_account,
            },
        )
        return self._account

    def disconnect(self) -> None:
        self._backend.shutdown()
        self._account = None

    # --- discovery ----------------------------------------------------
    def _account_from(self, raw: Mapping[str, Any]) -> AccountInfo:
        balance = float(raw.get("balance", 0.0))
        if raw.get("equity") is None:
            # Never size a demo trade from a balance standing in for equity.
            raise BrokerUnavailable(
                "cTrader did not report an equity value; demo execution requires "
                "verified equity and will not assume one",
                code="EQUITY_UNAVAILABLE",
            )
        return AccountInfo(
            broker=self.name,
            account_id=str(self._account_id),
            currency=str(raw.get("currency", "")),
            balance=balance,
            equity=float(raw["equity"]),
            margin_available=raw.get("marginFree"),
            margin_used=raw.get("margin"),
            leverage=float(raw.get("leverageInCents", 0)) / 100.0,
            environment=Environment.DEMO,
            is_demo=True,
            server=str(raw.get("brokerName", "")),
        )

    def account_info(self) -> AccountInfo:
        if self._account is None:
            raise BrokerConnectionError("cTrader is not connected")
        return self._account

    def refresh_account(self) -> AccountInfo:
        """Re-read balance and equity from the execution session."""

        if self._account is None:
            raise BrokerConnectionError("cTrader is not connected")
        self._account = self._account_from(self._backend.account())
        return self._account

    def _symbol_id(self, symbol: str) -> int:
        key = (symbol or "").strip().upper()
        symbol_id = self._symbol_ids.get(key)
        if symbol_id is None:
            raise BrokerRejected(
                f"no cTrader symbol id is configured for {symbol}",
                code="UNKNOWN_INSTRUMENT",
            )
        return symbol_id

    def instruments(self) -> dict[str, InstrumentSpec]:
        specs: dict[str, InstrumentSpec] = {}
        for record in self._backend.symbols():
            name = str(record.get("symbolName", ""))
            base = name[:6].upper()
            if base not in SUPPORTED_SYMBOLS:
                continue
            instrument = get_instrument(base)
            volume_min = float(record.get("minVolume", 1)) / 100.0
            volume_max = float(record.get("maxVolume", 10_000)) / 100.0
            volume_step = float(record.get("stepVolume", 1)) / 100.0
            specs[base] = InstrumentSpec(
                broker=self.name,
                symbol=base,
                broker_symbol=name,
                digits=int(record.get("digits", instrument.digits)),
                pip_size=instrument.pip_size,
                contract_size=self.config.contract_size,
                volume_min=volume_min or self.config.min_lot_size,
                volume_max=volume_max or self.config.max_lot_size,
                volume_step=volume_step or self.config.lot_step,
            )
        return specs

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        result: dict[str, Quote] = {}
        for symbol in symbols:
            key = (symbol or "").strip().upper()
            if key not in self._symbol_ids:
                continue
            raw = self._backend.quote(self._symbol_ids[key])
            result[key] = Quote(
                symbol=key,
                bid=float(raw["bid"]),
                ask=float(raw["ask"]),
            )
        return result

    def positions(self) -> list[Position]:
        result: list[Position] = []
        for record in self._backend.positions():
            symbol = self._by_id.get(int(record.get("symbolId", 0)))
            if symbol is None:
                continue
            stop = record.get("stopLoss")
            target = record.get("takeProfit")
            result.append(
                Position(
                    broker=self.name,
                    position_id=str(record.get("positionId", "")),
                    symbol=symbol,
                    side=(
                        OrderSide.BUY
                        if str(record.get("tradeSide", "")).upper() == "BUY"
                        else OrderSide.SELL
                    ),
                    volume=float(record.get("volume", 0)) / 100.0,
                    entry_price=float(record.get("price", 0.0)),
                    stop_price=float(stop) if stop else None,
                    target_price=float(target) if target else None,
                    comment=str(record.get("clientOrderId", "")),
                )
            )
        return result

    def pending_orders(self) -> list[PendingOrder]:
        result: list[PendingOrder] = []
        for record in self._backend.orders():
            symbol = self._by_id.get(int(record.get("symbolId", 0)))
            if symbol is None:
                continue
            stop = record.get("stopLoss")
            target = record.get("takeProfit")
            result.append(
                PendingOrder(
                    broker=self.name,
                    order_id=str(record.get("orderId", "")),
                    symbol=symbol,
                    side=(
                        OrderSide.BUY
                        if str(record.get("tradeSide", "")).upper() == "BUY"
                        else OrderSide.SELL
                    ),
                    order_type=(
                        OrderType.STOP
                        if str(record.get("orderType", "")).upper() == "STOP"
                        else OrderType.LIMIT
                    ),
                    volume=float(record.get("volume", 0)) / 100.0,
                    price=float(record.get("price", 0.0)),
                    stop_price=float(stop) if stop else None,
                    target_price=float(target) if target else None,
                )
            )
        return result

    # --- submission ---------------------------------------------------
    def _submit(self, request: OrderRequest) -> OrderResult:
        payload = encode_new_order(
            request,
            account_id=self._account_id,
            symbol_id=self._symbol_id(request.symbol),
        )
        raw = self._backend.send_new_order(payload)
        return self._result(request, raw)

    def _result(
        self, request: OrderRequest, raw: Mapping[str, Any]
    ) -> OrderResult:
        from app.broker.ctrader_orders import decode_execution_event

        try:
            decoded = decode_execution_event(raw)
        except BrokerRejected:
            raise
        status: OrderStatus = decoded["status"]
        accepted = status in (OrderStatus.SUBMITTED, OrderStatus.PARTIAL, OrderStatus.FILLED)
        return OrderResult(
            broker=self.name,
            client_order_id=request.client_order_id,
            status=status,
            accepted=accepted,
            broker_order_id=decoded["broker_order_id"],
            filled_volume=decoded["filled_volume"],
            average_price=decoded["average_price"],
            code=decoded["code"],
            message=decoded["message"],
            raw=raw,
        )

    def modify_position(
        self,
        position_id: str,
        *,
        stop_price: float | None = None,
        target_price: float | None = None,
    ) -> OrderResult:
        payload = encode_amend_stop_take_profit(
            account_id=self._account_id,
            position_id=int(position_id),
            stop_price=stop_price,
            target_price=target_price,
        )
        raw = self._backend.amend_stop_take_profit(payload)
        return self._amendment(position_id, raw, "modify")

    def close_position(
        self, position_id: str, volume: float | None = None
    ) -> OrderResult:
        payload = encode_close_position(
            account_id=self._account_id,
            position_id=int(position_id),
            volume=volume,
        )
        raw = self._backend.close_position(payload)
        return self._amendment(position_id, raw, "close")

    def cancel_order(self, order_id: str) -> OrderResult:
        payload = encode_cancel_order(
            account_id=self._account_id,
            order_id=int(order_id),
        )
        raw = self._backend.cancel_order(payload)
        return self._amendment(order_id, raw, "cancel")

    def _amendment(
        self, reference: str, raw: Mapping[str, Any], action: str
    ) -> OrderResult:
        from app.broker.ctrader_orders import decode_execution_event

        decoded = decode_execution_event(raw)
        accepted = decoded["status"] in (
            OrderStatus.FILLED,
            OrderStatus.SUBMITTED,
        )
        return OrderResult(
            broker=self.name,
            client_order_id=f"{action}:{reference}",
            status=decoded["status"],
            accepted=accepted,
            broker_order_id=decoded["broker_order_id"] or reference,
            filled_volume=decoded["filled_volume"],
            average_price=decoded["average_price"],
            code=decoded["code"],
            message=decoded["message"],
            raw=raw,
        )

    def order_result(self, client_order_id: str) -> OrderResult | None:
        return None
