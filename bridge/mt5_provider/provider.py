"""The provider seam: a protocol, its errors, and a deterministic simulator.

The provider bridge never talks to a vendor API directly. Everything goes through
:class:`ProviderClient`, so:

* a real vendor client (phase P2 of ``docs/MT5_PROVIDER_PLAN.md``) is a new class,
  not a rewrite of the gateway semantics;
* the shipped :class:`SimulatedProvider` makes the whole bridge testable on Linux
  with no account, no network and no vendor — and it is **labelled** simulated in
  ``/health``, never presented as a broker;
* the environment a provider reports is a property of the provider instance, which
  is how the tests prove a mismatch is refused in both directions.

Money rule enforced here, not left to callers: a simulator cannot be told to
carry live (``ProviderSettings.require_usable`` refuses that combination) and no
method of this module accepts a funding request of any kind.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Protocol, Sequence

__all__ = [
    "InvalidArgument",
    "OrderOutcomeUnknown",
    "ProviderClient",
    "ProviderError",
    "ProviderRejected",
    "ProviderUnavailable",
    "SimulatedProvider",
    "SymbolNotAllowed",
]


class ProviderError(RuntimeError):
    """A provider refusal or outage with a stable code and HTTP status."""

    code = "PROVIDER_ERROR"
    status = 502

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status


class ProviderUnavailable(ProviderError):
    code = "PROVIDER_UNAVAILABLE"
    status = 502


class ProviderRejected(ProviderError):
    code = "PROVIDER_REJECTED"
    status = 422


class InvalidArgument(ProviderError):
    code = "INVALID_ARGUMENT"
    status = 422


class SymbolNotAllowed(ProviderError):
    code = "SYMBOL_NOT_ALLOWED"
    status = 422


class OrderOutcomeUnknown(ProviderError):
    """The provider may or may not have accepted the order. Never retried."""

    code = "ORDER_OUTCOME_UNKNOWN"
    status = 502


class ProviderClient(Protocol):
    """What a real vendor client must implement, and nothing else."""

    name: str
    simulated: bool
    custody: str

    def start_session(
        self,
        account_id: str,
        *,
        login: str,
        password: str,
        server: str,
        environment: str,
        live_authorised: bool,
    ) -> dict[str, Any]: ...

    def stop_session(self, account_id: str) -> dict[str, Any]: ...

    def account(self, account_id: str) -> dict[str, Any]: ...

    def symbols(self, account_id: str) -> list[dict[str, Any]]: ...

    def quote(self, account_id: str, symbol: str) -> dict[str, Any]: ...

    def candles(
        self, account_id: str, symbol: str, timeframe: str, count: int
    ) -> list[dict[str, Any]]: ...

    def positions(self, account_id: str) -> list[dict[str, Any]]: ...

    def orders(self, account_id: str) -> list[dict[str, Any]]: ...

    def history(self, account_id: str, days: int) -> list[dict[str, Any]]: ...

    def send(self, account_id: str, payload: Mapping[str, Any]) -> dict[str, Any]: ...

    def modify(
        self,
        account_id: str,
        ticket: int,
        *,
        stop_price: float | None,
        target_price: float | None,
    ) -> dict[str, Any]: ...

    def close(
        self, account_id: str, ticket: int, volume: float | None
    ) -> dict[str, Any]: ...

    def cancel(self, account_id: str, ticket: int) -> dict[str, Any]: ...

    def order_result(
        self, account_id: str, client_order_id: str
    ) -> dict[str, Any] | None: ...

    def health(self) -> dict[str, Any]: ...


#: digits, point, contract size, base price, spread in points, stops level (points)
_SPECS: dict[str, tuple[int, float, float, float, int, int]] = {
    "EURUSD": (5, 0.00001, 100_000.0, 1.10000, 12, 10),
    "GBPUSD": (5, 0.00001, 100_000.0, 1.27000, 16, 10),
    "USDJPY": (3, 0.001, 100_000.0, 155.000, 14, 10),
    "USDCHF": (5, 0.00001, 100_000.0, 0.88000, 18, 10),
    "AUDUSD": (5, 0.00001, 100_000.0, 0.66000, 15, 10),
    "USDCAD": (5, 0.00001, 100_000.0, 1.36000, 17, 10),
    "NZDUSD": (5, 0.00001, 100_000.0, 0.60000, 20, 10),
}

#: Order type strings the application sends (`app/broker/models.py:OrderType`).
#: MT5 pending codes: 2/3 buy/sell limit, 4/5 buy/sell stop.
_PENDING_CODES = {"limit": (2, 3), "stop": (4, 5)}

#: timeframe -> minutes, matching the application's supported set.
_TIMEFRAME_MINUTES = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
    "W1": 10080,
    "MN1": 43200,
}


def _round(value: float, digits: int) -> float:
    return float(round(float(value), int(digits)))


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _Position:
    ticket: int
    symbol: str
    side: str  # "buy" | "sell"
    volume: float
    price_open: float
    sl: float
    tp: float
    comment: str
    magic: int
    time: int


@dataclass
class _Pending:
    ticket: int
    symbol: str
    side: str
    order_type: str  # "limit" | "stop"
    volume: float
    price: float
    sl: float
    tp: float
    comment: str
    magic: int
    time: int


@dataclass
class SimulatedProvider:
    """A deterministic provider for tests, CI and local demos only.

    Every response is labelled ``simulated: true`` by the service's ``/health``.
    Prices do not move, fills are arithmetic, and there is no network. It is a
    **contract exerciser**, not a broker, and ``ProviderSettings.require_usable``
    refuses to let it carry a live session.
    """

    name: str = "simulated"
    simulated: bool = True
    custody: str = "simulated provider (holds nothing; no network)"
    environment: str = "demo"
    server: str = "EGM Securities-Demo"
    balance: float = 10_000.0
    currency: str = "USD"
    leverage: float = 100.0
    symbols_allowed: tuple[str, ...] = ("EURUSD", "GBPUSD")
    #: command -> exception to raise (outage and ambiguity tests)
    fail_on: dict[str, Exception] = field(default_factory=dict)

    _sessions: dict[str, dict[str, Any]] = field(default_factory=dict)
    _positions: dict[str, list[_Position]] = field(default_factory=dict)
    _pending: dict[str, list[_Pending]] = field(default_factory=dict)
    _closed: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    _results: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    _login: dict[str, str] = field(default_factory=dict)
    _next_ticket: int = 5_000

    # --- plumbing ------------------------------------------------------
    def _ticket(self) -> int:
        self._next_ticket += 1
        return self._next_ticket

    def _require(self, account_id: str) -> None:
        if account_id not in self._sessions:
            raise ProviderRejected(
                f"no provider session for {account_id!r}",
                code="SESSION_NOT_FOUND",
                status=404,
            )

    def _raise_injected(self, command: str) -> None:
        failure = self.fail_on.get(command)
        if failure is not None:
            raise failure

    def _spec(self, symbol: str) -> tuple[int, float, float, float, int, int]:
        key = str(symbol or "").strip().upper()
        if key not in self.symbols_allowed:
            raise SymbolNotAllowed(f"{key!r} is not on the provider allow-list")
        if key not in _SPECS:
            # Allowed but unknown instruments get conservative defaults, so the
            # contract can be exercised without inventing a real price.
            return (5, 0.00001, 100_000.0, 1.0, 20, 10)
        return _SPECS[key]

    # --- sessions ------------------------------------------------------
    def start_session(
        self,
        account_id: str,
        *,
        login: str,
        password: str,
        server: str,
        environment: str,
        live_authorised: bool,
    ) -> dict[str, Any]:
        self._raise_injected("start_session")
        # The password is accepted and discarded: the simulator holds nothing.
        del password
        self._sessions[account_id] = {
            "server": server,
            "environment": environment,
            "live_authorised": bool(live_authorised),
        }
        self._login[account_id] = str(login)
        self._positions.setdefault(account_id, [])
        self._pending.setdefault(account_id, [])
        self._closed.setdefault(account_id, [])
        self._results.setdefault(account_id, {})
        return {"account_id": account_id, "state": "RUNNING"}

    def stop_session(self, account_id: str) -> dict[str, Any]:
        self._raise_injected("stop_session")
        self._sessions.pop(account_id, None)
        return {"account_id": account_id, "stopped": True}

    def account(self, account_id: str) -> dict[str, Any]:
        self._raise_injected("account")
        self._require(account_id)
        is_demo = self.environment == "demo"
        return {
            "login": int(self._login.get(account_id) or 0),
            "balance": self.balance,
            "equity": self.balance,
            "margin": 0.0,
            "margin_free": self.balance,
            "margin_level": 0.0,
            "leverage": self.leverage,
            "currency": self.currency,
            "server": self.server,
            "company": "Simulated Provider",
            "name": "Simulated",
            # MT5 trade_mode: 0 = demo, 2 = real. The payload carries both the raw
            # mode and the classification the application verifies.
            "trade_mode": 0 if is_demo else 2,
            "is_demo": is_demo,
            "is_trade_allowed": True,
            "trade_allowed": True,
        }

    # --- symbols and market data --------------------------------------
    def symbols(self, account_id: str) -> list[dict[str, Any]]:
        self._raise_injected("symbols")
        self._require(account_id)
        records: list[dict[str, Any]] = []
        for name in self.symbols_allowed:
            digits, point, contract, _price, spread, stops = self._spec(name)
            records.append(
                {
                    "name": name,
                    "digits": digits,
                    "point": point,
                    "trade_contract_size": contract,
                    "volume_min": 0.01,
                    "volume_max": 100.0,
                    "volume_step": 0.01,
                    "trade_stops_level": stops,
                    "trade_freeze_level": 0,
                    "trade_mode": 4,
                    "spread": spread,
                    "currency_profit": self.currency,
                    "trade_allowed": True,
                }
            )
        return records

    def quote(self, account_id: str, symbol: str) -> dict[str, Any]:
        self._raise_injected("quote")
        self._require(account_id)
        digits, point, _contract, base, spread_points, _stops = self._spec(symbol)
        bid = _round(base, digits)
        ask = _round(base + spread_points * point, digits)
        stamp = int(_now().timestamp())
        return {
            "symbol": symbol.upper(),
            "bid": bid,
            "ask": ask,
            "spread": _round(ask - bid, 8),
            "time": stamp,
            "time_msc": stamp * 1000,
        }

    def candles(
        self, account_id: str, symbol: str, timeframe: str, count: int
    ) -> list[dict[str, Any]]:
        self._raise_injected("candles")
        self._require(account_id)
        digits, point, _contract, base, spread_points, _stops = self._spec(symbol)
        limit = max(1, min(int(count or 300), 5000))
        minutes = _TIMEFRAME_MINUTES.get((timeframe or "").strip().upper())
        if minutes is None:
            raise InvalidArgument(f"unknown timeframe {timeframe!r}")
        step = timedelta(minutes=minutes)
        # The last bar whose close time has passed: an in-progress bar is never
        # presented as a completed candle.
        end = _now().replace(second=0, microsecond=0)
        end = end - timedelta(minutes=end.minute % minutes) - step
        rows: list[dict[str, Any]] = []
        for index in range(limit):
            moment = end - step * (limit - 1 - index)
            wave = math.sin(index / 7.0) * 0.0008 + math.cos(index / 23.0) * 0.0004
            close = _round(base * (1.0 + wave), digits)
            open_ = _round(close * (1.0 - wave / 2.0), digits)
            rows.append(
                {
                    "timestamp": moment.isoformat(),
                    "open": open_,
                    "high": _round(max(open_, close) + 3 * point, digits),
                    "low": _round(min(open_, close) - 3 * point, digits),
                    "close": close,
                    "volume": 100 + (index % 40),
                    "spread": spread_points,
                    "real_volume": 0,
                }
            )
        return rows

    # --- book ----------------------------------------------------------
    def positions(self, account_id: str) -> list[dict[str, Any]]:
        self._raise_injected("positions")
        self._require(account_id)
        digits = _SPECS.get("EURUSD", (5,))[0]
        rows: list[dict[str, Any]] = []
        for row in self._positions.get(account_id, []):
            spec = _SPECS.get(row.symbol, (digits, 0.00001, 100_000.0, 1.0, 10, 10))
            rows.append(
                {
                    "ticket": row.ticket,
                    "symbol": row.symbol,
                    "type": 0 if row.side == "buy" else 1,
                    "volume": row.volume,
                    "price_open": row.price_open,
                    "price_current": row.price_open,
                    "sl": row.sl,
                    "tp": row.tp,
                    "time": row.time,
                    "profit": 0.0,
                    "swap": 0.0,
                    "commission": None,
                    "magic": row.magic,
                    "comment": row.comment,
                }
            )
        return rows

    def orders(self, account_id: str) -> list[dict[str, Any]]:
        self._raise_injected("orders")
        self._require(account_id)
        rows: list[dict[str, Any]] = []
        for row in self._pending.get(account_id, []):
            buy_codes, sell_codes = _PENDING_CODES[row.order_type]
            code = buy_codes if row.side == "buy" else sell_codes
            # Exactly the gateway's ``order_record_dict`` shape: ``type`` is the
            # word the application classifies on, ``type_code`` the terminal's
            # number, and ``side`` the word it maps to BUY/SELL.
            rows.append(
                {
                    "ticket": row.ticket,
                    "symbol": row.symbol,
                    "type": row.order_type,
                    "type_code": code,
                    "side": row.side,
                    "volume_current": row.volume,
                    "volume_initial": row.volume,
                    "price_open": row.price,
                    "sl": row.sl,
                    "tp": row.tp,
                    "time_setup": row.time,
                    "magic": row.magic,
                    "comment": row.comment,
                }
            )
        return rows

    def history(self, account_id: str, days: int) -> list[dict[str, Any]]:
        self._raise_injected("history")
        self._require(account_id)
        span = max(1, min(int(days or 7), 90))
        cutoff = int((_now() - timedelta(days=span)).timestamp())
        rows = [row for row in self._closed.get(account_id, []) if row["time"] >= cutoff]
        rows.sort(key=lambda row: (row["time"], row["ticket"]))
        return rows[-500:]

    # --- orders --------------------------------------------------------
    def send(self, account_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        self._raise_injected("send")
        self._require(account_id)
        symbol = str(payload.get("symbol") or "").upper()
        digits, point, _contract, base, _spread, _stops = self._spec(symbol)
        side = str(payload.get("side") or "buy").lower()
        volume = float(payload.get("volume") or 0.0)
        comment = str(payload.get("comment") or "")
        ticket = self._ticket()
        stamp = int(_now().timestamp())
        if str(payload.get("action") or "deal") == "deal":
            # A market fill is arithmetic, not a simulation of fills: buy at ask,
            # sell at bid, from the deterministic quote.
            quote = self.quote(account_id, symbol)
            price = quote["ask"] if side == "buy" else quote["bid"]
            self._positions.setdefault(account_id, []).append(
                _Position(
                    ticket=ticket,
                    symbol=symbol,
                    side=side,
                    volume=volume,
                    price_open=price,
                    sl=float(payload.get("sl") or 0.0),
                    tp=float(payload.get("tp") or 0.0),
                    comment=comment,
                    magic=int(payload.get("magic") or 770001),
                    time=stamp,
                )
            )
            result = {"retcode": 10009, "order": ticket, "deal": ticket, "volume": volume}
        else:
            order_type = str(payload.get("order_type") or "limit").lower()
            if order_type not in _PENDING_CODES:
                raise InvalidArgument(f"unknown pending order type {order_type!r}")
            price = float(payload.get("price") or 0.0)
            self._pending.setdefault(account_id, []).append(
                _Pending(
                    ticket=ticket,
                    symbol=symbol,
                    side=side,
                    order_type=order_type,
                    volume=volume,
                    price=price,
                    sl=float(payload.get("sl") or 0.0),
                    tp=float(payload.get("tp") or 0.0),
                    comment=comment,
                    magic=int(payload.get("magic") or 770001),
                    time=stamp,
                )
            )
            result = {"retcode": 10008, "order": ticket, "volume": volume}
        result["price"] = float(payload.get("price") or 0.0) or self.quote(
            account_id, symbol
        )["ask" if side == "buy" else "bid"]
        result["comment"] = comment
        client_order_id = str(payload.get("client_order_id") or "")
        if client_order_id:
            self._results.setdefault(account_id, {})[client_order_id] = dict(result)
        return result

    def modify(
        self,
        account_id: str,
        ticket: int,
        *,
        stop_price: float | None,
        target_price: float | None,
    ) -> dict[str, Any]:
        self._raise_injected("modify")
        self._require(account_id)
        for row in self._positions.get(account_id, []):
            if row.ticket == int(ticket):
                if stop_price is not None:
                    row.sl = float(stop_price)
                if target_price is not None:
                    row.tp = float(target_price)
                return {"retcode": 10009, "order": row.ticket}
        raise ProviderRejected(f"no position {ticket}", code="POSITION_NOT_FOUND", status=404)

    def close(
        self, account_id: str, ticket: int, volume: float | None
    ) -> dict[str, Any]:
        self._raise_injected("close")
        self._require(account_id)
        rows = self._positions.get(account_id, [])
        for index, row in enumerate(list(rows)):
            if row.ticket != int(ticket):
                continue
            closing = float(volume or row.volume)
            if closing > row.volume:
                raise InvalidArgument(
                    f"close volume {closing} exceeds the open volume {row.volume}"
                )
            quote = self.quote(account_id, row.symbol)
            exit_price = quote["bid"] if row.side == "buy" else quote["ask"]
            digits, _point, contract, _base, _spread, _stops = self._spec(row.symbol)
            sign = 1.0 if row.side == "buy" else -1.0
            profit = _round(
                (exit_price - row.price_open) * sign * closing * contract, 2
            )
            stamp = int(_now().timestamp())
            # A commission the simulator does not know is None, not 0.0: the
            # application must be able to tell "not published" from "free".
            self._closed.setdefault(account_id, []).append(
                {
                    "ticket": self._ticket(),
                    "order": row.ticket,
                    "position_id": row.ticket,
                    "symbol": row.symbol,
                    "type": 0 if row.side == "buy" else 1,
                    "entry": 1,
                    "volume": closing,
                    "price": exit_price,
                    "profit": profit,
                    "commission": None,
                    "swap": 0.0,
                    "fee": None,
                    "time": stamp,
                    "comment": row.comment,
                    "magic": row.magic,
                }
            )
            if closing >= row.volume:
                rows.pop(index)
            else:
                row.volume = _round(row.volume - closing, 4)
            return {
                "retcode": 10009,
                "order": row.ticket,
                "volume": closing,
                "price": exit_price,
            }
        raise ProviderRejected(f"no position {ticket}", code="POSITION_NOT_FOUND", status=404)

    def cancel(self, account_id: str, ticket: int) -> dict[str, Any]:
        self._raise_injected("cancel")
        self._require(account_id)
        rows = self._pending.get(account_id, [])
        for index, row in enumerate(list(rows)):
            if row.ticket == int(ticket):
                rows.pop(index)
                return {"retcode": 10009, "order": row.ticket}
        raise ProviderRejected(
            f"no pending order {ticket}", code="ORDER_NOT_FOUND", status=404
        )

    def order_result(
        self, account_id: str, client_order_id: str
    ) -> dict[str, Any] | None:
        self._raise_injected("order_result")
        self._require(account_id)
        memory = self._results.get(account_id, {})
        return dict(memory[client_order_id]) if client_order_id in memory else None

    def health(self) -> dict[str, Any]:
        self._raise_injected("health")
        return {
            "provider": self.name,
            "simulated": bool(self.simulated),
            "custody": self.custody,
            "environment": self.environment,
            "sessions": len(self._sessions),
            "transport": "provider",
        }
