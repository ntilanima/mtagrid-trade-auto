"""MetaTrader 5 execution adapter.

MT5 has three ways to reach a terminal, and this module supports all three
behind one :class:`MT5Backend` protocol:

``SimulatedMT5Backend``
    Deterministic in-memory terminal.  It needs no Windows host, no terminal
    and no credentials, so the adapter, the execution engine and the whole
    test suite can run on any platform.  It is the default
    (``MT5_SIMULATED=true``) and it never contacts a broker.

``MT5BridgeBackend``
    JSON-over-HTTP to an MQL5 Expert Advisor bridge, which is the only way to
    reach a terminal from a machine where the Python package cannot run.  The
    Expert Advisor owns the terminal session; this process only sends orders
    and reads state.

``MT5PythonBackend``
    The official ``MetaTrader5`` package.  It is Windows-only, so the import
    is deferred and a failure surfaces as :class:`BrokerUnavailable` instead
    of an ``ImportError`` at start-up.

The adapter never assumes a symbol specification: volumes are normalised and
stops are checked against the broker's own minimum distance before an order
is sent.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from app.broker.base import BrokerAdapter
from app.broker.errors import (
    BrokerConnectionError,
    BrokerError,
    BrokerNotConfigured,
    BrokerRejected,
    BrokerTimeout,
    BrokerUnavailable,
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
from app.market_data.instruments import (
    SUPPORTED_SYMBOLS,
    get_instrument,
    normalise_symbol,
)

__all__ = [
    "MT5Adapter",
    "MT5Backend",
    "MT5BridgeBackend",
    "MT5PythonBackend",
    "SimulatedMT5Backend",
]

logger = logging.getLogger(__name__)

# MetaTrader 5 return codes (subset we can act on).
RETCODE_DONE = 10009
RETCODE_INVALID = 10013
RETCODE_INVALID_VOLUME = 10014
RETCODE_INVALID_STOPS = 10016
RETCODE_MARKET_CLOSED = 10018
RETCODE_NO_MONEY = 10019
RETCODE_TRADE_DISABLED = 10017

RETCODE_MESSAGES = {
    RETCODE_DONE: "Request completed",
    RETCODE_INVALID: "Invalid request",
    RETCODE_INVALID_VOLUME: "Invalid volume",
    RETCODE_INVALID_STOPS: "Invalid stops",
    RETCODE_TRADE_DISABLED: "Trading is disabled for this account",
    RETCODE_MARKET_CLOSED: "Market is closed",
    RETCODE_NO_MONEY: "Not enough money",
}

#: Deterministic reference prices for the simulated terminal.
_SIM_BASE_PRICES: dict[str, float] = {
    "EURUSD": 1.10000,
    "GBPUSD": 1.27000,
    "USDJPY": 148.000,
    "USDCHF": 0.88000,
    "AUDUSD": 0.66000,
    "USDCAD": 1.36000,
    "NZDUSD": 0.61000,
}


class MT5Backend(Protocol):
    """What the adapter needs from a terminal implementation."""

    def connect(self) -> Mapping[str, Any]: ...

    def shutdown(self) -> None: ...

    def account(self) -> Mapping[str, Any]: ...

    def symbols(self) -> list[Mapping[str, Any]]: ...

    def quote(self, broker_symbol: str) -> Mapping[str, Any]: ...

    def positions(self) -> list[Mapping[str, Any]]: ...

    def orders(self) -> list[Mapping[str, Any]]: ...

    def send(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def modify(
        self,
        ticket: int,
        stop: float | None,
        target: float | None,
    ) -> Mapping[str, Any]: ...

    def close(self, ticket: int, volume: float | None) -> Mapping[str, Any]: ...

    def cancel(self, ticket: int) -> Mapping[str, Any]: ...

    def order_result(self, client_order_id: str) -> Mapping[str, Any] | None: ...

    def history(self, days: int) -> list[Mapping[str, Any]]:
        """Closed deals from the last ``days``, for realised cost reporting."""
        ...


def _as_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError):  # pragma: no cover - defensive
        return None


def _optional_money(value: Any) -> float | None:
    """A broker-reported amount, or ``None`` when the broker did not report it.

    This is the difference between "the broker charged nothing" and "the broker
    did not say", and only one of them may be shown as ``0.00``.
    """

    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 2)


class SimulatedMT5Backend:
    """A deterministic in-memory terminal for tests and paper rehearsal.

    It implements MT5's observable behaviour closely enough to exercise the
    adapter: volume steps, partial closes, stop modification, pending orders,
    ``retcode`` results and a failing call for error-path tests.  It never
    opens a socket and never reads a real account.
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
        #: Set to a backend method name to make exactly one call fail.
        self.fail_next: str | None = None
        self._lock = threading.Lock()
        self._next_ticket = 1001
        self._positions: dict[int, dict[str, Any]] = {}
        self._orders: dict[int, dict[str, Any]] = {}
        self._results: dict[str, dict[str, Any]] = {}
        #: Deals produced by closes.  These are *simulation* values — the point
        #: is that the cost plumbing (profit/commission/swap/fee) is exercised
        #: by a backend that answers, not that a broker quoted them.
        self._deals: list[dict[str, Any]] = []
        self._prices: dict[str, float] = {}
        self._symbols = self._build_symbols()

    # --- helpers ------------------------------------------------------
    def _build_symbols(self) -> dict[str, dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        for symbol in SUPPORTED_SYMBOLS:
            instrument = get_instrument(symbol)
            broker_symbol = symbol + (self.config.mt5_symbol_suffix or "")
            records[broker_symbol] = {
                "name": broker_symbol,
                "digits": instrument.digits,
                "point": instrument.pip_size,
                #: The instrument's own lot size, not one global 100,000: gold is
                #: 100 ounces, and a simulated broker advertising 100,000 made
                #: per-account sizing price one gold lot at ~$400M.
                "trade_contract_size": instrument.contract_size,
                "volume_min": self.config.min_lot_size,
                "volume_max": self.config.max_lot_size,
                "volume_step": self.config.lot_step,
                # Five pips is a realistic broker floor; strategies use
                # 1.5 x ATR(14), which is far wider.
                "trade_stops_level": 5,
                "trade_mode": 4,
            }
        return records

    def _maybe_fail(self, operation: str) -> None:
        if self.fail_next == operation:
            self.fail_next = None
            raise BrokerConnectionError(
                f"simulated MT5 {operation} failed after a connection loss"
            )

    def _require_connected(self) -> None:
        if not self.connected:
            raise BrokerConnectionError("the simulated MT5 terminal is not connected")

    def _take_ticket(self) -> int:
        ticket = self._next_ticket
        self._next_ticket += 1
        return ticket

    def price(self, broker_symbol: str) -> float:
        override = self._prices.get(broker_symbol.strip().upper())
        if override is not None:
            return float(override)
        return _SIM_BASE_PRICES.get(
            broker_symbol[:6].upper(), _SIM_BASE_PRICES["EURUSD"]
        )

    def set_price(self, broker_symbol: str, price: float) -> None:
        """Move the simulated quote, to rehearse trade management."""

        self._prices[broker_symbol.strip().upper()] = float(price)

    # --- protocol -----------------------------------------------------
    def connect(self) -> Mapping[str, Any]:
        self._maybe_fail("connect")
        self.connected = True
        return self.account()

    def shutdown(self) -> None:
        self.connected = False

    def health(self) -> Mapping[str, Any]:
        """The simulated terminal is healthy when it is 'connected' in memory."""

        return {
            "state": "simulated",
            "simulated": True,
            "terminal_available": True,
            "authenticated": bool(self.connected),
            "account_verified": True,
            "is_demo": self.environment is Environment.DEMO,
            "trade_allowed": bool(self.connected),
            "detail": "deterministic in-memory terminal; no Windows host is contacted",
        }

    def account(self) -> Mapping[str, Any]:
        self._require_connected()
        unrealised = sum(
            float(record["profit"]) for record in self._positions.values()
        )
        used = sum(
            float(record["volume"]) * 1_000.0 for record in self._positions.values()
        )
        return {
            "login": 5_000_001,
            "balance": self.balance,
            "equity": round(self.balance + unrealised, 2),
            "margin_free": round(max(0.0, self.balance - used), 2),
            "margin": round(used, 2),
            "leverage": 100.0,
            "currency": self.currency,
            "server": "Simulated-Terminal",
            "is_demo": self.environment is Environment.DEMO,
        }

    def symbols(self) -> list[Mapping[str, Any]]:
        return list(self._symbols.values())

    def quote(self, broker_symbol: str) -> Mapping[str, Any]:
        self._require_connected()
        record = self._symbols.get(broker_symbol)
        if record is None:
            raise BrokerRejected(
                f"{broker_symbol} is not available in the simulated terminal"
            )
        pip = float(record["point"])
        bid = self.price(broker_symbol)
        return {
            "bid": round(bid, int(record["digits"])),
            "ask": round(bid + pip, int(record["digits"])),
            "time": datetime.now(timezone.utc).timestamp(),
        }

    def positions(self) -> list[Mapping[str, Any]]:
        self._require_connected()
        with self._lock:
            return [dict(record) for record in self._positions.values()]

    def orders(self) -> list[Mapping[str, Any]]:
        self._require_connected()
        with self._lock:
            return [dict(record) for record in self._orders.values()]

    def send(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        self._maybe_fail("send")
        self._require_connected()
        broker_symbol = str(payload["symbol"])
        record = self._symbols.get(broker_symbol)
        if record is None:
            return {"retcode": RETCODE_INVALID, "comment": "unknown symbol"}

        volume = float(payload["volume"])
        step = float(record["volume_step"])
        if volume < float(record["volume_min"]) or volume > float(record["volume_max"]):
            return {"retcode": RETCODE_INVALID_VOLUME, "comment": "volume out of range"}
        if abs(round(volume / step) * step - volume) > 1e-9:
            return {"retcode": RETCODE_INVALID_VOLUME, "comment": "volume step"}
        if payload.get("sl") is None:
            return {"retcode": RETCODE_INVALID_STOPS, "comment": "no stop loss"}

        with self._lock:
            ticket = self._take_ticket()
            if str(payload.get("action")) == "pending":
                self._orders[ticket] = {
                    "ticket": ticket,
                    "symbol": broker_symbol,
                    "type": str(payload.get("order_type", "limit")),
                    "side": str(payload["side"]),
                    "volume_current": volume,
                    "price_open": float(payload["price"]),
                    "sl": float(payload["sl"]),
                    "tp": None if payload.get("tp") is None else float(payload["tp"]),
                    "time_setup": datetime.now(timezone.utc).timestamp(),
                    "comment": str(payload.get("client_order_id", ""))[:31],
                }
                raw = {
                    "retcode": RETCODE_DONE,
                    "order": ticket,
                    "price": float(payload["price"]),
                    "volume": volume,
                    "comment": "pending order placed",
                }
            else:
                side = str(payload["side"])
                price = float(
                    payload.get("price")
                    or self.quote(broker_symbol)["ask" if side == "buy" else "bid"]
                )
                self._positions[ticket] = {
                    "ticket": ticket,
                    "symbol": broker_symbol,
                    "type": 0 if side == "buy" else 1,
                    "volume": volume,
                    "price_open": price,
                    "sl": float(payload["sl"]),
                    "tp": None if payload.get("tp") is None else float(payload["tp"]),
                    "time": datetime.now(timezone.utc).timestamp(),
                    "profit": 0.0,
                    "comment": str(payload.get("client_order_id", ""))[:31],
                }
                raw = {
                    "retcode": RETCODE_DONE,
                    "order": ticket,
                    "position": ticket,
                    "price": price,
                    "volume": volume,
                    "comment": "market order filled",
                }
            self._results[str(payload.get("client_order_id", ""))] = dict(raw)
        return raw

    def modify(
        self,
        ticket: int,
        stop: float | None,
        target: float | None,
    ) -> Mapping[str, Any]:
        self._maybe_fail("modify")
        self._require_connected()
        with self._lock:
            record = self._positions.get(int(ticket))
            if record is None:
                return {"retcode": RETCODE_INVALID, "comment": "no such position"}
            if stop is not None:
                record["sl"] = float(stop)
            if target is not None:
                record["tp"] = float(target)
            raw = {"retcode": RETCODE_DONE, "comment": "position modified"}
            self._results[f"modify:{ticket}:{record['sl']}"] = dict(raw)
        return raw

    def close(self, ticket: int, volume: float | None) -> Mapping[str, Any]:
        self._maybe_fail("close")
        self._require_connected()
        with self._lock:
            record = self._positions.get(int(ticket))
            if record is None:
                return {"retcode": RETCODE_INVALID, "comment": "no such position"}
            closing = float(record["volume"]) if volume is None else float(volume)
            if closing <= 0 or closing > float(record["volume"]) + 1e-9:
                return {
                    "retcode": RETCODE_INVALID_VOLUME,
                    "comment": "close volume exceeds the position",
                }
            price = self.quote(str(record["symbol"]))["bid"]
            sign = 1 if int(record["type"]) == 0 else -1
            contract = float(
                self._symbols[str(record["symbol"])]["trade_contract_size"]
            )
            profit = round((price - float(record["price_open"])) * sign * closing * contract, 2)
            commission = round(-abs(closing * float(self.config.backtest_commission_per_lot)), 2)
            self._deals.append(
                {
                    "ticket": self._take_ticket(),
                    "position_id": int(ticket),
                    "symbol": str(record["symbol"]),
                    "type": int(record["type"]),
                    "volume": closing,
                    "price": price,
                    "profit": profit,
                    "commission": commission,
                    "swap": 0.0,
                    "fee": 0.0,
                    # MT5 deal entry: 1 = out, i.e. this deal closed the position.
                    "entry": 1,
                    "time": datetime.now(timezone.utc).timestamp(),
                    "comment": "simulated close",
                }
            )
            record["volume"] = round(float(record["volume"]) - closing, 4)
            if record["volume"] <= 0:
                self._positions.pop(int(ticket), None)
            raw = {
                "retcode": RETCODE_DONE,
                "volume": closing,
                "price": price,
                "comment": "position closed",
            }
            self._results[f"close:{ticket}"] = dict(raw)
        return raw

    def cancel(self, ticket: int) -> Mapping[str, Any]:
        self._require_connected()
        with self._lock:
            record = self._orders.pop(int(ticket), None)
            if record is None:
                return {"retcode": RETCODE_INVALID, "comment": "no such order"}
            raw = {"retcode": RETCODE_DONE, "comment": "order cancelled"}
            self._results[f"cancel:{ticket}"] = dict(raw)
        return raw

    def order_result(self, client_order_id: str) -> Mapping[str, Any] | None:
        return self._results.get(client_order_id)

    def history(self, days: int) -> list[Mapping[str, Any]]:
        cutoff = datetime.now(timezone.utc).timestamp() - max(1, int(days)) * 86_400
        with self._lock:
            return [dict(deal) for deal in self._deals if float(deal["time"]) >= cutoff]


class MT5BridgeBackend:
    """JSON over HTTP to an MQL5 Expert Advisor bridge.

    The Expert Advisor owns the terminal session: this backend never handles
    the account password, only the short-lived bridge token.  Connection
    failures and 5xx responses are retried with exponential backoff, and every
    failure surfaces as a broker error instead of a fabricated fill.
    """

    def __init__(self, config: Settings | None = None) -> None:
        self.config = config or settings
        if not self.config.mt5_bridge_url:
            raise BrokerNotConfigured(
                "MT5_BRIDGE_URL is required for the Expert Advisor bridge"
            )

    def _headers(self) -> dict[str, str]:
        token = self.config.mt5_bridge_token.get_secret_value()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None = None,
        *,
        attempts: int | None = None,
    ) -> Any:
        import time

        import httpx

        url = self.config.mt5_bridge_url.rstrip("/") + path
        timeout = float(self.config.mt5_timeout_seconds)
        # A health probe must answer now, not after three backoff sleeps; every
        # other call keeps the configured retry budget.
        tries = (
            int(self.config.mt5_max_retries) + 1
            if attempts is None
            else max(1, int(attempts))
        )
        last_error = "unknown error"

        for attempt in range(tries):
            try:
                response = httpx.request(
                    method,
                    url,
                    json=None if payload is None else dict(payload),
                    headers=self._headers(),
                    timeout=timeout,
                )
            except httpx.TimeoutException as exc:
                last_error = f"timeout after {timeout:.0f}s"
                if attempt == tries - 1:
                    raise BrokerTimeout(f"MT5 bridge {last_error}") from exc
            except httpx.HTTPError as exc:
                last_error = f"connection error ({type(exc).__name__})"
                if attempt == tries - 1:
                    raise BrokerConnectionError(
                        f"MT5 bridge unreachable: {last_error}"
                    ) from exc
            else:
                if response.status_code in (401, 403):
                    raise BrokerNotConfigured(
                        "the MT5 bridge rejected the token"
                    )
                if response.status_code >= 500:
                    last_error = f"server error {response.status_code}"
                    if attempt == tries - 1:
                        raise BrokerUnavailable(
                            f"MT5 bridge failed: {last_error}"
                        )
                elif response.status_code >= 400:
                    detail = "request rejected"
                    try:
                        detail = str(response.json().get("detail", detail))
                    except ValueError:  # pragma: no cover - defensive
                        pass
                    raise BrokerRejected(detail, code="MT5_BRIDGE_REJECTED")
                else:
                    try:
                        return response.json()
                    except ValueError as exc:  # pragma: no cover - defensive
                        raise BrokerUnavailable(
                            "the MT5 bridge returned a non-JSON response"
                        ) from exc
            time.sleep(min(8.0, 0.5 * (2**attempt)))
        raise BrokerUnavailable(  # pragma: no cover - loop always returns or raises
            f"MT5 bridge failed: {last_error}"
        )

    def connect(self) -> Mapping[str, Any]:
        return self._request("POST", "/connect", {})

    def shutdown(self) -> None:
        self._request("POST", "/disconnect", {})

    def account(self) -> Mapping[str, Any]:
        return self._request("GET", "/account")

    def symbols(self) -> list[Mapping[str, Any]]:
        return list(self._request("GET", "/symbols"))

    def quote(self, broker_symbol: str) -> Mapping[str, Any]:
        return self._request("GET", f"/quote?symbol={broker_symbol}")

    def positions(self) -> list[Mapping[str, Any]]:
        return list(self._request("GET", "/positions"))

    def orders(self) -> list[Mapping[str, Any]]:
        return list(self._request("GET", "/orders"))

    def send(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._request("POST", "/order", payload)

    def modify(
        self, ticket: int, stop: float | None, target: float | None
    ) -> Mapping[str, Any]:
        return self._request(
            "POST",
            "/modify",
            {"ticket": ticket, "sl": stop, "tp": target},
        )

    def close(self, ticket: int, volume: float | None) -> Mapping[str, Any]:
        return self._request(
            "POST", "/close", {"ticket": ticket, "volume": volume}
        )

    def cancel(self, ticket: int) -> Mapping[str, Any]:
        return self._request("POST", "/cancel", {"ticket": ticket})

    def order_result(self, client_order_id: str) -> Mapping[str, Any] | None:
        try:
            return self._request("GET", f"/order/{client_order_id}")
        except BrokerRejected:
            return None

    def history(self, days: int) -> list[Mapping[str, Any]]:
        payload = self._request("GET", f"/history?days={max(1, int(days))}")
        return list(payload or [])

    def health(self) -> Mapping[str, Any]:
        """Ask the bridge what it can see. One attempt: a probe must be prompt.

        The bridge answers with the state vocabulary the console renders, so an
        unreachable bridge, a dead terminal, a logged-out terminal and a live
        account are four different answers instead of one "disconnected".
        """

        try:
            payload = self._request("GET", "/health", attempts=1)
        except BrokerError as exc:
            return {
                "state": "bridge_unreachable",
                "bridge_reachable": False,
                "terminal_available": False,
                "authenticated": False,
                "account_verified": False,
                "is_demo": None,
                "trade_allowed": False,
                "detail": str(exc),
                "code": exc.code,
            }
        data: dict[str, Any] = dict(payload) if isinstance(payload, Mapping) else {}
        data.setdefault("state", "unknown")
        data["bridge_reachable"] = True
        return data



class MT5PythonBackend:
    """The official Windows-only ``MetaTrader5`` package.

    The import is deferred so importing this module works on Linux; the
    integration itself needs a Windows host with a running terminal.  The
    account password is passed to ``initialize`` and never logged.
    """

    def __init__(self, config: Settings | None = None) -> None:
        self.config = config or settings
        self._mt5: Any = None
        self.initialised = False

    def _module(self) -> Any:
        if self._mt5 is not None:
            return self._mt5
        try:
            import MetaTrader5 as mt5  # noqa: N813 - official module name
        except ImportError as exc:
            raise BrokerUnavailable(
                "The MetaTrader5 Python package is Windows-only. Run this on a "
                "Windows host with a terminal, or set MT5_BRIDGE_URL to use the "
                "MQL5 Expert Advisor bridge."
            ) from exc
        self._mt5 = mt5
        return mt5

    def connect(self) -> Mapping[str, Any]:
        mt5 = self._module()
        cfg = self.config
        if not (cfg.mt5_login and cfg.mt5_password.get_secret_value() and cfg.mt5_server):
            raise BrokerNotConfigured(
                "MT5_LOGIN, MT5_PASSWORD and MT5_SERVER are required"
            )
        kwargs: dict[str, Any] = {
            "login": int(cfg.mt5_login),
            "password": cfg.mt5_password.get_secret_value(),
            "server": cfg.mt5_server,
            "timeout": int(float(cfg.mt5_timeout_seconds) * 1000),
        }
        if cfg.mt5_terminal_path:
            kwargs["path"] = cfg.mt5_terminal_path
        if not mt5.initialize(**kwargs):
            raise BrokerConnectionError(
                f"MT5 initialize failed: {mt5.last_error()}"
            )
        self.initialised = True
        info = mt5.account_info()
        if info is None:
            raise BrokerConnectionError(
                "MT5 initialized but returned no account info; check the login"
            )
        return info._asdict()

    def shutdown(self) -> None:
        mt5 = self._module()
        mt5.shutdown()
        self.initialised = False

    def account(self) -> Mapping[str, Any]:
        mt5 = self._module()
        info = mt5.account_info()
        if info is None:
            raise BrokerConnectionError("MT5 returned no account info")
        return info._asdict()

    def symbols(self) -> list[Mapping[str, Any]]:
        mt5 = self._module()
        records = mt5.symbols_get() or []
        return [record._asdict() for record in records]

    def quote(self, broker_symbol: str) -> Mapping[str, Any]:
        mt5 = self._module()
        tick = mt5.symbol_info_tick(broker_symbol)
        if tick is None:
            raise BrokerConnectionError(
                f"MT5 returned no tick for {broker_symbol}"
            )
        return {"bid": tick.bid, "ask": tick.ask, "time": tick.time}

    def positions(self) -> list[Mapping[str, Any]]:
        mt5 = self._module()
        return [record._asdict() for record in (mt5.positions_get() or [])]

    def orders(self) -> list[Mapping[str, Any]]:
        mt5 = self._module()
        return [record._asdict() for record in (mt5.orders_get() or [])]

    def send(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        mt5 = self._module()
        side = str(payload["side"])
        broker_symbol = str(payload["symbol"])
        client_order_id = str(payload.get("client_order_id", ""))[:31]

        if str(payload.get("action")) == "pending":
            kind = str(payload.get("order_type", "limit"))
            if kind == "limit":
                order_type = (
                    mt5.ORDER_TYPE_BUY_LIMIT
                    if side == "buy"
                    else mt5.ORDER_TYPE_SELL_LIMIT
                )
            else:
                order_type = (
                    mt5.ORDER_TYPE_BUY_STOP
                    if side == "buy"
                    else mt5.ORDER_TYPE_SELL_STOP
                )
            request = {
                "action": mt5.TRADE_ACTION_PENDING,
                "symbol": broker_symbol,
                "volume": float(payload["volume"]),
                "type": order_type,
                "price": float(payload["price"]),
                "sl": float(payload["sl"]),
                "magic": int(self.config.mt5_magic),
                "comment": client_order_id,
                "type_time": mt5.ORDER_TIME_GTC,
            }
            if payload.get("tp") is not None:
                request["tp"] = float(payload["tp"])
        else:
            tick = self.quote(broker_symbol)
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": broker_symbol,
                "volume": float(payload["volume"]),
                "type": (
                    mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL
                ),
                "price": float(tick["ask"] if side == "buy" else tick["bid"]),
                "sl": float(payload["sl"]),
                "deviation": int(self.config.mt5_deviation_points),
                "magic": int(self.config.mt5_magic),
                "comment": client_order_id,
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": mt5.ORDER_FILLING_IOC,
            }
            if payload.get("tp") is not None:
                request["tp"] = float(payload["tp"])

        result = mt5.order_send(request)
        if result is None:
            raise BrokerConnectionError(
                f"MT5 order_send returned no result: {mt5.last_error()}"
            )
        return result._asdict()

    def modify(
        self, ticket: int, stop: float | None, target: float | None
    ) -> Mapping[str, Any]:
        mt5 = self._module()
        request: dict[str, Any] = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": int(ticket),
            "magic": int(self.config.mt5_magic),
        }
        if stop is not None:
            request["sl"] = float(stop)
        if target is not None:
            request["tp"] = float(target)
        result = mt5.order_send(request)
        if result is None:
            raise BrokerConnectionError("MT5 modify returned no result")
        return result._asdict()

    def close(self, ticket: int, volume: float | None) -> Mapping[str, Any]:
        mt5 = self._module()
        positions = mt5.positions_get(ticket=int(ticket))
        if not positions:
            raise BrokerRejected(f"MT5 has no position {ticket}", code="NO_POSITION")
        position = positions[0]
        tick = self.quote(position.symbol)
        side = "buy" if position.type == mt5.POSITION_TYPE_BUY else "sell"
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "position": int(ticket),
            "symbol": position.symbol,
            "volume": float(volume or position.volume),
            "type": (
                mt5.ORDER_TYPE_SELL if side == "buy" else mt5.ORDER_TYPE_BUY
            ),
            "price": float(tick["bid"] if side == "buy" else tick["ask"]),
            "deviation": int(self.config.mt5_deviation_points),
            "magic": int(self.config.mt5_magic),
            "comment": "close",
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        if result is None:
            raise BrokerConnectionError("MT5 close returned no result")
        return result._asdict()

    def cancel(self, ticket: int) -> Mapping[str, Any]:
        mt5 = self._module()
        request = {"action": mt5.TRADE_ACTION_REMOVE, "order": int(ticket)}
        result = mt5.order_send(request)
        if result is None:
            raise BrokerConnectionError("MT5 cancel returned no result")
        return result._asdict()

    def order_result(self, client_order_id: str) -> Mapping[str, Any] | None:
        mt5 = self._module()
        orders = mt5.history_orders_get(comment=client_order_id) or []
        if not orders:
            return None
        record = orders[-1]._asdict()
        record.setdefault("retcode", RETCODE_DONE)
        return record

    def history(self, days: int) -> list[Mapping[str, Any]]:
        mt5 = self._module()
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=max(1, int(days)))
        deals = mt5.history_deals_get(start, end) or []
        return [record._asdict() for record in deals]

    def health(self) -> Mapping[str, Any]:
        """Same state vocabulary as the bridge, computed in-process."""

        payload: dict[str, Any] = {
            "state": "terminal_unavailable",
            "terminal_available": False,
            "authenticated": False,
            "account_verified": False,
            "is_demo": None,
            "trade_allowed": False,
            "detail": None,
        }
        try:
            mt5 = self._module()
        except BrokerError as exc:
            payload["detail"] = str(exc)
            return payload
        payload["terminal_available"] = True
        try:
            info = mt5.account_info()
        except Exception as exc:  # pragma: no cover - terminal crashed
            payload["detail"] = f"account_info failed: {type(exc).__name__}"
            return payload
        if info is None:
            payload["state"] = "not_authenticated"
            payload["detail"] = (
                f"the terminal is running but no account is logged in "
                f"(last_error={mt5.last_error()})"
            )
            return payload
        raw = info._asdict() if hasattr(info, "_asdict") else dict(info)
        is_demo = raw.get("trade_mode") == 0 if raw.get("trade_mode") is not None else None
        # AM-2: which environment this deployment declared.  A live account is
        # only "verified" when the declaration says live *and* the conjunction
        # permits real money; otherwise it is the refusal it has always been.
        declared_live = str(self.config.mt5_environment).strip().lower() == "live"
        permitted_live = declared_live and self.config.live_trading_permitted
        matches = (is_demo is True and not declared_live) or (
            is_demo is False and permitted_live
        )
        payload.update(
            {
                "authenticated": True,
                "is_demo": is_demo,
                "declared_environment": "live" if declared_live else "demo",
                "account_verified": bool(matches),
                "trade_allowed": bool(matches) and bool(self.initialised),
                "state": (
                    ("connected" if self.initialised else "authenticated")
                    if matches
                    else "live_account_refused"
                    if is_demo is False
                    else "account_mismatch"
                ),
                "currency": raw.get("currency"),
            }
        )
        if not matches:
            if is_demo is None:
                payload["detail"] = (
                    "the terminal did not report whether the account is demo or "
                    "live; an unverified environment is refused"
                )
            elif is_demo is False:
                payload["detail"] = (
                    "the terminal is logged into a live account but this "
                    "deployment does not permit live trading"
                )
            else:
                payload["detail"] = (
                    "the terminal is logged into a demo account but this "
                    "deployment declared the live environment"
                )
        return payload



