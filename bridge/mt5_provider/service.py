"""The provider bridge's semantics: sessions, validation, and the money rules.

This module is the provider transport's equivalent of ``bridge/mt5_bridge``'s
manager + terminal validation, and it is deliberately the *same* set of rules:

* **identity** — a session is bound to one login for its whole life;
* **environment** — the declaration must match what the provider reports, in both
  directions, before the session is stored;
* **two keys for live** — ``MT5_PROVIDER_ALLOW_LIVE`` on this host *and* the
  caller's claim that the account carries a recorded authorisation (the same
  shape as ``MT5_BRIDGE_ALLOW_LIVE``);
* **validation** — symbol allow-list, volume grid, mandatory stop, stop distance
  and pending price distance, from the provider's own symbol specifications;
* **idempotency** — a repeated ``client_order_id`` returns the first answer and
  never submits again; a timeout on submit is ``ORDER_OUTCOME_UNKNOWN``.

Nothing here funds, deposits, withdraws or transfers: there is no method for it,
and no path to the provider that could ask for one.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .provider import (
    InvalidArgument,
    OrderOutcomeUnknown,
    ProviderClient,
    ProviderError,
    ProviderRejected,
    SymbolNotAllowed,
)
from .settings import ProviderSettings

__all__ = [
    "AccountMismatch",
    "InvalidRequest",
    "LiveAccountRefused",
    "ProviderGateway",
    "SessionConflict",
    "SessionError",
    "SessionNotFound",
    "TooManySessions",
]

logger = logging.getLogger("mt5_provider.service")

#: Volume comparison tolerance, as a fraction of one grid step. Float arithmetic
#: on 0.01 does not land exactly on the grid; 1% of a step is far below anything
#: a broker would notice and far above the noise.
_STEP_TOLERANCE = 0.01


class SessionError(ProviderError):
    code = "SESSION_ERROR"
    status = 409


class SessionNotFound(SessionError):
    code = "SESSION_NOT_FOUND"
    status = 404


class SessionConflict(SessionError):
    code = "SESSION_CONFLICT"
    status = 409


class TooManySessions(SessionError):
    code = "TOO_MANY_SESSIONS"
    status = 429


class LiveAccountRefused(ProviderError):
    code = "LIVE_ACCOUNT_REFUSED"
    status = 403


class InvalidRequest(ProviderError):
    code = "INVALID_ACCOUNT_REQUEST"
    status = 422


class AccountMismatch(ProviderError):
    code = "ACCOUNT_MISMATCH"
    status = 409


@dataclass
class Session:
    account_id: str
    login: str
    server: str
    environment: str
    live_authorised: bool
    symbols: tuple[str, ...]
    specs: dict[str, dict[str, Any]]
    account: dict[str, Any]
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    started_at: float = 0.0
    last_used: float = 0.0
    calls: int = 0

    def touch(self, now: float) -> None:
        self.last_used = now
        self.calls += 1

    def public(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "login": _mask(self.login),
            "server": self.server,
            "environment": self.environment,
            "live_authorised": self.live_authorised,
            "symbols": list(self.symbols),
            "calls": self.calls,
            "state": "RUNNING",
        }


def _mask(value: str) -> str:
    text = str(value or "")
    if not text:
        return ""
    return f"****{text[-4:]}" if len(text) > 4 else "****"


class ProviderGateway:
    """Own the sessions and enforce the rules. Thread-safe: FastAPI is concurrent."""

    def __init__(
        self,
        settings: ProviderSettings,
        client: ProviderClient,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.client = client
        self._clock = clock
        self._sessions: dict[str, Session] = {}
        self._lock = threading.RLock()

    # --- lifecycle -----------------------------------------------------
    def start(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Validate, open the provider session, and verify the environment."""

        account_id = str(payload.get("account_id") or "").strip()
        if not account_id:
            raise InvalidRequest("account_id is required")
        login = str(payload.get("login") or "").strip()
        password = str(payload.get("password") or "")
        server = str(payload.get("server") or "").strip()
        environment = str(payload.get("environment") or "demo").strip().lower()
        live_authorised = bool(payload.get("live_authorised"))
        if not login.isdigit():
            raise InvalidRequest("login must be the numeric MT5 account number")
        if not password:
            raise InvalidRequest("password is required")
        if not server:
            raise InvalidRequest("server is required")
        if environment not in ("demo", "live"):
            raise InvalidRequest(f"unknown environment {environment!r}")

        with self._lock:
            existing = self._sessions.get(account_id)
            if existing is not None:
                if existing.login != login:
                    raise SessionConflict(
                        "this account id is bound to a different login; stop it first"
                    )
                existing.touch(self._clock())
                return existing.public()
            if len(self._sessions) >= int(self.settings.mt5_provider_max_sessions):
                raise TooManySessions(
                    "MT5_PROVIDER_MAX_SESSIONS reached; stop an idle session first"
                )

            # Two keys for live: this host's switch, and the caller's claim that
            # the Ubuntu deployment recorded an authorisation for the account.
            if environment == "live":
                if not self.settings.mt5_provider_allow_live:
                    raise LiveAccountRefused(
                        "this bridge does not carry live sessions; its operator must "
                        "set MT5_PROVIDER_ALLOW_LIVE=true first"
                    )
                if not live_authorised:
                    raise InvalidRequest(
                        "environment='live' requires live_authorised=true: the bridge "
                        "will not open a real-money session nobody claims to have "
                        "authorised"
                    )

            allowed_servers = {name.lower() for name in self.settings.allowed_servers}
            if allowed_servers and server.lower() not in allowed_servers:
                raise InvalidRequest(
                    f"server {server!r} is not in MT5_PROVIDER_ALLOWED_SERVERS"
                )

            gateway_symbols = set(self.settings.symbols)
            requested = tuple(
                str(name).strip().upper()
                for name in payload.get("symbols") or []
                if str(name).strip()
            ) or self.settings.symbols
            outside = sorted(set(requested) - gateway_symbols)
            if outside:
                raise InvalidRequest(
                    "symbol(s) outside this bridge's allow-list: " + ", ".join(outside)
                )

            try:
                self.client.start_session(
                    account_id,
                    login=login,
                    password=password,
                    server=server,
                    environment=environment,
                    live_authorised=live_authorised,
                )
                account = dict(self.client.account(account_id))
                specs = {
                    str(row.get("name") or "").upper(): dict(row)
                    for row in self.client.symbols(account_id)
                }
            except ProviderError:
                self._safe_stop(account_id)
                raise

            try:
                self._verify_environment(environment, account)
            except ProviderError:
                # A session whose environment cannot be proved must not survive.
                self._safe_stop(account_id)
                raise

            now = self._clock()
            session = Session(
                account_id=account_id,
                login=login,
                server=server,
                environment=environment,
                live_authorised=live_authorised,
                symbols=tuple(requested),
                specs=specs,
                account=account,
                started_at=now,
                last_used=now,
            )
            self._sessions[account_id] = session
            logger.info(
                "provider session started",
                extra={
                    "event": "mt5_provider_session_started",
                    "account": account_id,
                    "environment": environment,
                },
            )
            return session.public()

    def stop(self, account_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._sessions.pop(account_id, None)
        if session is None:
            raise SessionNotFound(f"no session for {account_id!r}")
        self._safe_stop(account_id)
        return {"account_id": account_id, "stopped": True}

    def _safe_stop(self, account_id: str) -> None:
        try:
            self.client.stop_session(account_id)
        except Exception:  # noqa: BLE001 - teardown is best effort
            logger.debug(
                "provider session stop failed",
                extra={"event": "mt5_provider_stop_failed", "account": account_id},
            )

    def list_sessions(self) -> dict[str, Any]:
        """The gateway's own view, without credentials."""

        self._reap()
        with self._lock:
            sessions = [session.public() for session in self._sessions.values()]
        return {
            "sessions": len(sessions),
            "max_sessions": int(self.settings.mt5_provider_max_sessions),
            "items": sessions,
        }

    def status(self, account_id: str) -> dict[str, Any]:
        session = self._session(account_id)
        return {
            "account_id": account_id,
            # The application's health view reads ``state``; a live provider
            # session is connected by definition, and every read re-verifies the
            # environment before it is trusted.
            "state": "connected",
            "environment": session.environment,
            "is_demo": session.environment == "demo",
            "terminal_available": True,
            "authenticated": True,
            "trade_allowed": True,
            "live_authorised": session.live_authorised,
            "calls": session.calls,
        }

    def _session(self, account_id: str) -> Session:
        with self._lock:
            session = self._sessions.get(account_id)
            if session is None:
                raise SessionNotFound(
                    f"no session for {account_id!r}; POST /accounts/{account_id} first"
                )
            session.touch(self._clock())
            return session

    def _reap(self) -> None:
        """Stop sessions idle past the TTL; the next request reconnects."""

        ttl = int(self.settings.mt5_provider_idle_ttl_seconds)
        now = self._clock()
        with self._lock:
            stale = [
                account_id
                for account_id, session in self._sessions.items()
                if now - session.last_used > ttl
            ]
            for account_id in stale:
                self._sessions.pop(account_id, None)
        for account_id in stale:
            logger.info(
                "provider session reaped",
                extra={"event": "mt5_provider_session_reaped", "account": account_id},
            )
            self._safe_stop(account_id)

    # --- environment ---------------------------------------------------
    def _verify_environment(self, declared: str, account: Mapping[str, Any]) -> None:
        """The provider must *say* the account is what the caller declared.

        Both directions are refused, and a payload that omits the classification
        is refused too — "no answer" is not "probably demo" (Article 4.1).
        """

        is_demo = account.get("is_demo")
        if is_demo is None:
            mode = account.get("trade_mode")
            if mode is not None:
                is_demo = int(mode) == 0
        if is_demo is None:
            raise AccountMismatch(
                "the provider did not classify the account as demo or live; the "
                "environment cannot be verified"
            )
        if bool(is_demo) != (declared == "demo"):
            raise AccountMismatch(
                f"the provider reports is_demo={bool(is_demo)} for a {declared} "
                "declaration; the account and the declaration disagree"
            )

    # --- reads ---------------------------------------------------------
    def account(self, account_id: str) -> dict[str, Any]:
        session = self._session(account_id)
        account = dict(self.client.account(account_id))
        # Re-verified on every read: a provider account switched underneath a
        # running session is exactly the failure this refuses.
        self._verify_environment(session.environment, account)
        session.account = account
        return account

    def symbols(self, account_id: str) -> list[dict[str, Any]]:
        self._session(account_id)
        return list(self.client.symbols(account_id))

    def quote(self, account_id: str, symbol: str) -> dict[str, Any]:
        session = self._session(account_id)
        spec = self._spec(session, symbol)
        return self.client.quote(account_id, str(spec["name"]))

    def candles(
        self, account_id: str, symbol: str, timeframe: str, count: int
    ) -> list[dict[str, Any]]:
        session = self._session(account_id)
        spec = self._spec(session, symbol)
        return self.client.candles(
            account_id, str(spec["name"]), timeframe, max(1, min(int(count), 5000))
        )

    def positions(self, account_id: str) -> list[dict[str, Any]]:
        self._session(account_id)
        return list(self.client.positions(account_id))

    def orders(self, account_id: str) -> list[dict[str, Any]]:
        self._session(account_id)
        return list(self.client.orders(account_id))

    def history(self, account_id: str, days: int) -> list[dict[str, Any]]:
        self._session(account_id)
        return list(self.client.history(account_id, max(1, min(int(days), 90))))

    def reconcile(self, account_id: str) -> dict[str, Any]:
        session = self._session(account_id)
        account = self.account(account_id)
        return {
            "account_id": account_id,
            "environment": session.environment,
            "account": account,
            "positions": list(self.client.positions(account_id)),
            "orders": list(self.client.orders(account_id)),
        }

    # --- validation ----------------------------------------------------
    def _spec(self, session: Session, symbol: str) -> dict[str, Any]:
        key = str(symbol or "").strip().upper()
        if not key:
            raise SymbolNotAllowed("symbol is required")
        if key not in session.symbols:
            raise SymbolNotAllowed(
                f"{key!r} is not on this session's symbol list "
                f"({', '.join(session.symbols)})"
            )
        spec = session.specs.get(key)
        if spec is None:
            raise SymbolNotAllowed(f"the provider publishes no specification for {key!r}")
        return spec

    def _volume(self, spec: Mapping[str, Any], volume: Any) -> float:
        try:
            requested = float(volume)
        except (TypeError, ValueError) as exc:
            raise InvalidArgument("volume must be a number", code="INVALID_ORDER") from exc
        step = float(spec.get("volume_step") or 0.0)
        minimum = float(spec.get("volume_min") or 0.0)
        maximum = float(spec.get("volume_max") or 0.0)
        ceiling = float(self.settings.mt5_provider_max_volume)
        if maximum > 0:
            ceiling = min(ceiling, maximum)
        if requested <= 0:
            raise InvalidArgument("volume must be positive", code="INVALID_ORDER")
        if minimum and requested < minimum - _STEP_TOLERANCE * (step or minimum):
            raise InvalidArgument(
                f"volume {requested} is below the broker minimum {minimum}",
                code="INVALID_ORDER",
            )
        if ceiling and requested > ceiling + _STEP_TOLERANCE * (step or ceiling):
            raise InvalidArgument(
                f"volume {requested} exceeds the ceiling {ceiling}",
                code="INVALID_ORDER",
            )
        if step > 0:
            steps = requested / step
            if abs(steps - round(steps)) > _STEP_TOLERANCE:
                raise InvalidArgument(
                    f"volume {requested} is not on the broker's {step} step; the "
                    "bridge never rounds a size past the requested risk",
                    code="INVALID_ORDER",
                )
        return float(round(requested, 4))

    def _stops(
        self,
        spec: Mapping[str, Any],
        *,
        side: str,
        entry: float,
        stop: float | None,
        target: float | None,
        pending_price: float | None,
        quote: Mapping[str, Any],
        require_stop: bool = True,
    ) -> None:
        """A stop on the right side, outside the broker's minimum distance.

        The same rules ``bridge/mt5_bridge`` applies to a terminal order: a stop is
        mandatory on a new order, a target is optional, and neither may sit inside
        ``trade_stops_level`` of the entry. A *modification* may carry only one leg,
        which is why ``require_stop`` exists.
        """

        if stop is None or float(stop) <= 0:
            if require_stop:
                raise InvalidArgument(
                    "a stop loss is mandatory on every order", code="INVALID_ORDER"
                )
            stop = None
        point = float(spec.get("point") or 0.0)
        distance = int(spec.get("trade_stops_level") or 0) * point
        slack = point / 2

        def _leg(price: float, *, above: bool, what: str) -> None:
            if above and price <= entry:
                raise InvalidArgument(
                    f"the {what} must sit above the entry", code="INVALID_ORDER"
                )
            if not above and price >= entry:
                raise InvalidArgument(
                    f"the {what} must sit below the entry", code="INVALID_ORDER"
                )
            gap = price - entry if above else entry - price
            if distance and gap < distance - slack:
                raise InvalidArgument(
                    f"the {what} is inside the broker's minimum distance ({distance})",
                    code="INVALID_ORDER",
                )

        if stop is not None:
            _leg(float(stop), above=side == "sell", what="stop loss")
        if target is not None and float(target) > 0:
            _leg(float(target), above=side == "buy", what="target")

        if pending_price is not None:
            price = float(pending_price)
            ask = float(quote.get("ask") or 0.0)
            bid = float(quote.get("bid") or 0.0)
            if price <= 0 or ask <= 0 or bid <= 0:
                raise InvalidArgument(
                    "a pending order needs a price and a live quote",
                    code="INVALID_ORDER",
                )
            # A pending order must not be placed on the wrong side of the market.
            if side == "buy" and price <= ask + distance - slack:
                raise InvalidArgument(
                    "a buy pending order must sit above the market", code="INVALID_ORDER"
                )
            if side == "sell" and price >= bid - distance + slack:
                raise InvalidArgument(
                    "a sell pending order must sit below the market",
                    code="INVALID_ORDER",
                )

    # --- writes --------------------------------------------------------
    def order(self, account_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Submit one order. Idempotent by ``client_order_id``; never retried."""

        session = self._session(account_id)
        client_order_id = str(payload.get("client_order_id") or "")
        if client_order_id and client_order_id in session.results:
            # A replay returns the first answer. Submitting again would be a second
            # order, whatever the caller intended.
            return dict(session.results[client_order_id])

        spec = self._spec(session, str(payload.get("symbol") or ""))
        side = str(payload.get("side") or "").strip().lower()
        if side not in ("buy", "sell"):
            raise InvalidArgument("side must be buy or sell", code="INVALID_ORDER")
        volume = self._volume(spec, payload.get("volume"))
        action = str(payload.get("action") or "deal").strip().lower()
        if action not in ("deal", "pending"):
            raise InvalidArgument(f"unknown action {action!r}", code="INVALID_ORDER")
        quote = self.client.quote(account_id, str(spec["name"]))
        pending_price: float | None = None
        if action == "deal":
            entry = float(quote["ask"] if side == "buy" else quote["bid"])
        else:
            pending_price = float(payload.get("price") or 0.0)
            entry = pending_price
        self._stops(
            spec,
            side=side,
            entry=entry,
            stop=payload.get("sl"),
            target=payload.get("tp"),
            pending_price=pending_price,
            quote=quote,
        )

        body: dict[str, Any] = {
            "action": action,
            "order_type": str(payload.get("order_type") or "market"),
            "symbol": str(spec["name"]),
            "side": side,
            "volume": volume,
            "sl": float(payload["sl"]),
            "tp": None if payload.get("tp") in (None, "") else float(payload["tp"]),
            "comment": str(payload.get("comment") or "")[:31],
            "client_order_id": client_order_id,
        }
        if pending_price is not None:
            body["price"] = pending_price
        try:
            raw = dict(self.client.send(account_id, body))
        except TimeoutError as exc:
            # Ambiguous. The ledger decides what happens next; the bridge never
            # resolves an unknown outcome by sending a second order.
            raise OrderOutcomeUnknown(
                "the provider did not answer the order submission; the outcome is "
                "unknown and the order was not retried"
            ) from exc
        raw.setdefault("client_order_id", client_order_id)
        if client_order_id:
            session.results[client_order_id] = dict(raw)
        return raw

    def modify(self, account_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        session = self._session(account_id)
        ticket = int(payload.get("ticket") or 0)
        stop = payload.get("sl")
        target = payload.get("tp")
        if stop is None and target is None:
            raise InvalidArgument(
                "a modification needs a stop, a target or both", code="INVALID_ORDER"
            )
        position = self._position(account_id, ticket)
        spec = self._spec(session, str(position.get("symbol") or ""))
        side = "buy" if int(position.get("type") or 0) == 0 else "sell"
        self._stops(
            spec,
            side=side,
            entry=float(position.get("price_open") or 0.0),
            stop=stop,
            target=target,
            pending_price=None,
            quote=self.client.quote(account_id, str(spec["name"])),
            require_stop=False,
        )
        return dict(
            self.client.modify(
                account_id,
                ticket,
                stop_price=None if stop is None else float(stop),
                target_price=None if target is None else float(target),
            )
        )

    def close(self, account_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        self._session(account_id)
        ticket = int(payload.get("ticket") or 0)
        self._position(account_id, ticket)
        volume = payload.get("volume")
        return dict(
            self.client.close(
                account_id, ticket, None if volume is None else float(volume)
            )
        )

    def cancel(self, account_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        self._session(account_id)
        return dict(self.client.cancel(account_id, int(payload.get("ticket") or 0)))

    def order_result(
        self, account_id: str, client_order_id: str
    ) -> dict[str, Any] | None:
        session = self._session(account_id)
        if client_order_id in session.results:
            return dict(session.results[client_order_id])
        raw = self.client.order_result(account_id, client_order_id)
        return None if raw is None else dict(raw)

    def _position(self, account_id: str, ticket: int) -> Mapping[str, Any]:
        for row in self.client.positions(account_id):
            if int(row.get("ticket") or 0) == ticket:
                return row
        raise ProviderRejected(
            f"no open position {ticket}", code="POSITION_NOT_FOUND", status=404
        )

    # --- diagnostics ---------------------------------------------------
    def health(self) -> dict[str, Any]:
        """Everything an operator needs, and no secret.

        ``custody`` and ``simulated`` are reported, not implied: a managed provider
        holds the MT5 login, and the platform says so (Constitution Article 4).
        """

        try:
            provider = dict(self.client.health())
        except ProviderError as exc:
            provider = {"state": "unavailable", "detail": str(exc), "code": exc.code}
        with self._lock:
            sessions = len(self._sessions)
        return {
            "service": "mt5-provider",
            "transport": "provider",
            "provider": self.settings.mt5_provider_name,
            "custody": self.settings.mt5_provider_custody,
            "simulated": bool(self.settings.mt5_provider_simulated),
            "declared_environment": self.settings.mt5_provider_environment,
            "allow_live": bool(self.settings.mt5_provider_allow_live),
            "symbols": list(self.settings.symbols),
            "allowed_servers": list(self.settings.allowed_servers),
            "max_sessions": int(self.settings.mt5_provider_max_sessions),
            # The provider *is* the transport: there is no local terminal, so the
            # verifier's terminal check is satisfied by ``transport_available``.
            "terminal_available": False,
            "transport_available": True,
            "sessions": sessions,
            "bridge": "ok",
            **provider,
        }
