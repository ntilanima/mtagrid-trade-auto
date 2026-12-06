"""Per-account broker verification.

A stored secret is not a session.  This module is what turns one into the
other, for exactly one account, and reports precisely what happened:

* ``verified``        the broker answered for this account and the snapshot is
                     real data with a capture time;
* ``unsupported``     the broker has no per-account session in this build
                     (MT5 until M3) — no connection is attempted;
* ``locked``          the account is live and live accounts are locked;
* ``failed``          authentication, transport or parsing failed.

Nothing here places an order or changes broker state.  The session it uses has a
read-only payload allow-list (`app/broker/ctrader_session.py`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from app.broker.ctrader_session import CTraderAccountSession
from app.broker.errors import BrokerError
from app.broker.mt5_gateway import MT5GatewayClient, gateway_configured
from app.config import Settings, settings

__all__ = [
    "AccountVerifier",
    "CTraderVerifier",
    "MT5Verifier",
    "VerificationResult",
    "default_verifier_factory",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VerificationResult:
    """The outcome of one verification attempt."""

    broker: str
    environment: str
    verified: bool
    code: str = ""
    detail: str = ""
    attempted: bool = True
    snapshot: dict[str, Any] | None = None
    warnings: tuple[str, ...] = ()
    verified_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def status(self) -> str:
        if self.verified:
            return "verified"
        # A locked account is a policy answer, not a missing implementation, so
        # it is reported before the "nothing was attempted" branch.
        if self.code == "LIVE_ACCOUNT_LOCKED":
            return "locked"
        if not self.attempted:
            return "unsupported"
        return "failed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "environment": self.environment,
            "status": self.status,
            "verified": self.verified,
            "attempted": self.attempted,
            "code": self.code,
            "detail": self.detail,
            "snapshot": self.snapshot,
            "warnings": list(self.warnings),
            "verified_at": self.verified_at.isoformat(),
        }


class AccountVerifier(Protocol):
    """One broker's verification strategy."""

    def verify(
        self, account: Mapping[str, Any], credentials: Mapping[str, str]
    ) -> VerificationResult: ...


def _failure(
    account: Mapping[str, Any], code: str, detail: str, *, attempted: bool = True
) -> VerificationResult:
    return VerificationResult(
        broker=str(account.get("broker") or ""),
        environment=str(account.get("environment") or ""),
        verified=False,
        code=code,
        detail=detail[:240],
        attempted=attempted,
    )


class CTraderVerifier:
    """Open a read-only session as the account and read its real snapshot."""

    def __init__(
        self,
        *,
        config: Settings | None = None,
        session_factory: Callable[..., CTraderAccountSession] | None = None,
    ) -> None:
        self.config = config or settings
        self._session_factory = session_factory or CTraderAccountSession

    def verify(
        self, account: Mapping[str, Any], credentials: Mapping[str, str]
    ) -> VerificationResult:
        environment = str(account.get("environment") or "").lower()
        if environment == "live" and not self.config.live_trading_permitted:
            # AM-2: the refusal is the *conjunction*, not the broker. Once the
            # deployment permits live and this account is authorised, the
            # read-only session is opened exactly like a demo one (a read places
            # no order — Article 1.11).
            return _failure(
                account,
                "LIVE_ACCOUNT_LOCKED",
                "A live cTrader account needs the AM-1 conjunction and its own "
                "recorded authorisation before a session is opened: "
                + "; ".join(self.config.live_blocking_reasons),
                attempted=False,
            )
        try:
            session = self._session_factory(
                credentials, environment=environment, config=self.config
            )
        except Exception as exc:  # noqa: BLE001 - a refusal is an answer
            return _failure(
                account,
                str(getattr(exc, "code", type(exc).__name__)),
                str(exc),
            )
        try:
            snapshot = session.snapshot()
        except Exception as exc:  # noqa: BLE001 - transport or broker refusal
            logger.warning(
                "cTrader account verification failed",
                extra={
                    "event": "ctrader_verify_failed",
                    "account_id": account.get("id"),
                    "code": getattr(exc, "code", type(exc).__name__),
                },
            )
            return _failure(
                account,
                str(getattr(exc, "code", type(exc).__name__)),
                str(exc),
            )
        finally:
            try:
                session.close()
            except Exception:  # pragma: no cover - teardown is best effort
                logger.debug(
                    "cTrader verification session close failed",
                    extra={"event": "ctrader_verify_close_failed"},
                )

        payload = snapshot.to_dict()
        return VerificationResult(
            broker="ctrader",
            environment=snapshot.environment,
            verified=True,
            code="VERIFIED",
            detail=(
                f"cTrader {snapshot.environment} session verified for "
                f"{snapshot.masked_account}"
            ),
            attempted=True,
            snapshot=payload,
            warnings=tuple(snapshot.warnings),
        )


