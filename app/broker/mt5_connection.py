"""MT5 connection management: states, verification, backoff and heartbeat.

The cTrader engine keeps its session state per account inside
``app/broker/ctrader_account.py``.  MT5 needs the same discipline for a different
reason: the terminal lives outside this process (a Windows host or a Wine
prefix), so "connected" is always a *claim by somebody else* that has to be
verified before any money figure or any order is trusted.

Three rules shape this module:

1. **A connection is not reported until the environment is verified.**  A
   gateway that omits ``is_demo`` is not "probably demo" — it is unverified, and
   the manager says so.  The proof is directional: a ``demo`` session must prove
   a demo account and a ``live`` session must prove a real one.
2. **Nothing here can enable live trading on its own.**  The gates come from the
   process environment (``MT5_ENABLED``, ``MT5_ENVIRONMENT``,
   ``MT5_LIVE_TRADING_ENABLED`` and the AM-1 conjunction) and a refusal raises
   rather than returning a falsy value a caller might ignore.
3. **The account number is never evidence.**  Demo and live accounts are
   numbered identically by most brokers, so ``is_demo`` and the server string are
   the only facts that count.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.config import Settings, settings

logger = logging.getLogger(__name__)

__all__ = [
    "MT5ConnectionError",
    "MT5ConnectionManager",
    "MT5ConnectionState",
    "MT5EnvironmentRefused",
    "MT5Link",
    "manager",
    "reset_connections",
    "verify_demo_environment",
    "verify_live_environment",
]


class MT5ConnectionState:
    """The ten states an MT5 link can be in.

    ``DEMO_VERIFIED`` and ``LIVE_VERIFIED`` are deliberately separate from
    ``CONNECTED``: a socket that answers is not the same fact as an account
    whose environment has been proved to match the deployment's declaration.

    AM-2 added ``LIVE_VERIFIED``. The vocabulary grew from nine states to ten
    rather than reusing ``DEMO_VERIFIED`` for a real-money account, because a
    state that says "demo" about a live link is exactly the kind of dishonest
    label Article 4 forbids.
    """

    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    AUTHENTICATION_FAILED = "AUTHENTICATION_FAILED"
    BROKER_UNAVAILABLE = "BROKER_UNAVAILABLE"
    TERMINAL_UNAVAILABLE = "TERMINAL_UNAVAILABLE"
    ACCOUNT_UNVERIFIED = "ACCOUNT_UNVERIFIED"
    DEMO_VERIFIED = "DEMO_VERIFIED"
    LIVE_VERIFIED = "LIVE_VERIFIED"
    ERROR = "ERROR"

    ALL = (
        DISCONNECTED,
        CONNECTING,
        CONNECTED,
        AUTHENTICATION_FAILED,
        BROKER_UNAVAILABLE,
        TERMINAL_UNAVAILABLE,
        ACCOUNT_UNVERIFIED,
        DEMO_VERIFIED,
        LIVE_VERIFIED,
        ERROR,
    )

    #: States in which a session exists and may answer reads.
    OPEN_STATES = (CONNECTED, DEMO_VERIFIED, LIVE_VERIFIED)

    #: States in which the environment has been proved to match the declaration.
    VERIFIED_STATES = (DEMO_VERIFIED, LIVE_VERIFIED)


class MT5ConnectionError(RuntimeError):
    """A connection attempt failed.  ``state`` names which way it failed."""

    state = MT5ConnectionState.ERROR

    def __init__(self, message: str, *, state: str | None = None, code: str = "") -> None:
        super().__init__(message)
        # A subclass may pin its own stable code; otherwise the state is the code.
        self.code = code or getattr(type(self), "code", "") or self.state
        if state:
            self.state = state


class MT5EnvironmentRefused(MT5ConnectionError):
    """The environment could not be proved to match the declaration."""

    state = MT5ConnectionState.ACCOUNT_UNVERIFIED
    code = "MT5_ENVIRONMENT_REFUSED"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_bool(value: Any) -> bool | None:
    """Read a tri-state flag, because "absent" is not "false"."""

    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "demo"):
        return True
    if text in ("0", "false", "no", "live", "real"):
        return False
    return None


def verify_demo_environment(payload: Mapping[str, Any]) -> tuple[bool, str]:
    """Decide whether a broker account payload is a verified demo account.

    Returns ``(verified, reason)``.  Anything other than an explicit demo
    classification is a refusal — including a missing field, which is the case
    this function exists to catch: an older gateway that never reported
    ``is_demo`` used to be accepted silently.
    """

    if not isinstance(payload, Mapping):
        return False, "the account payload is not an object"

    environment = str(payload.get("environment") or "").strip().lower()
    if environment == "live":
        return False, "the payload declares a live environment"
    if environment == "demo":
        return True, "the payload declares a demo environment"

    is_demo = _as_bool(payload.get("is_demo"))
    if is_demo is None:
        # The account number is intentionally not consulted: demo and live
        # accounts share the same numbering at most brokers.
        return False, (
            "the payload does not say whether the account is demo or live; "
            "an unverified environment is refused rather than assumed"
        )
    if is_demo is False:
        return False, "the payload reports a live account"
    return True, "the payload reports a demo account"


def verify_live_environment(payload: Mapping[str, Any]) -> tuple[bool, str]:
    """Decide whether a broker account payload is a verified **live** account.

    The mirror of :func:`verify_demo_environment`, and equally fail-closed: a
    payload that does not *say* it is live is refused, so a gateway that omits
    the field can never be mistaken for a real-money account.
    """

    if not isinstance(payload, Mapping):
        return False, "the account payload is not an object"

    environment = str(payload.get("environment") or "").strip().lower()
    if environment == "demo":
        return False, "the payload declares a demo environment"
    if environment == "live":
        return True, "the payload declares a live environment"

    is_demo = _as_bool(payload.get("is_demo"))
    if is_demo is None:
        return False, (
            "the payload does not say whether the account is demo or live; "
            "an unverified environment is refused rather than assumed"
        )
    if is_demo is True:
        return False, "the payload reports a demo account"
    return True, "the payload reports a live account"


@dataclass
class MT5Link:
    """Everything known about one account's MT5 link, in one place."""

    account_id: str
    state: str = MT5ConnectionState.DISCONNECTED
    reason: str = ""
    attempts: int = 0
    connects: int = 0
    heartbeats: int = 0
    failures: int = 0
    #: AM-2: which environment the session *declared*. A link remembers it so a
    #: heartbeat re-verifies the same direction the session was opened in.
    environment: str = "demo"
    verified_demo: bool = False
    verified_live: bool = False
    server: str = ""
    login_masked: str = ""
    connected_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error: str = ""
    next_retry_at: float | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    def record(self, state: str, reason: str = "") -> None:
        """Set the state and keep a short, bounded trail of how it got there."""

        self.state = state
        self.reason = reason
        self.history.append({"state": state, "reason": reason, "at": _utcnow().isoformat()})
        del self.history[:-20]

    @property
    def is_open(self) -> bool:
        return self.state in MT5ConnectionState.OPEN_STATES

    @property
    def verified(self) -> bool:
        """True when the environment was proved to match the declaration."""

        return bool(self.verified_demo or self.verified_live)

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "state": self.state,
            "reason": self.reason,
            "is_open": self.is_open,
            "environment": self.environment,
            "verified": self.verified,
            "verified_demo": self.verified_demo,
            "verified_live": self.verified_live,
            "server": self.server,
            "login": self.login_masked,
            "attempts": self.attempts,
            "connects": self.connects,
            "heartbeats": self.heartbeats,
            "failures": self.failures,
            "connected_at": self.connected_at.isoformat() if self.connected_at else None,
            "last_heartbeat_at": (
                self.last_heartbeat_at.isoformat() if self.last_heartbeat_at else None
            ),
            "last_error": self.last_error,
            "last_error_at": (
                self.last_error_at.isoformat() if self.last_error_at else None
            ),
            "next_retry_in_seconds": (
                None
                if self.next_retry_at is None
                else round(max(0.0, self.next_retry_at - time.monotonic()), 1)
            ),
            "history": list(self.history),
        }


