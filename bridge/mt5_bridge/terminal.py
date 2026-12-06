"""The terminal layer: every MetaTrader 5 call the bridge makes.

Design rules this module follows, because they are the difference between a
bridge that can be trusted with money and one that merely does not crash today:

* **The module is injected.** ``MT5Terminal(settings, module=fake)`` lets the
  whole adapter be tested on Linux; the real ``MetaTrader5`` package is imported
  lazily and only inside :meth:`MT5Terminal._module`.
* **One environment, verified in both directions.** :meth:`MT5Terminal.connect`
  verifies the login *and* that the account's trade mode matches the environment
  this session declared: a demo declaration must find a demo account, and a live
  declaration (allowed only when ``MT5_BRIDGE_ALLOW_LIVE`` is set on this host)
  must find a real one. Every operation that can change broker state re-checks
  it, so a terminal that is switched to a different kind of account mid-session
  is refused rather than obeyed.
* **An accepted request is not a position.** A market order is confirmed by
  reading the resulting position back from the terminal; the result says
  ``position_opened: false`` when it cannot be found.
* **No silent repair.** Volumes, stops and prices are validated against the
  broker's own specification and refused when they do not fit. The bridge never
  rounds a volume up past the requested risk.
* **Nothing secret is logged.** The password is only ever passed to
  ``initialize``; the shared token is not known to this module at all.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from .settings import BridgeSettings

logger = logging.getLogger("mt5_bridge")

# --- MetaTrader 5 return codes (the subset we can act on) --------------
RETCODE_DONE = 10009
RETCODE_INVALID = 10013
RETCODE_INVALID_VOLUME = 10014
RETCODE_INVALID_STOPS = 10016
RETCODE_TRADE_DISABLED = 10017
RETCODE_MARKET_CLOSED = 10018
RETCODE_NO_MONEY = 10019
RETCODE_NO_CHANGES = 10025

RETCODE_MESSAGES: dict[int, str] = {
    RETCODE_DONE: "Request completed",
    RETCODE_INVALID: "Invalid request",
    RETCODE_INVALID_VOLUME: "Invalid volume",
    RETCODE_INVALID_STOPS: "Invalid stops",
    RETCODE_TRADE_DISABLED: "Trading is disabled for this account",
    RETCODE_MARKET_CLOSED: "Market is closed",
    RETCODE_NO_MONEY: "Not enough money",
    RETCODE_NO_CHANGES: "No changes in the request",
}


class BridgeError(RuntimeError):
    """Base class for a refusal the HTTP layer can turn into a status code."""

    code = "BRIDGE_ERROR"
    status = 409


class TerminalUnavailable(BridgeError):
    """The MetaTrader5 package or the terminal itself is not available."""

    code = "TERMINAL_UNAVAILABLE"
    status = 503


class TerminalNotAuthenticated(BridgeError):
    """The terminal is running but the account is not logged in."""

    code = "TERMINAL_NOT_AUTHENTICATED"
    status = 409


class AccountMismatch(BridgeError):
    """The terminal is logged into a different account than the one configured."""

    code = "ACCOUNT_MISMATCH"
    status = 409


class LiveAccountRefused(BridgeError):
    """A live (real-money) account was detected where a demo one was declared."""

    code = "LIVE_ACCOUNT_REFUSED"
    status = 403


class SymbolNotAllowed(BridgeError):
    """The symbol is not on the bridge's allowlist."""

    code = "SYMBOL_NOT_ALLOWED"
    status = 422


class InvalidOrder(BridgeError):
    """The order breaks the broker's own volume/stop/price rules."""

    code = "INVALID_ORDER"
    status = 422


class InvalidArgument(BridgeError):
    """A request argument is outside what the terminal can answer."""

    code = "INVALID_ARGUMENT"
    status = 422


class OrderOutcomeUnknown(BridgeError):
    """``order_send`` produced no result: the outcome must be reconciled."""

    code = "ORDER_OUTCOME_UNKNOWN"
    status = 502


def _as_dict(record: Any) -> dict[str, Any]:
    """MetaTrader5 returns named tuples; accept dicts too (fakes, tests)."""

    if record is None:
        return {}
    if isinstance(record, Mapping):
        return dict(record)
    asdict = getattr(record, "_asdict", None)
    if callable(asdict):
        return dict(asdict())
    if hasattr(record, "__dict__"):
        return {k: v for k, v in vars(record).items() if not k.startswith("_")}
    raise TerminalUnavailable(  # pragma: no cover - defensive
        f"cannot read the terminal record of type {type(record).__name__}"
    )


def _money(value: Any, digits: int = 2) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return round(number, digits)


def _mask(login: str) -> str:
    text = (login or "").strip()
    if not text:
        return ""
    if len(text) <= 2:
        return "*" * len(text)
    return f"{'*' * (len(text) - 2)}{text[-2:]}"


def _now() -> datetime:
    return datetime.now(timezone.utc)