class MT5Verifier:
    """Read a real demo account through the Windows gateway.

    The gateway owns the terminal process; this verifier asks it to authenticate
    *that* account, then reads the account, its symbol table and its positions.
    When no gateway is configured the answer is ``unsupported`` — no terminal was
    contacted and no balance is claimed.
    """

    def __init__(
        self,
        *,
        config: Settings | None = None,
        client_factory: Callable[[Settings | None], MT5GatewayClient] | None = None,
    ) -> None:
        self.config = config or settings
        self._client_factory = client_factory or (
            lambda cfg: MT5GatewayClient.from_settings(cfg)
        )

    @staticmethod
    def _mask(login: str) -> str:
        text = (login or "").strip()
        if not text:
            return ""
        return f"****{text[-4:]}" if len(text) > 4 else "****"

    def verify(
        self, account: Mapping[str, Any], credentials: Mapping[str, str]
    ) -> VerificationResult:
        environment = str(account.get("environment") or "").lower()
        if environment == "live" and not self.config.live_trading_permitted:
            # AM-2: the refusal is the conjunction, not the broker. A live read
            # places no order, so once the deployment permits live it opens like
            # a demo one (Article 1.11) — and the gateway still re-verifies the
            # environment in both directions.
            return _failure(
                account,
                "LIVE_ACCOUNT_LOCKED",
                "A live MT5 account needs the AM-1 conjunction and its own "
                "recorded authorisation before a session is opened: "
                + "; ".join(self.config.live_blocking_reasons),
                attempted=False,
            )
        if not gateway_configured(self.config):
            return _failure(
                account,
                "MT5_GATEWAY_NOT_CONFIGURED",
                "Set MT5_BRIDGE_URL and MT5_BRIDGE_TOKEN to the Windows gateway. "
                "No terminal was contacted and no balance is claimed.",
                attempted=False,
            )
        missing = [
            name
            for name in ("login", "password", "server")
            if not (credentials.get(name) or "").strip()
        ]
        if missing:
            return _failure(
                account,
                "CREDENTIALS_INCOMPLETE",
                "the MT5 session needs " + ", ".join(missing),
                attempted=False,
            )

        symbols = [str(item).upper() for item in (account.get("symbols") or [])]
        try:
            client = self._client_factory(self.config)
            client.start_session(
                str(account.get("id") or ""),
                login=str(credentials["login"]),
                password=str(credentials["password"]),
                server=str(credentials["server"]),
                environment=environment or "demo",
                # AM-2: a live declaration must also claim its authorisation;
                # the gateway checks that claim against its own permission.
                live_authorised=bool(account.get("live_trading_authorised")),
                symbols=symbols or None,
            )
            raw = client.account(str(account.get("id") or ""))
            positions = client.positions(str(account.get("id") or ""))
            try:
                orders = client.orders(str(account.get("id") or ""))
            except BrokerError:  # pragma: no cover - optional read
                orders = []
            try:
                symbol_rows = client.symbols(str(account.get("id") or ""))
            except BrokerError:  # pragma: no cover - optional read
                symbol_rows = []
        except BrokerError as exc:
            return _failure(
                account, str(getattr(exc, "code", type(exc).__name__)), str(exc)
            )
        except Exception as exc:  # noqa: BLE001 - a refusal is an answer
            return _failure(account, type(exc).__name__, str(exc))

        login = str(raw.get("login") or credentials.get("login") or "")
        balance = None if raw.get("balance") is None else float(raw["balance"])
        equity = None if raw.get("equity") is None else float(raw["equity"])
        snapshot = {
            "account": self._mask(login),
            "account_id": login,
            "broker": "mt5",
            "environment": environment or "demo",
            "currency": raw.get("currency"),
            "balance": balance,
            "equity": equity,
            "equity_source": "terminal equity" if equity is not None else "unavailable",
            "margin_used": None if raw.get("margin") is None else float(raw["margin"]),
            "margin_free": (
                None if raw.get("margin_free") is None else float(raw["margin_free"])
            ),
            "leverage": None if raw.get("leverage") is None else float(raw["leverage"]),
            "money_digits": None,
            "positions": [
                {
                    "position_id": str(row.get("ticket")),
                    "symbol": row.get("symbol"),
                    "volume": row.get("volume"),
                    "entry_price": row.get("price_open"),
                    "stop_price": row.get("sl") or None,
                    "target_price": row.get("tp") or None,
                    "protection": bool(row.get("sl")),
                }
                for row in positions or []
            ],
            "pending_orders": [
                {
                    "order_id": str(row.get("ticket")),
                    "symbol": row.get("symbol"),
                    "side": row.get("side"),
                    "price": row.get("price"),
                }
                for row in orders or []
            ],
            "positions_count": len(positions or []),
            "pending_orders_count": len(orders or []),
            "symbols_count": len(symbol_rows or []),
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "warnings": [],
        }
        return VerificationResult(
            broker="mt5",
            environment="demo",
            verified=True,
            code="VERIFIED",
            detail=f"MT5 demo session verified for {snapshot['account']}",
            attempted=True,
            snapshot=snapshot,
        )


def default_verifier_factory(broker: str) -> AccountVerifier | None:
    name = (broker or "").strip().lower()
    if name == "ctrader":
        return CTraderVerifier()
    if name == "mt5":
        return MT5Verifier()
    return None