class MT5Adapter(BrokerAdapter):
    """MetaTrader 5 adapter over any :class:`MT5Backend`."""

    name = "mt5"
    SUPPORTS_ORDER_SUBMISSION = True

    def __init__(
        self,
        config: Settings | None = None,
        backend: MT5Backend | None = None,
    ) -> None:
        self.config = config or settings
        self._backend = backend or self._build_backend()
        self._account: AccountInfo | None = None
        self._by_broker: dict[str, str] = {}

    def _build_backend(self) -> MT5Backend:
        """Pick a backend, preferring the simulated terminal by default."""

        if self.config.mt5_simulated:
            return SimulatedMT5Backend(self.config)
        if self.config.mt5_bridge_url:
            return MT5BridgeBackend(self.config)
        return MT5PythonBackend(self.config)

    # --- connection ---------------------------------------------------
    @property
    def environment(self) -> Environment:
        if self._account is not None:
            return self._account.environment
        return (
            Environment.DEMO
            if self.config.execution_environment == "demo"
            else Environment.LIVE
        )

    @property
    def is_connected(self) -> bool:
        return self._account is not None

    def _account_from(self, raw: Mapping[str, Any]) -> AccountInfo:
        return AccountInfo(
            broker=self.name,
            account_id=str(raw.get("login", "")),
            currency=str(raw.get("currency", "USD")),
            balance=float(raw.get("balance", 0.0)),
            equity=float(raw.get("equity", 0.0)),
            margin_available=float(raw.get("margin_free", 0.0)),
            margin_used=float(raw.get("margin", 0.0)),
            leverage=float(raw.get("leverage", 0.0)),
            environment=(
                Environment.DEMO if raw.get("is_demo", True) else Environment.LIVE
            ),
            is_demo=bool(raw.get("is_demo", True)),
            server=str(raw.get("server", "")),
        )

    def connect(self) -> AccountInfo:
        raw = self._backend.connect()
        self._account = self._account_from(raw)
        # Cached so a failed re-read cannot change the reported environment.
        self._by_broker = {
            symbol + (self.config.mt5_symbol_suffix or ""): symbol
            for symbol in SUPPORTED_SYMBOLS
        }
        logger.info(
            "Connected to MT5",
            extra={
                "event": "mt5_connect",
                "broker": self.name,
                "environment": self._account.environment.value,
                "account": self._account.masked_account,
            },
        )
        return self._account

    def disconnect(self) -> None:
        self._backend.shutdown()
        self._account = None

    def health(self) -> dict[str, Any]:
        """Merge the backend's diagnostics with this process's own state.

        ``state`` is one of ``simulated``, ``bridge_unreachable``,
        ``terminal_unavailable``, ``not_authenticated``, ``live_account_refused``,
        ``account_mismatch``, ``authenticated``, ``connected`` or ``disconnected``.
        ``healthy`` is true only when *this* process holds a connected adapter
        whose account the terminal has verified as the environment the deployment
        declared — a running process is not a healthy broker.
        """

        if self.config.mt5_simulated:
            return {
                "broker": self.name,
                "state": "simulated",
                "simulated": True,
                "bridge_configured": False,
                "connected": bool(self.is_connected),
                "healthy": bool(self.is_connected),
                "environment": self.environment.value,
                "terminal_available": True,
                "authenticated": bool(self.is_connected),
                "account_verified": True,
                "is_demo": self.environment is Environment.DEMO,
                "trade_allowed": bool(self.is_connected),
                "detail": "the simulated terminal is in use; no Windows host is contacted",
            }

        detail: dict[str, Any] = {}
        getter = getattr(self._backend, "health", None)
        if callable(getter):
            try:
                detail = dict(getter())
            except Exception as exc:  # pragma: no cover - defensive
                detail = {
                    "state": "unknown",
                    "detail": f"health probe failed: {type(exc).__name__}",
                }
        connected = bool(self.is_connected)
        state = str(detail.get("state") or ("disconnected" if not connected else "connected"))
        # AM-2: a verified live account is healthy when this deployment declared
        # and permits live trading; only an *unpermitted* live account is the
        # `live_account_refused` failure it used to always be.
        declared_live = str(self.config.mt5_environment).strip().lower() == "live"
        permits_live = declared_live and self.config.live_trading_permitted
        is_demo = detail.get("is_demo")
        environment_ok = is_demo is not False or permits_live
        if is_demo is True and declared_live:
            environment_ok = False
        verified = environment_ok and bool(detail.get("account_verified", True))
        unhealthy_states = {
            "bridge_unreachable",
            "terminal_unavailable",
            "not_authenticated",
            "live_account_refused",
            "account_mismatch",
            "unknown",
        }
        healthy = connected and verified and state not in unhealthy_states
        payload = dict(detail)
        payload.update(
            {
                "broker": self.name,
                "state": "disconnected" if not connected and state == "connected" else state,
                "simulated": False,
                "bridge_configured": bool(self.config.mt5_bridge_url),
                "connected": connected,
                "healthy": healthy,
                "environment": self.environment.value,
            }
        )
        return payload

    # --- discovery ----------------------------------------------------
    def account_info(self) -> AccountInfo:
        if self._account is None:
            raise BrokerConnectionError("MT5 is not connected")
        return self._account

    def refresh_account(self) -> AccountInfo:
        """Re-read balance and equity.

        ``account_info`` is the snapshot taken when the account connected; a
        closed position changes the balance, so anything that measures realised
        P&L has to ask the terminal again.
        """

        if self._account is None:
            raise BrokerConnectionError("MT5 is not connected")
        self._account = self._account_from(self._backend.account())
        return self._account

    def instruments(self) -> dict[str, InstrumentSpec]:
        suffix = self.config.mt5_symbol_suffix or ""
        available = {str(record.get("name", "")): record for record in self._backend.symbols()}
        specs: dict[str, InstrumentSpec] = {}
        for symbol in SUPPORTED_SYMBOLS:
            broker_symbol = symbol + suffix
            record = available.get(broker_symbol)
            if record is None:
                # Symbol not offered on this account; the adapter reports it
                # as absent instead of inventing a contract specification.
                continue
            instrument = get_instrument(symbol)
            point = float(record.get("point", instrument.pip_size))
            stops_level = float(record.get("trade_stops_level", 0) or 0)
            specs[symbol] = InstrumentSpec(
                broker=self.name,
                symbol=symbol,
                broker_symbol=broker_symbol,
                digits=int(record.get("digits", instrument.digits)),
                pip_size=instrument.pip_size,
                contract_size=float(
                    record.get("trade_contract_size", self.config.contract_size)
                ),
                volume_min=float(record.get("volume_min", self.config.min_lot_size)),
                volume_max=float(record.get("volume_max", self.config.max_lot_size)),
                volume_step=float(record.get("volume_step", self.config.lot_step)),
                min_stop_distance=round(stops_level * point, 8),
                trade_mode=(
                    "full" if int(record.get("trade_mode", 4)) == 4 else "close_only"
                ),
            )
        return specs

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        result: dict[str, Quote] = {}
        specs = self.instruments()
        for symbol in symbols:
            key = normalise_symbol(symbol)
            spec = specs.get(key)
            if spec is None:
                continue
            raw = self._backend.quote(spec.broker_symbol)
            result[key] = Quote(
                symbol=key,
                bid=float(raw["bid"]),
                ask=float(raw["ask"]),
                time=_as_datetime(raw.get("time")) or datetime.now(timezone.utc),
            )
        return result

    def positions(self) -> list[Position]:
        result: list[Position] = []
        for record in self._backend.positions():
            broker_symbol = str(record.get("symbol", ""))
            symbol = self._by_broker.get(broker_symbol)
            if symbol is None:
                continue
            stop = record.get("sl")
            target = record.get("tp")
            result.append(
                Position(
                    broker=self.name,
                    position_id=str(record.get("ticket", "")),
                    symbol=symbol,
                    side=(
                        OrderSide.BUY if int(record.get("type", 0)) == 0 else OrderSide.SELL
                    ),
                    volume=float(record.get("volume", 0.0)),
                    entry_price=float(record.get("price_open", 0.0)),
                    stop_price=float(stop) if stop else None,
                    target_price=float(target) if target else None,
                    opened_at=_as_datetime(record.get("time")),
                    unrealised_pnl=float(record.get("profit", 0.0)),
                    commission=_optional_money(record.get("commission")),
                    swap=_optional_money(record.get("swap")),
                    comment=str(record.get("comment", "")),
                )
            )
        return result

    def pending_orders(self) -> list[PendingOrder]:
        result: list[PendingOrder] = []
        for record in self._backend.orders():
            broker_symbol = str(record.get("symbol", ""))
            symbol = self._by_broker.get(broker_symbol)
            if symbol is None:
                continue
            stop = record.get("sl")
            target = record.get("tp")
            raw_type = str(record.get("type", "limit"))
            result.append(
                PendingOrder(
                    broker=self.name,
                    order_id=str(record.get("ticket", "")),
                    symbol=symbol,
                    side=(
                        OrderSide.BUY
                        if str(record.get("side", "buy")) == "buy"
                        else OrderSide.SELL
                    ),
                    order_type=(
                        OrderType.STOP if "stop" in raw_type.lower() else OrderType.LIMIT
                    ),
                    volume=float(record.get("volume_current", 0.0)),
                    price=float(record.get("price_open", 0.0)),
                    stop_price=float(stop) if stop else None,
                    target_price=float(target) if target else None,
                    created_at=_as_datetime(record.get("time_setup")),
                    comment=str(record.get("comment", "")),
                )
            )
        return result

    # --- submission ---------------------------------------------------
    def _submit(self, request: OrderRequest) -> OrderResult:
        spec = self.instrument(request.symbol)
        volume = spec.normalise_volume(request.volume)
        payload: dict[str, Any] = {
            "action": (
                "deal" if request.order_type is OrderType.MARKET else "pending"
            ),
            "order_type": (
                "limit" if request.order_type is OrderType.LIMIT else "stop"
            ),
            "symbol": spec.broker_symbol,
            "side": request.side.value,
            "volume": volume,
            "price": (
                None if request.price is None else spec.normalise_price(request.price)
            ),
            "sl": spec.normalise_price(request.stop_price),
            "tp": (
                None
                if request.target_price is None
                else spec.normalise_price(request.target_price)
            ),
            "client_order_id": request.client_order_id,
            "comment": (request.comment or request.strategy)[:31],
        }
        raw = self._backend.send(payload)
        return self._result(request, raw, volume)

    def _result(
        self,
        request: OrderRequest,
        raw: Mapping[str, Any],
        volume: float,
    ) -> OrderResult:
        retcode = int(raw.get("retcode", 0))
        message = str(
            raw.get("comment") or RETCODE_MESSAGES.get(retcode, "unknown retcode")
        )
        if retcode != RETCODE_DONE:
            return OrderResult(
                broker=self.name,
                client_order_id=request.client_order_id,
                status=OrderStatus.REJECTED,
                accepted=False,
                code=str(retcode),
                message=message,
                raw=raw,
            )

        broker_order_id = raw.get("position") or raw.get("order")
        if request.order_type is OrderType.MARKET:
            return OrderResult(
                broker=self.name,
                client_order_id=request.client_order_id,
                status=OrderStatus.FILLED,
                accepted=True,
                broker_order_id=(
                    None if broker_order_id is None else str(broker_order_id)
                ),
                filled_volume=float(raw.get("volume", volume)),
                average_price=(
                    None if raw.get("price") is None else float(raw["price"])
                ),
                code=str(retcode),
                message=message,
                raw=raw,
            )
        return OrderResult(
            broker=self.name,
            client_order_id=request.client_order_id,
            status=OrderStatus.SUBMITTED,
            accepted=True,
            broker_order_id=None if broker_order_id is None else str(broker_order_id),
            code=str(retcode),
            message=message,
            raw=raw,
        )

    def modify_position(
        self,
        position_id: str,
        *,
        stop_price: float | None = None,
        target_price: float | None = None,
    ) -> OrderResult:
        if stop_price is None and target_price is None:
            raise ValueError("modify_position needs a stop or a target")
        raw = self._backend.modify(
            int(position_id),
            None if stop_price is None else float(stop_price),
            None if target_price is None else float(target_price),
        )
        return self._modification_result(position_id, raw, "modify")

    def close_position(
        self, position_id: str, volume: float | None = None
    ) -> OrderResult:
        raw = self._backend.close(int(position_id), volume)
        return self._modification_result(position_id, raw, "close")

    def cancel_order(self, order_id: str) -> OrderResult:
        raw = self._backend.cancel(int(order_id))
        retcode = int(raw.get("retcode", 0))
        return OrderResult(
            broker=self.name,
            client_order_id=f"cancel:{order_id}",
            status=(
                OrderStatus.CANCELLED
                if retcode == RETCODE_DONE
                else OrderStatus.REJECTED
            ),
            accepted=retcode == RETCODE_DONE,
            broker_order_id=str(order_id),
            code=str(retcode),
            message=str(raw.get("comment", "")),
            raw=raw,
        )

    def _modification_result(
        self, position_id: str, raw: Mapping[str, Any], action: str
    ) -> OrderResult:
        retcode = int(raw.get("retcode", 0))
        accepted = retcode == RETCODE_DONE
        return OrderResult(
            broker=self.name,
            client_order_id=f"{action}:{position_id}",
            status=OrderStatus.FILLED if accepted else OrderStatus.REJECTED,
            accepted=accepted,
            broker_order_id=str(position_id),
            filled_volume=float(raw.get("volume", 0.0) or 0.0),
            average_price=(
                None if raw.get("price") is None else float(raw["price"])
            ),
            code=str(retcode),
            message=str(
                raw.get("comment") or RETCODE_MESSAGES.get(retcode, "unknown")
            ),
            raw=raw,
        )

    def order_result(self, client_order_id: str) -> OrderResult | None:
        raw = self._backend.order_result(client_order_id)
        if raw is None:
            return None
        retcode = int(raw.get("retcode", RETCODE_DONE))
        return OrderResult(
            broker=self.name,
            client_order_id=client_order_id,
            status=(
                OrderStatus.FILLED
                if retcode == RETCODE_DONE
                else OrderStatus.REJECTED
            ),
            accepted=retcode == RETCODE_DONE,
            broker_order_id=(
                None
                if raw.get("order") is None and raw.get("position") is None
                else str(raw.get("position") or raw.get("order"))
            ),
            filled_volume=float(raw.get("volume", 0.0) or 0.0),
            average_price=(
                None if raw.get("price") is None else float(raw["price"])
            ),
            code=str(retcode),
            message=str(raw.get("comment", "")),
            raw=raw,
        )

    # --- realised costs -------------------------------------------------
    def trade_history(self, days: int = 7) -> list[TradeRecord]:
        """Closed deals the terminal reported, newest last.

        This is the only honest source of realised commission/swap/profit: an
        ``order_send`` result carries none of them. A backend that cannot
        answer returns nothing, and the caller keeps ``None`` rather than a
        fabricated zero.
        """

        getter = getattr(self._backend, "history", None)
        if not callable(getter):
            return []
        try:
            raw_records = getter(days) or []
        except BrokerError:
            raise
        records: list[TradeRecord] = []
        for raw in raw_records:
            record = self._trade_record(raw)
            if record is not None:
                records.append(record)
        return records

    def _trade_record(self, raw: Mapping[str, Any]) -> TradeRecord | None:
        broker_symbol = str(raw.get("symbol", "")).upper()
        symbol = self._by_broker.get(broker_symbol, broker_symbol)
        if not symbol:
            return None
        try:
            volume = float(raw.get("volume") or 0.0)
            price = float(raw.get("price") or 0.0)
        except (TypeError, ValueError):
            return None
        if volume <= 0 or price <= 0:
            return None
        return TradeRecord(
            broker=self.name,
            position_id=str(
                raw.get("position_id")
                or raw.get("position")
                or raw.get("ticket")
                or ""
            ),
            symbol=symbol,
            side=(
                OrderSide.BUY
                if int(raw.get("type", 0) or 0) in (0, 2, 4, 6)
                else OrderSide.SELL
            ),
            volume=volume,
            price=price,
            profit=_optional_money(raw.get("profit")),
            commission=_optional_money(raw.get("commission")),
            swap=_optional_money(raw.get("swap")),
            fee=_optional_money(raw.get("fee")),
            # MT5 marks the deal's entry: 0 = in, 1 = out, 2 = in/out, 3 = out
            # by. Only the closing legs count towards a position's realised
            # costs, otherwise the round trip is counted twice.
            closed=int(raw.get("entry", 0) or 0) in (1, 3),
            closed_at=_as_datetime(raw.get("time")),
            comment=str(raw.get("comment", "")),
        )

