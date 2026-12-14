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
from datetime import UTC, datetime
from typing import Any, Protocol

from app.broker.base import BrokerAdapter
from app.broker.ctrader_orders import (
    CTRADER_EXECUTION_REQUEST_TYPES,
    DEFAULT_LOT_SIZE_CENTS,
    encode_amend_stop_take_profit,
    encode_cancel_order,
    encode_close_position,
    encode_new_order,
)
from app.broker.ctrader_protocol import CTraderProtocolError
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
    TradeRecord,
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

    def deal_list(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...


class SimulatedCTraderExecutionBackend:
    """Deterministic execution backend — an explicit **test double**.

    It answers with the documented ``ProtoOAExecutionEvent`` shape so the
    decoding path is the same one a real session uses, and it never opens a
    socket.  In the running application this backend is only reached when a test
    injects it (``build_account_execution_adapter(..., backend=...)``) or when a
    sandbox deliberately sets ``CTRADER_EXECUTION_SIMULATED=true``.  A production
    deployment sets ``CTRADER_EXECUTION_SIMULATED=false`` and the adapter builds
    the real :class:`~app.broker.ctrader_execution_transport.CTraderWebSocketExecutionBackend`.

    Every payload it emits carries the account id from configuration
    (:meth:`account_id`), so a simulated fill is attributed to the account that
    asked for it and never to a shared placeholder.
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
        #: Realised deals in the ``ProtoOADeal`` shape (simulation values, real
        #: scaling) so ``ProtoOADealListReq`` can be exercised without a socket.
        self._deals: list[dict[str, Any]] = []
        self._symbol_ids = {
            (symbol + (self.config.ctrader_symbol_suffix or "")): index + 1
            for index, symbol in enumerate(SUPPORTED_SYMBOLS)
        }

    def account_id(self) -> int:
        """This session's own account id — from configuration, never a literal.

        A simulated fill is still a fill *for an account*.  A session that does
        not know which cTrader account it belongs to refuses rather than stamping
        a shared placeholder: this class used to write ``123456`` onto every
        execution event, so a stored raw payload attributed the fill to an
        account that does not exist (Article 4.1 — no adapter returns a
        plausible-looking value).
        """

        raw = str(self.config.ctrader_account_id or "").strip()
        if not raw.isdigit():
            raise BrokerNotConfigured(
                "the simulated cTrader session has no numeric account id; set "
                "CTRADER_ACCOUNT_ID (or give the account a stored account "
                "number) so every fill is attributed to a named account",
                code="CTRADER_ACCOUNT_ID_MISSING",
            )
        return int(raw)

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

    def _contract_size_for(self, symbol_id: int) -> float:
        """One lot, in units, for the instrument behind ``symbol_id``.

        Every simulated fill used the FX 100,000. Gold is 100 ounces, so a
        simulated gold close would have booked a thousand times the real profit
        while ``instruments()`` advertised 100 — two answers to one question.
        """

        suffix = self.config.ctrader_symbol_suffix or ""
        for name, value in self._symbol_ids.items():
            if int(value) != int(symbol_id):
                continue
            base = name[: -len(suffix)] if suffix and name.endswith(suffix) else name
            try:
                return get_instrument(base).contract_size
            except KeyError:
                break
        return float(self.config.contract_size)

    def connect(self) -> Mapping[str, Any]:
        self._maybe_fail("connect")
        self.connected = True
        return self.account()

    def shutdown(self) -> None:
        self.connected = False

    def account(self) -> Mapping[str, Any]:
        self._require_connected()
        # The configured id, so a per-account simulated session reports *that*
        # account rather than a shared placeholder.
        return {
            "ctidTraderAccountId": self.account_id(),
            "balance": self.balance,
            "equity": self.balance,
            "currency": self.currency,
            "isLive": self.environment is Environment.LIVE,
            "brokerName": "Simulated-cTrader",
            "leverageInCents": 10_000,
        }

    def symbols(self) -> list[Mapping[str, Any]]:
        """Specs in the same volume cents the real broker reports.

        ``lotSize`` is 10,000,000 cents for a 100,000-unit FX lot, so the
        simulator and the live session convert lots identically.
        """

        lot = DEFAULT_LOT_SIZE_CENTS
        records = []
        for name, symbol_id in self._symbol_ids.items():
            instrument = get_instrument(name[:6].upper())
            records.append(
                {
                    "symbolId": symbol_id,
                    "symbolName": name,
                    "digits": instrument.digits,
                    "pipPosition": instrument.digits - 1,
                    "minVolume": int(round(self.config.min_lot_size * lot)),
                    "maxVolume": int(round(self.config.max_lot_size * lot)),
                    "stepVolume": int(round(self.config.lot_step * lot)),
                    "lotSize": int(lot),
                    "slDistance": 0,
                    "tpDistance": 0,
                    "distanceSetIn": 1,
                    "tradingMode": 0,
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
        # Resolved before anything is recorded: a session that cannot name its
        # account refuses the order instead of leaving a half-applied position.
        account_id = self.account_id()
        with self._lock:
            order_id = self._next()
            symbol_id = int(body["symbolId"])
            price = self._price(symbol_id)
            side = str(body["tradeSide"]).upper()
            stop = body.get("stopLoss")
            if stop is None and body.get("relativeStopLoss") is not None:
                # A MARKET order carries the bracket as a relative distance in
                # 1/100,000 of a price; the simulator resolves it against its
                # own quote so the position is still visibly protected.
                distance = float(body["relativeStopLoss"]) / 100_000.0
                stop = price - distance if side == "BUY" else price + distance
            if stop is None:
                raise BrokerRejected(
                    "cTrader refused an order without a stop loss",
                    code="NO_STOP_LOSS",
                )
            target = body.get("takeProfit")
            if target is None and body.get("relativeTakeProfit") is not None:
                distance = float(body["relativeTakeProfit"]) / 100_000.0
                target = price + distance if side == "BUY" else price - distance
            position = {
                "positionId": order_id,
                "symbolId": symbol_id,
                "tradeSide": side,
                "volume": int(body["volume"]),
                "price": price,
                "stopLoss": float(stop),
                "takeProfit": None if target is None else float(target),
                "clientOrderId": client_order_id,
            }
            self._positions[order_id] = position
            event = {
                "ctidTraderAccountId": account_id,
                "executionType": "ORDER_FILLED",
                "position": {
                    "positionId": order_id,
                    "tradeData": {
                        "symbolId": symbol_id,
                        "volume": position["volume"],
                        "tradeSide": side,
                        "label": client_order_id,
                    },
                    "price": position["price"],
                    "stopLoss": position["stopLoss"],
                    "takeProfit": position["takeProfit"],
                },
                "order": {
                    "orderId": order_id,
                    "clientOrderId": client_order_id,
                    "executedVolume": position["volume"],
                },
                "deal": {"executionPrice": position["price"]},
            }
            self._reports[client_order_id] = event
        return event

    def order_result(self, client_order_id: str) -> Mapping[str, Any] | None:
        """The deterministic outcome of an earlier order, keyed by client id."""

        with self._lock:
            event = self._reports.get(client_order_id)
            return None if event is None else dict(event)

    def amend_stop_take_profit(
        self, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self._require_connected()
        body = payload.get("payload", payload)
        position_id = int(body["positionId"])
        account_id = self.account_id()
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
            event = {
                "ctidTraderAccountId": account_id,
                "executionType": "ORDER_REPLACED",
                "position": {"positionId": position_id},
                "order": {"orderId": position_id},
            }
        return event

    def close_position(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._maybe_fail("close_position")
        self._require_connected()
        body = payload.get("payload", payload)
        position_id = int(body["positionId"])
        account_id = self.account_id()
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
            price = self._price(int(record["symbolId"]))
            # The simulated session stores the side as "BUY"/"SELL"; a real
            # ProtoOA position carries 1/2. Accept both rather than guessing.
            raw_side = record.get("tradeSide", "BUY")
            long_position = str(raw_side).upper() in ("BUY", "1")
            contract = self._contract_size_for(int(record["symbolId"]))
            lots = volume / DEFAULT_LOT_SIZE_CENTS
            move = (price - float(record["price"])) * (1 if long_position else -1)
            profit = round(move * lots * contract, 2)
            now_ms = int(datetime.now(UTC).timestamp() * 1000)
            # Mirror the real message: the realised money lives in
            # ``closePositionDetail``, and its commission is the round trip.
            round_trip = int(round(-0.7 * (lots / 0.1) * 100))
            self._deals.append(
                {
                    "dealId": self._next(),
                    "orderId": position_id,
                    "positionId": position_id,
                    "symbolId": int(record["symbolId"]),
                    # A closing deal is the opposite side of the position.
                    "tradeSide": 2 if long_position else 1,
                    "volume": volume,
                    "filledVolume": volume,
                    "executionPrice": price,
                    "createTimestamp": now_ms,
                    "executionTimestamp": now_ms,
                    "moneyDigits": 2,
                    "commission": int(round(round_trip / 2)),
                    "closePositionDetail": {
                        "entryPrice": float(record["price"]),
                        "grossProfit": int(round(profit * 100)),
                        "swap": 0,
                        "commission": round_trip,
                        "closedVolume": volume,
                        "balance": 0,
                        "moneyDigits": 2,
                    },
                    "comment": "simulated close",
                }
            )
            record["volume"] = int(record["volume"]) - volume
            if record["volume"] <= 0:
                self._positions.pop(position_id, None)
            event = {
                "ctidTraderAccountId": account_id,
                "executionType": "ORDER_FILLED",
                "position": {"positionId": position_id},
                "order": {"orderId": position_id, "executedVolume": volume},
                "deal": {"executionPrice": price},
            }
        return event

    def cancel_order(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require_connected()
        body = payload.get("payload", payload)
        order_id = int(body["orderId"])
        account_id = self.account_id()
        with self._lock:
            if self._orders.pop(order_id, None) is None:
                raise BrokerRejected(
                    f"cTrader has no order {order_id}", code="NO_ORDER"
                )
        return {
            "ctidTraderAccountId": account_id,
            "executionType": "ORDER_CANCELLED",
            "order": {"orderId": order_id},
        }

    def deal_list(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        """``ProtoOADealListRes`` shape, from the deals this session recorded.

        The values are simulation values, but the *shape* and the scaling
        (``moneyDigits``, volume in lot-size cents) match the real message, so
        the production decoder is what the tests exercise.
        """

        self._maybe_fail("deal_list")
        self._require_connected()
        body = payload.get("payload", payload)
        start = float(body.get("fromTimestamp", 0)) / 1000.0
        end = float(body.get("toTimestamp", 0)) / 1000.0
        position_id = body.get("positionId")
        with self._lock:
            rows = [
                dict(deal)
                for deal in self._deals
                if start <= float(deal["executionTimestamp"]) / 1000.0 <= end
                and (
                    position_id is None
                    or int(deal["positionId"]) == int(position_id)
                )
            ]
        return {"deal": rows, "hasMore": False}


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
                "approval for the orders scope and CTRADER_EXECUTION_ENABLED=true.",
                code="CTRADER_EXECUTION_DISABLED",
            )
        if not self.config.ctrader_api_approved:
            raise BrokerNotConfigured(
                "cTrader execution needs CTRADER_API_APPROVED=true as well",
                code="CTRADER_API_NOT_APPROVED",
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
        self._broker_specs: dict[str, dict[str, Any]] = {}

    def _build_backend(self) -> CTraderExecutionBackend:
        """The simulated session by default, the real session on opt-out."""

        if self.config.ctrader_execution_simulated:
            return SimulatedCTraderExecutionBackend(self.config)

        from app.broker.ctrader_execution_transport import (
            CTraderWebSocketExecutionBackend,
        )

        # JSON lives on the WebSocket endpoint (5036).  The previous socket
        # backend wrote JSON to the protobuf port (5035) and could not
        # authenticate at all.
        return CTraderWebSocketExecutionBackend(self.config)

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
        expected_live = not self.config.ctrader_is_demo
        if is_live != expected_live:
            self._backend.shutdown()
            raise LiveTradingRefused(
                "the cTrader account reports isLive="
                f"{is_live} but the deployment declared "
                f"{'live' if expected_live else 'demo'}; the broker and the "
                "deployment must agree about the environment",
                code="ENVIRONMENT_MISMATCH",
            )
        if is_live and not self.config.live_trading_permitted:
            self._backend.shutdown()
            raise LiveTradingRefused(
                "live cTrader execution needs the full live conjunction: "
                + "; ".join(self.config.live_blocking_reasons),
                code="LIVE_ACCOUNT_LOCKED",
            )
        self._account_id = int(raw.get("ctidTraderAccountId", 0))
        records = self._backend.symbols()
        self._symbol_ids = {}
        self._by_id = {}
        self._broker_specs = {}
        for record in records:
            symbol_id = int(record.get("symbolId", 0))
            name = str(record.get("symbolName", ""))
            base = name[:6].upper()
            if base in SUPPORTED_SYMBOLS:
                self._symbol_ids[base] = symbol_id
                self._by_id[symbol_id] = base
                # The broker's own contract spec, used for volume and stop
                # distance.  Nothing about a symbol is assumed from config.
                self._broker_specs[base] = dict(record)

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
            equity_source=str(raw.get("equity_source", "") or ""),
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

    def _specs(self) -> dict[str, dict[str, Any]]:
        """Broker spec records keyed by application symbol."""

        if not self._broker_specs:
            for record in self._backend.symbols():
                name = str(record.get("symbolName", ""))
                base = name[:6].upper()
                if base in SUPPORTED_SYMBOLS:
                    self._broker_specs.setdefault(base, dict(record))
        return self._broker_specs

    def lot_size_cents(self, symbol: str) -> float | None:
        """The broker's ``ProtoOASymbol.lotSize`` for ``symbol``."""

        record = self._specs().get((symbol or "").strip().upper())
        if not record:
            return None
        value = record.get("lotSize")
        try:
            return float(value) if value else None
        except (TypeError, ValueError):
            return None

    def _volume_lots(
        self, record: Mapping[str, Any], key: str, fallback: float
    ) -> float:
        cents = record.get(key)
        lot = record.get("lotSize")
        try:
            cents_value = float(cents) if cents else 0.0
            lot_value = float(lot) if lot else 0.0
        except (TypeError, ValueError):
            return fallback
        if cents_value <= 0 or lot_value <= 0:
            return fallback
        return round(cents_value / lot_value, 6)

    @staticmethod
    def _minimum_stop(record: Mapping[str, Any], digits: int) -> float:
        """``ProtoOASymbol.slDistance`` as a price distance.

        ``distanceSetIn`` is ``SYMBOL_DISTANCE_IN_POINTS`` (1) or
        ``SYMBOL_DISTANCE_IN_PERCENTAGE`` (2).  A percentage is not modelled;
        it is reported as "no minimum" rather than as a wrong number.
        """

        try:
            points = float(record.get("slDistance") or 0.0)
        except (TypeError, ValueError):
            return 0.0
        if points <= 0:
            return 0.0
        if int(record.get("distanceSetIn") or 1) != 1:
            return 0.0
        return round(points * (10.0 ** -max(0, int(digits))), 10)

    @staticmethod
    def _trade_mode(record: Mapping[str, Any]) -> str:
        """Map ``ProtoOATradingMode`` to the adapter's vocabulary."""

        raw = record.get("tradingMode")
        if raw is None:
            return "full"
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return "full"
        return {
            0: "full",
            1: "disabled",
            2: "long_only",
            3: "short_only",
            4: "close_only",
        }.get(value, "full")

    def instruments(self) -> dict[str, InstrumentSpec]:
        specs: dict[str, InstrumentSpec] = {}
        for base, record in self._specs().items():
            instrument = get_instrument(base)
            digits = int(record.get("digits") or instrument.digits)
            specs[base] = InstrumentSpec(
                broker=self.name,
                symbol=base,
                broker_symbol=str(record.get("symbolName") or base),
                digits=digits,
                pip_size=instrument.pip_size,
                #: Per instrument: 100 ounces for gold, 100,000 units for a pair.
                contract_size=instrument.contract_size,
                volume_min=self._volume_lots(
                    record, "minVolume", self.config.min_lot_size
                ),
                volume_max=self._volume_lots(
                    record, "maxVolume", self.config.max_lot_size
                ),
                volume_step=self._volume_lots(
                    record, "stepVolume", self.config.lot_step
                ),
                min_stop_distance=self._minimum_stop(record, digits),
                trade_mode=self._trade_mode(record),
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

    def _lots(self, symbol: str, raw_volume: Any) -> float:
        """Protocol volume cents to lots using the broker's own lot size."""

        lot = self.lot_size_cents(symbol)
        try:
            units = float(raw_volume)
        except (TypeError, ValueError):
            return 0.0
        if not lot or lot <= 0:
            return 0.0
        return round(units / lot, 4)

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
                    volume=self._lots(symbol, record.get("volume", 0)),
                    entry_price=float(record.get("price", 0.0)),
                    stop_price=float(stop) if stop else None,
                    target_price=float(target) if target else None,
                    commission=(
                        None
                        if record.get("commission") is None
                        else float(record["commission"])
                    ),
                    swap=(
                        None if record.get("swap") is None else float(record["swap"])
                    ),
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
                    volume=self._lots(symbol, record.get("volume", 0)),
                    price=float(record.get("price", 0.0)),
                    stop_price=float(stop) if stop else None,
                    target_price=float(target) if target else None,
                )
            )
        return result

    # --- submission ---------------------------------------------------
    def _submit(self, request: OrderRequest) -> OrderResult:
        symbol = request.symbol.strip().upper()
        try:
            payload = encode_new_order(
                request,
                account_id=self._account_id,
                symbol_id=self._symbol_id(symbol),
                lot_size_cents=self.lot_size_cents(symbol),
            )
        except CTraderProtocolError as exc:
            raise BrokerRejected(str(exc), code="PROTOCOL_ERROR") from exc
        try:
            raw = self._backend.send_new_order(payload)
        except CTraderProtocolError as exc:
            # A protocol error is a deterministic refusal from the broker's
            # side of the wire, so it must reach the ledger as a rejection
            # rather than escaping as an unhandled provider error.
            raise BrokerRejected(str(exc), code="PROTOCOL_ERROR") from exc
        return self._result(request, raw)

    def _result(
        self, request: OrderRequest, raw: Mapping[str, Any]
    ) -> OrderResult:
        from app.broker.ctrader_orders import decode_execution_event

        try:
            decoded = decode_execution_event(
                raw, lot_size_cents=self.lot_size_cents(request.symbol)
            )
        except CTraderProtocolError as exc:
            raise BrokerRejected(str(exc), code="PROTOCOL_ERROR") from exc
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
            commission=decoded.get("commission"),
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
        if volume is None:
            # The protocol requires the volume; read it from the broker's own
            # position list instead of guessing or closing "everything".
            for position in self.positions():
                if position.position_id == str(position_id):
                    volume = position.volume
                    break
            if volume is None:
                # A position the adapter filtered out (for example one whose
                # entry price is still 0 immediately after it opens) is still a
                # real broker position: fall back to the unfiltered snapshot so
                # an operator can always flatten the account.
                for row in self._backend.positions():
                    if str(row.get("positionId")) == str(position_id):
                        symbol = self._by_id.get(int(row.get("symbolId", 0)), "")
                        volume = self._lots(symbol, row.get("volume", 0))
                        break
            if volume is None or volume <= 0:
                raise BrokerRejected(
                    f"cTrader has no open position {position_id}",
                    code="NO_POSITION",
                )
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

        try:
            decoded = decode_execution_event(raw)
        except CTraderProtocolError as exc:
            raise BrokerRejected(str(exc), code="PROTOCOL_ERROR") from exc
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
            commission=decoded.get("commission"),
            code=decoded["code"],
            message=decoded["message"],
            raw=raw,
        )

    def order_result(self, client_order_id: str) -> OrderResult | None:
        """The broker's view of an earlier order, for idempotent retries."""

        finder = getattr(self._backend, "order_result", None)
        if finder is None:
            return None
        raw = finder(client_order_id)
        if raw is None:
            return None
        from app.broker.ctrader_orders import decode_execution_event

        try:
            decoded = decode_execution_event(raw)
        except CTraderProtocolError:
            return None
        status: OrderStatus = decoded["status"]
        return OrderResult(
            broker=self.name,
            client_order_id=client_order_id,
            status=status,
            accepted=status in (
                OrderStatus.SUBMITTED,
                OrderStatus.PARTIAL,
                OrderStatus.FILLED,
            ),
            broker_order_id=decoded["broker_order_id"],
            filled_volume=decoded["filled_volume"],
            average_price=decoded["average_price"],
            commission=decoded.get("commission"),
            code=decoded["code"],
            message=decoded["message"],
            raw=raw,
        )

    def trade_history(self, days: int = 7) -> list[TradeRecord]:
        """Realised deals from ``ProtoOADealListReq`` on the orders session.

        cTrader bounds one request to ``DEAL_LIST_MAX_PERIOD_DAYS`` days, so the
        window is clamped here rather than sent to be rejected. Money arrives as
        an int64 scaled by ``moneyDigits``; a row without that scale is reported
        with ``None`` amounts, never a guessed number.
        """

        sender = getattr(self._backend, "deal_list", None)
        if not callable(sender):
            return []
        if not self.is_connected:
            raise BrokerConnectionError(
                "cTrader is not connected; the deal history is unavailable"
            )
        from app.broker.ctrader_orders import (
            DEAL_LIST_MAX_PERIOD_DAYS,
            decode_deal_list_response,
            encode_deal_list_request,
        )

        window = max(1, min(int(days or 1), DEAL_LIST_MAX_PERIOD_DAYS))
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        payload = encode_deal_list_request(
            account_id=self._account_id,
            from_timestamp_ms=now_ms - window * 86_400_000,
            to_timestamp_ms=now_ms,
        )
        raw = sender(payload)
        records: list[TradeRecord] = []
        for decoded in decode_deal_list_response(
            raw, lot_size_for=self._lot_size_for_symbol_id
        ):
            symbol = self._by_id.get(int(decoded["symbol_id"]))
            if symbol is None:
                # A symbol outside this deployment's map is not guessed at.
                continue
            records.append(
                TradeRecord(
                    broker=self.name,
                    position_id=str(decoded["position_id"] or ""),
                    symbol=symbol,
                    side=(
                        OrderSide.BUY
                        if decoded["side"] == "buy"
                        else OrderSide.SELL
                    ),
                    volume=float(decoded["volume"]),
                    price=float(decoded["price"]),
                    profit=decoded["profit"],
                    commission=decoded["commission"],
                    swap=decoded["swap"],
                    fee=decoded["fee"],
                    closed=bool(decoded.get("closed")),
                    closed_at=(
                        None
                        if decoded["time"] is None
                        else datetime.fromtimestamp(float(decoded["time"]), tz=UTC)
                    ),
                    comment=str(decoded["comment"]),
                    raw=dict(decoded.get("raw") or {}),
                )
            )
        return records

    def _lot_size_for_symbol_id(self, symbol_id: int) -> float | None:
        """The broker's own ``lotSize`` for a symbol id, when it was read."""

        symbol = self._by_id.get(int(symbol_id))
        if symbol is None:
            return None
        record = self._broker_specs.get(symbol) or {}
        value = record.get("lotSize")
        try:
            return None if value is None else float(value)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return None