class MT5Terminal:
    """A single, serialised view of one MetaTrader 5 terminal session.

    ``MetaTrader5`` is not thread safe, so every call is taken under one lock.
    The bridge therefore serves one order at a time, which is exactly what a
    demo account with a handful of positions needs.
    """

    def __init__(self, settings: BridgeSettings, module: Any | None = None) -> None:
        self.settings = settings
        self._mt5 = module
        self._lock = threading.RLock()
        self._initialised = False
        self._connected_at: datetime | None = None
        self._last_error: str | None = None
        #: client_order_id -> terminal result, so a retry after a timeout can be
        #: answered without sending a second order. Bounded: the application's
        #: ledger is the durable source of truth, this is only the live session.
        self._results: dict[str, dict[str, Any]] = {}

    # --- plumbing ------------------------------------------------------
    def _module(self) -> Any:
        if self._mt5 is not None:
            return self._mt5
        try:
            import MetaTrader5 as mt5  # noqa: N813 - official module name
        except ImportError as exc:
            raise TerminalUnavailable(
                "The MetaTrader5 Python package is not installed on this host. "
                "Install it on the Windows machine that runs the terminal "
                "(pip install MetaTrader5) and start the terminal once so it can "
                "download its history."
            ) from exc
        self._mt5 = mt5
        return mt5

    @staticmethod
    def _terminal_error(mt5: Any) -> str:
        try:
            return str(mt5.last_error())
        except Exception:  # pragma: no cover - the terminal is unusable anyway
            return "unknown error"

    def _remember(self, client_order_id: str, result: dict[str, Any]) -> None:
        if not client_order_id:
            return
        self._results[client_order_id] = result
        while len(self._results) > 500:
            self._results.pop(next(iter(self._results)))

    # --- health --------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """Diagnostics that never raise and never guess.

        The states are the ones the dashboard has to tell apart: a missing
        terminal, a terminal that is not logged in, a terminal logged into the
        wrong account, and a live account that must not be traded.
        """

        payload: dict[str, Any] = {
            "terminal_available": False,
            "initialised": bool(self._initialised),
            "authenticated": False,
            "account_verified": False,
            "is_demo": None,
            "declared_environment": self.declared_environment,
            "trade_allowed": False,
            "state": "terminal_unavailable",
            "login_masked": _mask(self.settings.mt5_login),
            "server": self.settings.mt5_server,
            "currency": None,
            "connected_at": (
                None if self._connected_at is None else self._connected_at.isoformat()
            ),
            "detail": None,
        }
        try:
            mt5 = self._module()
        except TerminalUnavailable as exc:
            payload["detail"] = str(exc)
            return payload
        payload["terminal_available"] = True

        try:
            info = mt5.account_info()
        except Exception as exc:  # pragma: no cover - terminal crashed
            payload["state"] = "terminal_unavailable"
            payload["detail"] = f"account_info failed: {type(exc).__name__}"
            return payload

        if info is None:
            payload["state"] = "not_authenticated"
            payload["detail"] = (
                "the terminal is running but no account is logged in "
                f"(last_error={self._terminal_error(mt5)})"
            )
            return payload

        account = _as_dict(info)
        payload["authenticated"] = True
        payload["currency"] = account.get("currency")
        payload["is_demo"] = self._is_demo(account)
        payload["declared_environment"] = self.declared_environment
        mismatch = self._login_mismatch(account)
        matches = self._matches_declaration(account)
        payload["account_verified"] = bool(matches) and not mismatch

        if mismatch:
            payload["state"] = "account_mismatch"
            payload["detail"] = mismatch
        elif not matches and not payload["is_demo"]:
            payload["state"] = "live_account_refused"
            payload["detail"] = (
                "the terminal is logged into a live account but this session "
                "declared the demo environment"
            )
        elif not matches:
            payload["state"] = "account_mismatch"
            payload["detail"] = (
                "the terminal is logged into a demo account but this session "
                "declared the live environment"
            )
        elif self.declared_environment == "live" and not self.may_carry_live:
            payload["state"] = "live_account_refused"
            payload["detail"] = (
                "this gateway does not carry live sessions; an operator must set "
                "MT5_BRIDGE_ALLOW_LIVE=true on the Windows host"
            )
        else:
            payload["state"] = "connected" if self._initialised else "authenticated"
            payload["trade_allowed"] = bool(self._initialised)
        return payload


    # --- account verification -----------------------------------------
    @staticmethod
    def _is_demo(account: Mapping[str, Any]) -> bool:
        # ACCOUNT_TRADE_MODE_DEMO == 0, CONTEST == 1, REAL == 2.
        mode = account.get("trade_mode")
        if mode is None:
            return False  # fail closed: an unknown mode is not a demo account
        try:
            return int(mode) == 0
        except (TypeError, ValueError):
            return False

    @property
    def declared_environment(self) -> str:
        """The environment this session was asked to serve (AM-2)."""

        value = str(
            getattr(self.settings, "mt5_bridge_account_environment", "demo") or "demo"
        ).strip().lower()
        return "live" if value == "live" else "demo"

    @property
    def may_carry_live(self) -> bool:
        """Whether this host was configured to carry a real-money session."""

        return bool(getattr(self.settings, "mt5_bridge_allow_live", False))

    def _matches_declaration(self, account: Mapping[str, Any]) -> bool:
        """True when the broker's own classification matches the declaration."""

        is_demo = self._is_demo(account)
        return is_demo if self.declared_environment == "demo" else not is_demo

    def _login_mismatch(self, account: Mapping[str, Any]) -> str | None:
        expected = str(self.settings.mt5_login or "").strip()
        actual = str(account.get("login", "")).strip()
        if expected and actual and expected != actual:
            return (
                f"the terminal is logged into account {_mask(actual)}, not the "
                f"configured {_mask(expected)}"
            )
        return None

    def _verify_account(self, account: Mapping[str, Any]) -> None:
        """Refuse an unexpected account, or the wrong environment, before anything is sent."""

        mismatch = self._login_mismatch(account)
        if mismatch:
            raise AccountMismatch(mismatch)
        declared = self.declared_environment
        is_demo = self._is_demo(account)
        if declared == "demo" and not is_demo:
            raise LiveAccountRefused(
                "the terminal is logged into a live account but this session was "
                "asked for a demo one. Log the terminal into the demo account."
            )
        if declared == "live":
            if not self.may_carry_live:
                raise LiveAccountRefused(
                    "this gateway is not configured to carry live sessions: set "
                    "MT5_BRIDGE_ALLOW_LIVE=true on the Windows host if that is "
                    "intended"
                )
            if is_demo:
                raise AccountMismatch(
                    "the terminal is logged into a demo account but this session "
                    "was declared live; the broker and the declaration must agree"
                )

    def _require_demo(self) -> tuple[Any, Mapping[str, Any]]:
        """Re-verify the account before anything that can change broker state.

        Kept under its original name for the call sites that predate AM-2; the
        check is now "the account matches this session's declared environment",
        which for a demo session is exactly the old demo-only guarantee.
        """

        mt5 = self._require_connected()
        account = _as_dict(mt5.account_info())
        self._verify_account(account)
        return mt5, account

    # --- lifecycle ------------------------------------------------------
    def connect(self) -> dict[str, Any]:
        mt5 = self._module()
        cfg = self.settings
        if not (cfg.mt5_login and cfg.mt5_password.get_secret_value() and cfg.mt5_server):
            raise TerminalNotAuthenticated(
                "MT5_LOGIN, MT5_PASSWORD and MT5_SERVER are required to log in"
            )
        kwargs: dict[str, Any] = {
            "login": int(cfg.mt5_login),
            "password": cfg.mt5_password.get_secret_value(),
            "server": cfg.mt5_server,
            "timeout": int(cfg.mt5_bridge_timeout_seconds * 1000),
        }
        if cfg.mt5_terminal_path:
            kwargs["path"] = cfg.mt5_terminal_path

        with self._lock:
            if not mt5.initialize(**kwargs):  # the password never leaves this call
                self._last_error = self._terminal_error(mt5)
                raise TerminalNotAuthenticated(
                    f"MT5 initialize failed: {self._last_error}"
                )
            self._initialised = True
            info = mt5.account_info()
            if info is None:
                mt5.shutdown()
                self._initialised = False
                raise TerminalNotAuthenticated(
                    "MT5 initialised but returned no account info; check the login"
                )
            account = _as_dict(info)
            try:
                self._verify_account(account)
            except BridgeError:
                mt5.shutdown()
                self._initialised = False
                raise
            for symbol in cfg.broker_symbols():
                try:
                    mt5.symbol_select(symbol, True)
                except Exception:  # pragma: no cover - a symbol may be absent
                    logger.warning(
                        "symbol_select failed",
                        extra={"event": "mt5_symbol_select_failed", "symbol": symbol},
                    )
            self._connected_at = _now()
            self._last_error = None
            logger.info(
                "MT5 bridge connected",
                extra={
                    "event": "mt5_bridge_connect",
                    "account": _mask(str(account.get("login", ""))),
                    "server": account.get("server", cfg.mt5_server),
                },
            )
            return self.account_dict(account)

    def shutdown(self) -> None:
        with self._lock:
            if self._mt5 is not None:
                try:
                    self._mt5.shutdown()
                except Exception:  # pragma: no cover - best effort
                    pass
            self._initialised = False
            self._connected_at = None

    # --- reads ----------------------------------------------------------
    def _require_connected(self) -> Any:
        mt5 = self._module()
        if mt5.account_info() is None:
            raise TerminalNotAuthenticated(
                "the terminal is not logged in; call /connect first"
            )
        return mt5

    def account(self) -> dict[str, Any]:
        return self.account_dict(_as_dict(self._require_connected().account_info()))

    def account_dict(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        """The account payload the Ubuntu adapter reads, plus the raw mode."""

        return {
            "login": raw.get("login"),
            "balance": _money(raw.get("balance")),
            "equity": _money(raw.get("equity")),
            "margin": _money(raw.get("margin")),
            "margin_free": _money(raw.get("margin_free")),
            "margin_level": _money(raw.get("margin_level")),
            "leverage": _money(raw.get("leverage")),
            "currency": str(raw.get("currency", "")),
            "server": str(raw.get("server", self.settings.mt5_server)),
            "company": str(raw.get("company", "")),
            "name": str(raw.get("name", "")),
            "trade_mode": raw.get("trade_mode"),
            "is_demo": self._is_demo(raw),
            "is_trade_allowed": bool(raw.get("trade_allowed", False)),
        }

    # --- symbols and market data ---------------------------------------
    def resolve(self, symbol: str) -> str:
        """Map an application symbol to the terminal symbol, or refuse.

        The suffix is applied exactly once: on a broker where the terminal calls
        EURUSD ``EURUSD.r``, the bare name is not a tradeable terminal symbol and
        must never be sent as one.
        """

        key = (symbol or "").strip().upper()
        if not key:
            raise SymbolNotAllowed("symbol is required")
        suffix = self.settings.mt5_symbol_suffix
        if suffix:
            base = key[: -len(suffix)] if key.endswith(suffix) else key
            if base not in self.settings.symbols:
                raise SymbolNotAllowed(
                    f"{key!r} is not on this bridge's allowlist "
                    f"({', '.join(self.settings.symbols) or 'none configured'})"
                )
            return key if key.endswith(suffix) else key + suffix
        if key in self.settings.symbols:
            return key
        raise SymbolNotAllowed(
            f"{key!r} is not on this bridge's allowlist "
            f"({', '.join(self.settings.symbols) or 'none configured'})"
        )

    def _symbol_info(self, mt5: Any, broker_symbol: str) -> Mapping[str, Any]:
        info = mt5.symbol_info(broker_symbol)
        if info is None:
            # A symbol outside Market Watch reports None; select it once.
            try:
                mt5.symbol_select(broker_symbol, True)
            except Exception:  # pragma: no cover - unsupported symbol
                pass
            info = mt5.symbol_info(broker_symbol)
        if info is None:
            raise SymbolNotAllowed(f"the terminal does not offer {broker_symbol!r}")
        return _as_dict(info)

    def symbols(self) -> list[dict[str, Any]]:
        mt5 = self._require_connected()
        records: list[dict[str, Any]] = []
        for broker_symbol in self.settings.broker_symbols():
            try:
                info = self._symbol_info(mt5, broker_symbol)
            except SymbolNotAllowed:
                continue
            records.append(self.symbol_dict(info))
        return records

    @staticmethod
    def symbol_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
        """Contract/volume metadata, always from the broker's own record."""

        return {
            "name": str(raw.get("name", "")),
            "digits": int(raw.get("digits", 5) or 5),
            "point": float(raw.get("point", 0.0) or 0.0),
            "trade_contract_size": float(raw.get("trade_contract_size", 0.0) or 0.0),
            "volume_min": float(raw.get("volume_min", 0.0) or 0.0),
            "volume_max": float(raw.get("volume_max", 0.0) or 0.0),
            "volume_step": float(raw.get("volume_step", 0.0) or 0.0),
            "trade_stops_level": int(raw.get("trade_stops_level", 0) or 0),
            "trade_freeze_level": int(raw.get("trade_freeze_level", 0) or 0),
            "trade_mode": int(raw.get("trade_mode", 4) or 4),
            "spread": int(raw.get("spread", 0) or 0),
            "currency_profit": str(raw.get("currency_profit", "")),
            "trade_allowed": int(raw.get("trade_mode", 4) or 4) == 4,
        }

    def quote(self, symbol: str) -> dict[str, Any]:
        mt5 = self._require_connected()
        broker_symbol = self.resolve(symbol)
        tick = mt5.symbol_info_tick(broker_symbol)
        if tick is None:
            raise TerminalNotAuthenticated(
                f"the terminal returned no tick for {broker_symbol}; the market "
                "may be closed or the symbol is not subscribed"
            )
        raw = _as_dict(tick)
        bid = _money(raw.get("bid"), 8)
        ask = _money(raw.get("ask"), 8)
        if bid <= 0 or ask <= 0:
            raise TerminalNotAuthenticated(
                f"the terminal returned an empty quote for {broker_symbol}"
            )
        return {
            "symbol": broker_symbol,
            "bid": bid,
            "ask": ask,
            "spread": round(ask - bid, 8),
            "time": raw.get("time"),
            "time_msc": raw.get("time_msc"),
        }

    @staticmethod
    def position_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
        """One open position in the shape the Ubuntu adapter reads."""

        return {
            "ticket": raw.get("ticket"),
            "symbol": str(raw.get("symbol", "")),
            "type": int(raw.get("type", 0) or 0),
            "volume": _money(raw.get("volume"), 4),
            "price_open": _money(raw.get("price_open"), 8),
            "price_current": _money(raw.get("price_current"), 8),
            "sl": _money(raw.get("sl"), 8),
            "tp": _money(raw.get("tp"), 8),
            "time": raw.get("time"),
            "profit": _money(raw.get("profit")),
            "swap": _money(raw.get("swap")),
            "commission": _money(raw.get("commission")),
            "magic": raw.get("magic"),
            "comment": str(raw.get("comment", "")),
        }

    @staticmethod
    def order_record_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
        """One pending order.

        ``type`` is emitted as ``limit``/``stop`` because the Ubuntu adapter
        classifies a pending order with ``"stop" in type``; ``type_code`` keeps
        the terminal's own number for auditing.
        """

        code = int(raw.get("type", 2) or 2)
        # 2/3 = BUY/SELL LIMIT, 4/5 = BUY/SELL STOP, 6/7 = stop limit, 8 = stop loss
        side = "buy" if code in (2, 4, 6) else "sell"
        kind = "stop" if code in (4, 5, 7, 8) else "limit"
        return {
            "ticket": raw.get("ticket"),
            "symbol": str(raw.get("symbol", "")),
            "type": kind,
            "type_code": code,
            "side": side,
            "volume_current": _money(raw.get("volume_current"), 4),
            "volume_initial": _money(raw.get("volume_initial"), 4),
            "price_open": _money(raw.get("price_open"), 8),
            "sl": _money(raw.get("sl"), 8),
            "tp": _money(raw.get("tp"), 8),
            "time_setup": raw.get("time_setup"),
            "magic": raw.get("magic"),
            "comment": str(raw.get("comment", "")),
        }

    def _filter_allowed(self, records: Sequence[Any]) -> list[Mapping[str, Any]]:
        """Drop anything outside the allowlist, including another EA's trades."""

        allowed = set(self.settings.broker_symbols()) | set(self.settings.symbols)
        rows: list[Mapping[str, Any]] = []
        for record in records or []:
            raw = _as_dict(record)
            if str(raw.get("symbol", "")).upper() in allowed:
                rows.append(raw)
        return rows

    def positions(self) -> list[dict[str, Any]]:
        mt5 = self._require_connected()
        rows = self._filter_allowed(mt5.positions_get() or [])
        return [self.position_dict(raw) for raw in rows]

    def orders(self) -> list[dict[str, Any]]:
        mt5 = self._require_connected()
        rows = self._filter_allowed(mt5.orders_get() or [])
        return [self.order_record_dict(raw) for raw in rows]


    # --- validation -----------------------------------------------------
    @staticmethod
    def _point(info: Mapping[str, Any]) -> float:
        try:
            return float(info.get("point") or 0.0)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return 0.0

    def _min_distance(self, info: Mapping[str, Any]) -> float:
        point = self._point(info)
        level = max(
            int(info.get("trade_stops_level") or 0),
            int(info.get("trade_freeze_level") or 0),
        )
        return level * point if point > 0 else 0.0

    def _normalised_volume(self, info: Mapping[str, Any], volume: Any) -> float:
        """Validate a volume against the broker's own step, never rounding up."""

        try:
            requested = float(volume)
        except (TypeError, ValueError):
            raise InvalidOrder("volume must be a number")
        if not math.isfinite(requested) or requested <= 0:
            raise InvalidOrder("volume must be greater than zero")

        step = float(info.get("volume_step") or 0.0)
        minimum = float(info.get("volume_min") or 0.0)
        maximum = float(info.get("volume_max") or 0.0)
        ceiling = float(self.settings.mt5_bridge_max_volume)
        if maximum > 0:
            ceiling = min(ceiling, maximum)

        if requested < minimum - 1e-12:
            raise InvalidOrder(
                f"volume {requested:g} is below the broker minimum {minimum:g}"
            )
        if requested > ceiling + 1e-12:
            raise InvalidOrder(
                f"volume {requested:g} is above the bridge ceiling {ceiling:g}"
            )
        if step > 0:
            normalised = round(round(requested / step) * step, 8)
            if abs(normalised - requested) > 1e-9:
                raise InvalidOrder(
                    f"volume {requested:g} is not a multiple of the broker "
                    f"step {step:g}; the bridge never rounds a size up"
                )
            return normalised
        return round(requested, 8)

    def _validated_leg(
        self,
        info: Mapping[str, Any],
        side: str,
        reference: float,
        price: Any,
        *,
        leg: str,
    ) -> float:
        """Round, orient and distance-check one protective price."""

        try:
            value = float(price)
        except (TypeError, ValueError):
            raise InvalidOrder(f"{leg.upper()} must be a number")
        if not math.isfinite(value) or value <= 0:
            raise InvalidOrder(f"{leg.upper()} must be a positive price")
        digits = int(info.get("digits", 5) or 5)
        value = round(value, digits)
        reference = round(float(reference), digits)

        if leg == "sl":
            wrong_side = value >= reference if side == "buy" else value <= reference
        else:
            wrong_side = value <= reference if side == "buy" else value >= reference
        if wrong_side:
            if leg == "sl":
                where = "below" if side == "buy" else "above"
                raise InvalidOrder(
                    f"a {side} position needs its stop loss {where} the entry "
                    f"{reference:g}, not at {value:g}"
                )
            raise InvalidOrder(
                f"a {side} position needs its take profit "
                f"{'above' if side == 'buy' else 'below'} the entry "
                f"{reference:g}, not at {value:g}"
            )

        distance = self._min_distance(info)
        if distance > 0 and abs(reference - value) < distance - 1e-9:
            raise InvalidOrder(
                f"{leg.upper()} {value:g} is inside the broker's minimum distance "
                f"of {distance:g} from {reference:g}"
            )
        return value

    # --- state changes --------------------------------------------------
    def _position_by_ticket(self, mt5: Any, ticket: Any) -> Mapping[str, Any]:
        try:
            key = int(ticket)
        except (TypeError, ValueError):
            raise InvalidOrder("ticket must be an integer")
        rows = mt5.positions_get(ticket=key) or []
        if not rows:
            raise InvalidOrder(f"the terminal has no open position {key}")
        return _as_dict(rows[0])

    @staticmethod
    def _result_dict(mt5: Any, result: Any, *, action: str) -> dict[str, Any]:
        """Normalise ``OrderSendResult`` and verify the position really exists."""

        raw = _as_dict(result)
        retcode = int(raw.get("retcode", 0) or 0)
        payload: dict[str, Any] = {
            "retcode": retcode,
            "retcode_message": RETCODE_MESSAGES.get(
                retcode, str(raw.get("comment", "") or "unknown retcode")
            ),
            "comment": str(raw.get("comment", "")),
            "order": raw.get("order"),
            "deal": raw.get("deal"),
            "position": None,
            "position_opened": False,
            "price": _money(raw.get("price"), 8),
            "volume": _money(raw.get("volume"), 4),
        }
        if retcode == RETCODE_DONE and action == "deal" and payload["order"]:
            # An accepted request is not proof that a position opened.
            try:
                found = mt5.positions_get(ticket=int(payload["order"])) or []
            except Exception:  # pragma: no cover - defensive
                found = []
            if found:
                payload["position"] = _as_dict(found[0]).get("ticket")
                payload["position_opened"] = True
        return payload

    def send(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Submit a market or pending order after full local validation."""

        action = str(payload.get("action", "deal")).strip().lower()
        if action not in ("deal", "pending"):
            raise InvalidOrder("action must be 'deal' or 'pending'")
        side = str(payload.get("side", "")).strip().lower()
        if side not in ("buy", "sell"):
            raise InvalidOrder("side must be 'buy' or 'sell'")
        broker_symbol = self.resolve(str(payload.get("symbol", "")))
        client_order_id = str(payload.get("client_order_id") or "")
        comment = (client_order_id or str(payload.get("comment") or ""))[:31]

        with self._lock:
            mt5, _account = self._require_demo()
            info = self._symbol_info(mt5, broker_symbol)
            if int(info.get("trade_mode", 4) or 4) != 4:
                raise InvalidOrder(
                    f"{broker_symbol} is not fully tradeable on this account "
                    f"(trade mode {info.get('trade_mode')})"
                )
            volume = self._normalised_volume(info, payload.get("volume"))
            tick = self.quote(broker_symbol)
            market = tick["ask"] if side == "buy" else tick["bid"]
            digits = int(info.get("digits", 5) or 5)
            distance = self._min_distance(info)

            if action == "deal":
                reference = round(market, digits)
                request: dict[str, Any] = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": broker_symbol,
                    "volume": volume,
                    "type": (
                        mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL
                    ),
                    "price": reference,
                    "sl": 0.0,
                    "deviation": int(self.settings.mt5_deviation_points),
                    "magic": int(self.settings.mt5_magic),
                    "comment": comment,
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": mt5.ORDER_FILLING_IOC,
                }
            else:
                kind = str(payload.get("order_type", "limit")).strip().lower()
                if kind not in ("limit", "stop"):
                    raise InvalidOrder("order_type must be 'limit' or 'stop'")
                try:
                    reference = round(float(payload.get("price")), digits)
                except (TypeError, ValueError):
                    raise InvalidOrder("a pending order needs a price")
                if reference <= 0:
                    raise InvalidOrder("a pending order needs a positive price")
                # The order must sit on the correct side of the market, and far
                # enough away that the broker will not reject it as too close.
                wrong_side = (
                    reference >= market
                    if (side, kind) == ("buy", "limit")
                    else reference <= market
                    if (side, kind) == ("sell", "limit")
                    else reference <= market
                    if side == "buy"
                    else reference >= market
                )
                if wrong_side:
                    raise InvalidOrder(
                        f"a {side} {kind} at {reference:g} is on the wrong side of "
                        f"the market price {market:g}"
                    )
                gap = abs(reference - market)
                if distance > 0 and gap < distance - 1e-9:
                    raise InvalidOrder(
                        f"a {side} {kind} at {reference:g} is inside the broker's "
                        f"minimum distance of {distance:g} from {market:g}"
                    )
                order_type = {
                    ("buy", "limit"): mt5.ORDER_TYPE_BUY_LIMIT,
                    ("sell", "limit"): mt5.ORDER_TYPE_SELL_LIMIT,
                    ("buy", "stop"): mt5.ORDER_TYPE_BUY_STOP,
                    ("sell", "stop"): mt5.ORDER_TYPE_SELL_STOP,
                }[(side, kind)]
                request = {
                    "action": mt5.TRADE_ACTION_PENDING,
                    "symbol": broker_symbol,
                    "volume": volume,
                    "type": order_type,
                    "price": reference,
                    "sl": 0.0,
                    "magic": int(self.settings.mt5_magic),
                    "comment": comment,
                    "type_time": mt5.ORDER_TIME_GTC,
                }

            if payload.get("sl") is None:
                raise InvalidOrder(
                    "a stop loss is mandatory: this system never submits an "
                    "unprotected order"
                )
            request["sl"] = self._validated_leg(
                info, side, reference, payload.get("sl"), leg="sl"
            )
            if payload.get("tp") is not None:
                request["tp"] = self._validated_leg(
                    info, side, reference, payload.get("tp"), leg="tp"
                )

            result = mt5.order_send(request)
            if result is None:
                # Ambiguous: the order may or may not exist at the broker.
                raise OrderOutcomeUnknown(
                    "the terminal returned no result for order_send "
                    f"(last_error={self._terminal_error(mt5)}); reconcile before "
                    "sending anything else"
                )
            recorded = self._result_dict(mt5, result, action=action)
            self._remember(client_order_id, recorded)
            logger.info(
                "MT5 order submitted",
                extra={
                    "event": "mt5_bridge_order",
                    "symbol": broker_symbol,
                    "side": side,
                    "action": action,
                    "volume": volume,
                    "retcode": recorded["retcode"],
                    "position_opened": recorded["position_opened"],
                },
            )
            return recorded

    def modify(
        self,
        ticket: Any,
        stop: float | None,
        target: float | None,
    ) -> dict[str, Any]:
        """Change a position's protection. Either leg may be left untouched."""

        if stop is None and target is None:
            raise InvalidOrder("a modification needs a stop, a target or both")
        with self._lock:
            mt5, _account = self._require_demo()
            position = self._position_by_ticket(mt5, ticket)
            broker_symbol = str(position.get("symbol", ""))
            info = self._symbol_info(mt5, broker_symbol)
            side = "buy" if int(position.get("type", 0) or 0) == 0 else "sell"
            tick = self.quote(broker_symbol)
            # The broker measures the stop distance from the price that would
            # close the position: bid for a long, ask for a short.
            reference = tick["bid"] if side == "buy" else tick["ask"]

            current_stop = float(position.get("sl") or 0.0)
            current_target = float(position.get("tp") or 0.0)
            new_stop = (
                self._validated_leg(info, side, reference, stop, leg="sl")
                if stop is not None
                else current_stop
            )
            new_target = (
                self._validated_leg(info, side, reference, target, leg="tp")
                if target is not None
                else current_target
            )

            request: dict[str, Any] = {
                "action": mt5.TRADE_ACTION_SLTP,
                "position": int(position.get("ticket")),
                "symbol": broker_symbol,
                "magic": int(self.settings.mt5_magic),
            }
            if new_stop:
                request["sl"] = new_stop
            if new_target:
                request["tp"] = new_target
            result = mt5.order_send(request)
            if result is None:
                raise OrderOutcomeUnknown(
                    f"the terminal returned no result for the modification of "
                    f"{ticket} (last_error={self._terminal_error(mt5)})"
                )
            recorded = self._result_dict(mt5, result, action="modify")
            logger.info(
                "MT5 position modified",
                extra={
                    "event": "mt5_bridge_modify",
                    "ticket": ticket,
                    "symbol": broker_symbol,
                    "retcode": recorded["retcode"],
                },
            )
            return recorded

    def close(self, ticket: Any, volume: float | None = None) -> dict[str, Any]:
        """Close all or part of a position with an opposite market deal."""

        with self._lock:
            mt5, _account = self._require_demo()
            position = self._position_by_ticket(mt5, ticket)
            broker_symbol = str(position.get("symbol", ""))
            info = self._symbol_info(mt5, broker_symbol)
            held = float(position.get("volume") or 0.0)
            closing = held if volume is None else self._normalised_volume(info, volume)
            if closing > held + 1e-9:
                raise InvalidOrder(
                    f"cannot close {closing:g} lots of a {held:g} lot position"
                )
            long_position = int(position.get("type", 0) or 0) == 0
            tick = self.quote(broker_symbol)
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "position": int(position.get("ticket")),
                "symbol": broker_symbol,
                "volume": closing,
                "type": mt5.ORDER_TYPE_SELL if long_position else mt5.ORDER_TYPE_BUY,
                "price": tick["bid"] if long_position else tick["ask"],
                "deviation": int(self.settings.mt5_deviation_points),
                "magic": int(self.settings.mt5_magic),
                "comment": "bridge-close",
                "type_filling": mt5.ORDER_FILLING_IOC,
            }
            result = mt5.order_send(request)
            if result is None:
                raise OrderOutcomeUnknown(
                    f"the terminal returned no result for closing {ticket} "
                    f"(last_error={self._terminal_error(mt5)})"
                )
            recorded = self._result_dict(mt5, result, action="close")
            logger.info(
                "MT5 position closed",
                extra={
                    "event": "mt5_bridge_close",
                    "ticket": ticket,
                    "symbol": broker_symbol,
                    "volume": closing,
                    "retcode": recorded["retcode"],
                },
            )
            return recorded

    def cancel(self, ticket: Any) -> dict[str, Any]:
        with self._lock:
            mt5, _account = self._require_demo()
            try:
                key = int(ticket)
            except (TypeError, ValueError):
                raise InvalidOrder("ticket must be an integer")
            rows = mt5.orders_get(ticket=key) or []
            if not rows:
                raise InvalidOrder(f"the terminal has no pending order {key}")
            result = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": key})
            if result is None:
                raise OrderOutcomeUnknown(
                    f"the terminal returned no result for cancelling {key}"
                )
            return self._result_dict(mt5, result, action="cancel")


    # --- audit and history ----------------------------------------------
    def order_result(self, client_order_id: str) -> dict[str, Any] | None:
        """What the terminal says about one order, or ``None`` when unknown.

        The live session answers first, because MT5 truncates ``comment`` to 31
        characters and the application's idempotency key is longer than that.
        History is the fallback, so a bridge restart can still answer.
        """

        key = (client_order_id or "").strip()
        if not key:
            return None
        cached = self._results.get(key)
        if cached is not None:
            return dict(cached)

        mt5 = self._require_connected()
        try:
            rows = mt5.history_orders_get(comment=key[:31]) or []
        except Exception:  # pragma: no cover - history may be unavailable
            rows = []
        if not rows:
            return None
        raw = _as_dict(rows[-1])
        return {
            "retcode": int(raw.get("retcode", RETCODE_DONE) or RETCODE_DONE),
            "retcode_message": "Order found in trade history",
            "comment": str(raw.get("comment", "")),
            "order": raw.get("ticket"),
            "deal": None,
            "position": None,
            "position_opened": False,
            "price": _money(raw.get("price_open"), 8),
            "volume": _money(raw.get("volume_initial"), 4),
            "state": raw.get("state"),
            "time_setup": raw.get("time_setup"),
            "time_done": raw.get("time_done"),
        }

    #: Application timeframe -> MetaTrader 5 constant attribute name.
    TIMEFRAME_ATTRS = {
        "M5": "TIMEFRAME_M5",
        "M15": "TIMEFRAME_M15",
        "M30": "TIMEFRAME_M30",
        "H1": "TIMEFRAME_H1",
        "H4": "TIMEFRAME_H4",
        "D1": "TIMEFRAME_D1",
    }
    TIMEFRAME_MINUTES = {
        "M5": 5,
        "M15": 15,
        "M30": 30,
        "H1": 60,
        "H4": 240,
        "D1": 1440,
    }

    def candles(
        self, symbol: str, timeframe: str = "H1", count: int = 300
    ) -> list[dict[str, Any]]:
        """Historical bars from the terminal, with the in-progress bar dropped.

        The terminal answers ``copy_rates_from_pos`` newest-last.  A bar whose
        close time has not passed is still forming, so it is removed rather
        than presented as a completed candle.
        """

        mt5 = self._require_connected()
        key = (timeframe or "").strip().upper()
        attribute = self.TIMEFRAME_ATTRS.get(key)
        if attribute is None:
            raise InvalidArgument(
                f"unknown timeframe {timeframe!r}; supported: "
                + ", ".join(self.TIMEFRAME_ATTRS)
            )
        limit = max(1, min(int(count or 300), 5000))
        constant = getattr(mt5, attribute, None)
        if constant is None:  # pragma: no cover - only with a stub module
            raise TerminalUnavailable(
                f"the terminal module has no {attribute}; it is not a usable "
                "MetaTrader5 build"
            )
        broker_symbol = self.resolve(symbol)
        try:
            rates = mt5.copy_rates_from_pos(broker_symbol, constant, 0, limit + 1)
        except Exception as exc:  # pragma: no cover - terminal crash
            raise TerminalUnavailable(
                f"copy_rates_from_pos failed: {type(exc).__name__}"
            ) from exc
        if rates is None:
            raise TerminalUnavailable(
                "the terminal returned no rates "
                f"(last_error={self._terminal_error(mt5)})"
            )
        minutes = self.TIMEFRAME_MINUTES[key]
        now = _now()
        rows: list[dict[str, Any]] = []
        for record in rates:
            raw = _as_dict(record)
            stamp = raw.get("time")
            if stamp is None:
                continue
            try:
                moment = datetime.fromtimestamp(int(stamp), tz=timezone.utc)
            except (TypeError, ValueError, OSError):
                continue
            if moment + timedelta(minutes=minutes) > now:
                continue
            rows.append(
                {
                    "timestamp": moment.isoformat(),
                    "open": _money(raw.get("open"), 8),
                    "high": _money(raw.get("high"), 8),
                    "low": _money(raw.get("low"), 8),
                    "close": _money(raw.get("close"), 8),
                    "volume": _money(raw.get("tick_volume"), 4),
                    "spread": raw.get("spread"),
                    "real_volume": raw.get("real_volume"),
                }
            )
        rows.sort(key=lambda row: row["timestamp"])
        return rows[-limit:]

    def history(self, days: int = 7) -> list[dict[str, Any]]:
        """Closed deals for the allowlisted symbols, newest last."""

        mt5 = self._require_connected()
        span = max(1, min(int(days or 7), 90))
        end = _now()
        start = end - timedelta(days=span)
        try:
            deals = mt5.history_deals_get(start, end) or []
        except Exception:  # pragma: no cover - history may be disabled
            deals = []
        allowed = set(self.settings.broker_symbols()) | set(self.settings.symbols)
        rows: list[dict[str, Any]] = []
        for record in deals:
            raw = _as_dict(record)
            if str(raw.get("symbol", "")).upper() not in allowed:
                continue
            rows.append(
                {
                    "ticket": raw.get("ticket"),
                    "order": raw.get("order"),
                    "position_id": raw.get("position_id"),
                    "symbol": str(raw.get("symbol", "")),
                    "type": int(raw.get("type", 0) or 0),
                    "entry": int(raw.get("entry", 0) or 0),
                    "volume": _money(raw.get("volume"), 4),
                    "price": _money(raw.get("price"), 8),
                    "profit": _money(raw.get("profit")),
                    "commission": _money(raw.get("commission")),
                    "swap": _money(raw.get("swap")),
                    "fee": _money(raw.get("fee")),
                    "time": raw.get("time"),
                    "comment": str(raw.get("comment", "")),
                    "magic": raw.get("magic"),
                }
            )
        rows.sort(key=lambda row: (row.get("time") or 0, row.get("ticket") or 0))
        return rows[-500:]

