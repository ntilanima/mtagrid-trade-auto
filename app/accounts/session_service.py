"""Read-only per-account broker sessions for the console and the API.

``AccountService`` owns the registry; this service owns short-lived sessions
that read what the broker published for one account and then close.  It never
places an order: the session it uses has a read-only payload allow-list.

Every method that cannot run says why.  A live account, a missing credential, a
broker without a per-account session (MT5 until M3) and a transport failure all
return a machine code instead of an empty-looking success.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from app.accounts.service import AccountService, AccountValidationError
from app.broker.ctrader_session import CTraderAccountSession
from app.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import TrackedPosition

__all__ = ["AccountSessionService", "SessionUnavailable"]

logger = logging.getLogger(__name__)


class SessionUnavailable(AccountValidationError):
    """A session could not be opened, with a stable reason code."""

    code = "SESSION_UNAVAILABLE"
    status_code = 409


class AccountSessionService:
    """Open, use and close one account's read-only cTrader session."""

    def __init__(
        self,
        *,
        accounts: AccountService | None = None,
        config: Settings | None = None,
        session_factory: Callable[..., CTraderAccountSession] | None = None,
        session_factory_db=None,
    ) -> None:
        self.accounts = accounts or AccountService()
        self.config = config or settings
        self._session_factory = session_factory or CTraderAccountSession
        self._db = session_factory_db or SessionLocal

    # --- plumbing -----------------------------------------------------
    def _open(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> tuple[CTraderAccountSession, dict[str, Any]]:
        account = self.accounts.get_account(account_id, owner_scope=owner_scope)
        if account["broker"] != "ctrader":
            raise SessionUnavailable(
                f"a per-account session for {account['broker']!r} is not implemented "
                "in this build (MT5 arrives in M3)",
                code="ACCOUNT_SCOPED_SESSION_NOT_IMPLEMENTED",
            )
        if not account["credentials"]["present"]:
            raise SessionUnavailable(
                "no credentials are stored for this account",
                code="CREDENTIALS_MISSING",
            )
        credentials = self.accounts.get_credentials(
            account_id, owner_scope=owner_scope
        )
        try:
            session = self._session_factory(
                credentials,
                environment=account["environment"],
                config=self.config,
            )
        except Exception as exc:  # noqa: BLE001 - a refusal is an answer
            raise SessionUnavailable(
                str(exc), code=str(getattr(exc, "code", "SESSION_UNAVAILABLE"))
            ) from exc
        return session, account

    # --- reads --------------------------------------------------------
    def snapshot(self, account_id: str, *, owner_scope: str | None = None) -> dict:
        session, account = self._open(account_id, owner_scope=owner_scope)
        try:
            payload = session.snapshot().to_dict()
        finally:
            session.close()
        return {"account_id": account_id, "name": account["name"], **payload}

    def session_health(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict:
        """Open the session and report its diagnostics, then close it."""

        session, account = self._open(account_id, owner_scope=owner_scope)
        try:
            health = session.health()
        finally:
            session.close()
        return {
            "account_id": account_id,
            "name": account["name"],
            "status": account["status"],
            **health,
        }

    def discover_accounts(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict:
        """The accounts this token may trade, from the documented 2149 request."""

        session, account = self._open(account_id, owner_scope=owner_scope)
        try:
            discovered = session.discover_accounts()
            own = session.account_id
        finally:
            session.close()
        return {
            "account_id": account_id,
            "environment": account["environment"],
            "discovered": discovered,
            "matches_registered": any(
                item.get("account_id") == own for item in discovered
            ),
            "note": (
                "Account discovery reads the token's account list. A registered "
                "account whose id is absent is not tradable by this token."
            ),
        }

    def symbols(
        self,
        account_id: str,
        symbols: list[str] | None = None,
        *,
        owner_scope: str | None = None,
    ) -> dict:
        session, account = self._open(account_id, owner_scope=owner_scope)
        try:
            wanted = symbols or list(account.get("symbols") or [])
            specs = session.symbol_specs(wanted)
        finally:
            session.close()
        return {
            "account_id": account_id,
            "requested": wanted,
            "symbols": specs,
            "listed": sum(1 for row in specs if row.get("listed")),
            "note": (
                "Symbol ids and volume specifications come from the broker; an "
                "unlisted symbol is reported, never given a guessed specification."
            ),
        }

    def candles(
        self,
        account_id: str,
        symbol: str,
        timeframe: str,
        count: int = 300,
        *,
        owner_scope: str | None = None,
    ) -> dict:
        session, _account = self._open(account_id, owner_scope=owner_scope)
        try:
            frame = session.candles(symbol, timeframe, count)
        finally:
            session.close()
        rows = []
        for row in frame.to_dict(orient="records"):
            rows.append(
                {
                    "timestamp": row["timestamp"].isoformat()
                    if hasattr(row["timestamp"], "isoformat")
                    else str(row["timestamp"]),
                    "open": row["open"],
                    "high": row["high"],
                    "low": row["low"],
                    "close": row["close"],
                    "volume": row.get("volume", 0.0),
                }
            )
        return {
            "account_id": account_id,
            "symbol": symbol.upper(),
            "timeframe": timeframe.upper(),
            "count": len(rows),
            "source": "ctrader",
            "is_synthetic": False,
            "candles": rows,
        }

    def positions(self, account_id: str, *, owner_scope: str | None = None) -> dict:
        session, _account = self._open(account_id, owner_scope=owner_scope)
        try:
            positions = session.positions()
            orders = session.pending_orders()
        finally:
            session.close()
        return {
            "account_id": account_id,
            "positions": positions,
            "pending_orders": orders,
            "count": len(positions),
            "pending_count": len(orders),
        }

    def deals(
        self, account_id: str, days: int = 7, *, owner_scope: str | None = None
    ) -> dict:
        session, _account = self._open(account_id, owner_scope=owner_scope)
        try:
            deals = session.deals(days=days)
        finally:
            session.close()
        return {"account_id": account_id, "days": days, "deals": deals}

    def reconciliation(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict:
        """Compare this account's broker positions with locally tracked ones.

        Rows written before accounts existed carry no account id.  They are
        included, and the answer says so, because silently comparing against an
        empty set would look clean when it is merely uninformed.
        """

        db = self._db()
        try:
            rows = db.execute(
                select(TrackedPosition).where(
                    TrackedPosition.broker == "ctrader",
                    TrackedPosition.status == "open",
                )
            ).scalars().all()
            scoped = [row for row in rows if getattr(row, "account_id", None) == account_id]
            considered = scoped if scoped else rows
            tracked_ids = {str(row.position_id) for row in considered}
            scope = "account" if scoped else (
                "broker-wide (rows predate accounts)" if rows else "none"
            )
        finally:
            db.close()

        session, _account = self._open(account_id, owner_scope=owner_scope)
        try:
            report = session.reconciliation(tracked_ids)
        finally:
            session.close()
        report["ledger_scope"] = scope
        report["tracked_count"] = len(tracked_ids)
        report["account_id"] = account_id
        return report
