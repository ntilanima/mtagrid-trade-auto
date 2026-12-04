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
        if environment == "live":
            return _failure(
                account,
                "LIVE_ACCOUNT_LOCKED",
                "Live cTrader accounts are locked in this build; verify with a demo "
                "account and keep the live one registered but disabled.",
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
    """MT5 needs the Windows gateway (M3); it refuses rather than pretending."""

    def verify(
        self, account: Mapping[str, Any], credentials: Mapping[str, str]
    ) -> VerificationResult:
        return _failure(
            account,
            "ACCOUNT_SCOPED_SESSION_NOT_IMPLEMENTED",
            "A per-account MT5 session is M3 work: it needs the Windows gateway with "
            "one terminal per account. No terminal was contacted and no balance is "
            "claimed.",
            attempted=False,
        )


def default_verifier_factory(broker: str) -> AccountVerifier | None:
    name = (broker or "").strip().lower()
    if name == "ctrader":
        return CTraderVerifier()
    if name == "mt5":
        return MT5Verifier()
    return None