def _notify(event: str, message: str, **fields: Any) -> None:
    """Send a monitoring event without ever blocking or failing a connection.

    Delivery is a courtesy, not a control: an unconfigured Telegram token or a
    network problem must not turn a verified session into a failed one.
    """

    try:
        from app.observability.notifications import notify_async

        notify_async(event, message, **fields)
    except Exception:  # noqa: BLE001 - monitoring must never break trading
        logger.debug("MT5 notification could not be queued", extra={"event": event})


def _mask(value: str) -> str:
    """Never echo a login in full; the console shows the last four digits."""

    text = (value or "").strip()
    if not text:
        return ""
    if len(text) <= 4:
        return "****"
    return f"****{text[-4:]}"



class MT5ConnectionManager:
    """Opens, verifies, watches and closes MT5 sessions, one per account.

    The manager never talks to a terminal directly.  It is given a *client*
    (``MT5GatewayClient`` in production, a fake in tests) and is responsible for
    what a bare HTTP client does not do: refusing an unverified environment,
    backing off, heartbeating, and naming a failure precisely enough that an
    operator can act on it.
    """

    #: Exponential backoff, capped.  Deliberately not configurable: an operator
    #: who wants a faster retry should fix the terminal, not tighten the loop.
    BACKOFF_BASE_SECONDS = 2.0
    BACKOFF_MAX_SECONDS = 60.0

    def __init__(
        self,
        config: Settings | None = None,
        *,
        client_factory: Callable[[], Any] | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        heartbeat: bool = False,
    ) -> None:
        self.config = config or settings
        self._client_factory = client_factory
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._links: dict[str, MT5Link] = {}
        self._clients: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._heartbeat_enabled = heartbeat
        self._heartbeat_thread: threading.Thread | None = None
        self._stop = threading.Event()

    # --- gates ---------------------------------------------------------
    def refusal(self) -> str:
        """The reason no MT5 session may be opened, or an empty string.

        AM-2: ``demo`` and ``live`` are both openable.  A live session needs the
        AM-1 conjunction *and* ``MT5_LIVE_TRADING_ENABLED``, because the two
        switches say different things: the conjunction permits real money, the
        MT5 flag says this connector is the one carrying it.  ``unset`` remains a
        refusal — "unset" and "demo" are different facts.
        """

        if not self.config.mt5_enabled:
            return "MT5_ENABLED is false; the connector is switched off"
        environment = str(self.config.mt5_environment).strip().lower()
        if environment == "demo":
            if self.config.mt5_live_trading_enabled:
                return (
                    "MT5_LIVE_TRADING_ENABLED=true contradicts "
                    "MT5_ENVIRONMENT=demo"
                )
            return ""
        if environment == "live":
            if not self.config.mt5_live_trading_enabled:
                return (
                    "MT5_ENVIRONMENT=live requires MT5_LIVE_TRADING_ENABLED=true: "
                    "the environment says where to connect, the flag says this "
                    "connector may carry real money"
                )
            if not self.config.live_trading_permitted:
                return (
                    "MT5_ENVIRONMENT=live needs the full live conjunction: "
                    + "; ".join(self.config.live_blocking_reasons)
                )
            return ""
        return (
            "MT5_ENVIRONMENT must be explicitly 'demo' or 'live' (it is "
            f"{environment or 'unset'!r})"
        )

    def require_permitted(self) -> None:
        reason = self.refusal()
        if reason:
            raise MT5EnvironmentRefused(reason)

    # --- link bookkeeping ----------------------------------------------
    def link(self, account_id: str) -> MT5Link:
        with self._lock:
            link = self._links.get(account_id)
            if link is None:
                link = MT5Link(account_id=account_id)
                self._links[account_id] = link
            return link

    def links(self) -> list[dict[str, Any]]:
        with self._lock:
            return [link.to_dict() for link in self._links.values()]

    def reset(self) -> None:
        with self._lock:
            self.stop_heartbeat()
            for account_id in list(self._clients):
                self._close_client(account_id)
            self._links.clear()

    def _client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        from app.broker.mt5_gateway import MT5GatewayClient

        return MT5GatewayClient.from_settings(self.config)

    def _close_client(self, account_id: str) -> None:
        client = self._clients.pop(account_id, None)
        if client is None:
            return
        try:
            client.stop_session(account_id)
        except Exception:  # noqa: BLE001 - teardown is always best effort
            logger.debug(
                "MT5 session stop failed",
                extra={"event": "mt5_stop_session_failed", "account": account_id},
            )


    # --- connect -------------------------------------------------------
    def connect(
        self,
        account_id: str,
        *,
        credentials: Mapping[str, Any] | None = None,
        symbols: list[str] | None = None,
        retries: int | None = None,
    ) -> dict[str, Any]:
        """Open and *verify* one account's session.

        Returns the verified account payload.  Raises when the environment cannot
        be proved to match the declaration — there is no "connected but
        unverified" return value for a caller to use by mistake.  The declared
        environment decides which proof is required: a demo session must prove a
        demo account, a live session must prove a real one (AM-2).
        """

        self.require_permitted()
        environment = str(self.config.mt5_environment).strip().lower()
        verify = (
            verify_live_environment if environment == "live" else verify_demo_environment
        )
        verified_state = (
            MT5ConnectionState.LIVE_VERIFIED
            if environment == "live"
            else MT5ConnectionState.DEMO_VERIFIED
        )
        link = self.link(account_id)
        link.environment = environment
        with self._lock:
            link.record(MT5ConnectionState.CONNECTING)
            link.next_retry_at = None

        attempts = 1 if retries is None else max(1, int(retries))
        last_error: MT5ConnectionError | None = None

        for attempt in range(1, attempts + 1):
            link.attempts = attempt
            try:
                client = self._client()
                self._clients[account_id] = client
                client.start_session(
                    account_id,
                    **dict(credentials or {}),
                    environment=environment,
                    symbols=symbols or None,
                )
                payload = client.account(account_id)
            except MT5EnvironmentRefused:
                raise
            except Exception as exc:  # noqa: BLE001 - translated below
                state = self._classify(exc)
                last_error = MT5ConnectionError(
                    str(exc), state=state, code=str(getattr(exc, "code", state))
                )
                link.failures += 1
                link.last_error = str(exc)
                link.last_error_at = _utcnow()
                link.record(state, str(exc))
                logger.warning(
                    "MT5 connect attempt %s/%s failed",
                    attempt,
                    attempts,
                    extra={
                        "event": "mt5_connect_failed",
                        "account": account_id,
                        "state": state,
                        "error": str(exc)[:200],
                    },
                )
                self._close_client(account_id)
                if attempt >= attempts or not self.config.mt5_reconnect_enabled:
                    _notify(
                        "broker_connection_failure",
                        f"MT5 connection failed for {account_id} ({state})",
                        account=account_id,
                    )
                if attempt < attempts and self.config.mt5_reconnect_enabled:
                    delay = self.backoff(attempt)
                    link.next_retry_at = self._clock() + delay
                    self._sleep(delay)
                    continue
                raise last_error from exc

            verified, reason = verify(payload)
            if not verified:
                link.verified_demo = False
                link.verified_live = False
                link.record(MT5ConnectionState.ACCOUNT_UNVERIFIED, reason)
                self._close_client(account_id)
                _notify(
                    "mt5_account_refused",
                    f"MT5 account refused: {reason}",
                    account=account_id,
                )
                raise MT5EnvironmentRefused(reason)

            link.verified_demo = environment == "demo"
            link.verified_live = environment == "live"
            link.server = str(payload.get("server") or "")
            link.login_masked = _mask(str(payload.get("login") or ""))
            link.connected_at = _utcnow()
            link.last_heartbeat_at = link.connected_at
            link.connects += 1
            link.record(verified_state, reason)
            logger.info(
                "MT5 %s account verified",
                environment,
                extra={
                    "event": f"mt5_{environment}_verified",
                    "account": account_id,
                    "server": link.server,
                    "login": link.login_masked,
                },
            )
            # The masked login and the server are the only account facts that
            # ever leave this process in a notification.
            _notify(
                f"mt5_{environment}_verified",
                f"MT5 {environment} verified: {link.server or 'server unknown'} "
                f"({link.login_masked or 'login unknown'})",
                account=account_id,
            )
            if self._heartbeat_enabled:
                self._start_heartbeat()
            return dict(payload)

        raise last_error or MT5ConnectionError("the MT5 connection failed")

    def disconnect(self, account_id: str) -> dict[str, Any]:
        link = self.link(account_id)
        with self._lock:
            self._close_client(account_id)
            link.verified_demo = False
            link.verified_live = False
            link.record(MT5ConnectionState.DISCONNECTED)
        logger.info(
            "MT5 session closed",
            extra={"event": "mt5_disconnected", "account": account_id},
        )
        _notify("mt5_disconnected", f"MT5 session closed for {account_id}", account=account_id)
        return link.to_dict()

    def reconnect(self, account_id: str, **kwargs: Any) -> dict[str, Any]:
        self.disconnect(account_id)
        return self.connect(account_id, **kwargs)

    def is_connected(self, account_id: str) -> bool:
        return self.link(account_id).state in MT5ConnectionState.VERIFIED_STATES

    def client_for(self, account_id: str) -> Any:
        """The open client for ``account_id``, or a refusal.

        Reads (quotes, candles, positions, history) go through the client this
        manager opened, so they cannot accidentally reach a session whose
        environment was never proved to match the declaration.
        """

        link = self.link(account_id)
        if not link.is_open or not link.verified:
            raise MT5EnvironmentRefused(
                "no verified session is open for this account "
                f"(state {link.state}); open one before reading",
                state=MT5ConnectionState.DISCONNECTED,
                code="MT5_NOT_CONNECTED",
            )
        client = self._clients.get(account_id)
        if client is None:  # pragma: no cover - defensive
            raise MT5ConnectionError(
                "the session state says open but no client is available",
                state=MT5ConnectionState.ERROR,
            )
        return client


    # --- heartbeat -----------------------------------------------------
    def heartbeat(self, account_id: str) -> dict[str, Any]:
        """Poll the gateway for one account; a heartbeat never raises."""

        link = self.link(account_id)
        client = self._clients.get(account_id)
        if client is None:
            return link.to_dict()
        try:
            payload = client.status(account_id)
        except Exception as exc:  # noqa: BLE001 - a heartbeat must not raise
            link.failures += 1
            link.last_error = str(exc)
            link.last_error_at = _utcnow()
            link.record(self._classify(exc), str(exc))
            logger.warning(
                "MT5 heartbeat failed",
                extra={
                    "event": "mt5_heartbeat_failed",
                    "account": account_id,
                    "state": link.state,
                },
            )
            return link.to_dict()

        if link.environment == "live":
            verified, reason = verify_live_environment(payload)
            verified_state = MT5ConnectionState.LIVE_VERIFIED
        else:
            verified, reason = verify_demo_environment(payload)
            verified_state = MT5ConnectionState.DEMO_VERIFIED
        link.heartbeats += 1
        link.last_heartbeat_at = _utcnow()
        if not verified:
            # An account that stops proving the environment it declared is
            # demoted immediately.
            link.verified_demo = False
            link.verified_live = False
            link.record(MT5ConnectionState.ACCOUNT_UNVERIFIED, reason)
            return link.to_dict()
        link.verified_demo = link.environment == "demo"
        link.verified_live = link.environment == "live"
        link.state = verified_state
        link.reason = reason
        return link.to_dict()

    def _start_heartbeat(self) -> None:
        if self._heartbeat_thread and self._heartbeat_thread.is_alive():
            return
        self._stop.clear()
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name="mt5-heartbeat", daemon=True
        )
        self._heartbeat_thread.start()

    def _heartbeat_loop(self) -> None:
        interval = max(1.0, float(self.config.mt5_heartbeat_interval))
        while not self._stop.wait(interval):
            for account_id in list(self._clients):
                self.heartbeat(account_id)

    def stop_heartbeat(self) -> None:
        self._stop.set()
        thread = self._heartbeat_thread
        if thread and thread.is_alive():
            thread.join(timeout=2.0)
        self._heartbeat_thread = None

    # --- helpers -------------------------------------------------------
    def backoff(self, attempt: int) -> float:
        """Exponential backoff, capped, without jitter (deterministic tests)."""

        delay = self.BACKOFF_BASE_SECONDS * (2 ** max(0, attempt - 1))
        return min(self.BACKOFF_MAX_SECONDS, delay)

    @staticmethod
    def _classify(exc: Exception) -> str:
        """Map a client failure onto one of the nine states."""

        code = str(getattr(exc, "code", "") or "").upper()
        text = str(exc).lower()
        if code in ("UNAUTHORIZED", "AUTHENTICATION_FAILED", "ACCOUNT_MISMATCH"):
            return MT5ConnectionState.AUTHENTICATION_FAILED
        if code in ("CREDENTIALS_INCOMPLETE",) or "credential" in text:
            return MT5ConnectionState.AUTHENTICATION_FAILED
        if code in ("GATEWAY_UNREACHABLE", "GATEWAY_TIMEOUT", "BROKER_UNAVAILABLE"):
            return MT5ConnectionState.BROKER_UNAVAILABLE
        if code in ("TERMINAL_UNAVAILABLE",) or "terminal" in text:
            return MT5ConnectionState.TERMINAL_UNAVAILABLE
        if "timed out" in text or "timeout" in text:
            return MT5ConnectionState.BROKER_UNAVAILABLE
        return MT5ConnectionState.ERROR


def reset_connections() -> None:
    """Drop every cached link (tests, and a deliberate operator reset)."""

    manager.reset()


#: One manager for the process, matching the other singletons in this codebase
#: (``app.engines.supervisor.supervisor``, ``app.execution.scheduler.scheduler``).
manager = MT5ConnectionManager()

