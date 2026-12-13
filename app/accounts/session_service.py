"""Read-only per-account broker sessions for the console and the API.

``AccountService`` owns the registry; this service owns short-lived, *per
account* sessions and closes them again:

* cTrader: a WebSocket session with the account's own OAuth token;
* MT5: a request to the Windows gateway, which owns one terminal process for
  that account.

It never places an order.  The cTrader session has a read-only payload
allow-list, and the MT5 gateway routes here only expose reads and reconciliation.

Every method that cannot run says why.  A live account, a missing credential, a
broker without a per-account session and a transport failure all return a
machine code instead of an empty-looking success.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.accounts.service import AccountService, AccountValidationError
from app.broker.ctrader_session import CTraderAccountSession
from app.broker.mt5_gateway import MT5GatewayClient, gateway_configured
from app.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import TrackedPosition

__all__ = ["AccountSessionService", "SessionUnavailable"]

logger = logging.getLogger(__name__)


class SessionUnavailable(AccountValidationError):
    """A session could not be opened, with a stable reason code."""

    code = "SESSION_UNAVAILABLE"
    status_code = 409


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mask(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    return f"****{text[-4:]}" if len(text) > 4 else "****"


class AccountSessionService:
    """Open, use and close one account's read-only broker session."""

    def __init__(
        self,
        *,
        accounts: AccountService | None = None,
        config: Settings | None = None,
        session_factory: Callable[..., CTraderAccountSession] | None = None,
        gateway_factory: Callable[[], MT5GatewayClient] | None = None,
        session_factory_db=None,
    ) -> None:
        self.accounts = accounts or AccountService()
        self.config = config or settings
        self._session_factory = session_factory or CTraderAccountSession
        self._gateway_factory = gateway_factory
        self._db = session_factory_db or SessionLocal

    # --- plumbing -----------------------------------------------------
    def _account(self, account_id: str, owner_scope: str | None) -> dict[str, Any]:
        return self.accounts.get_account(account_id, owner_scope=owner_scope)

    def _credentials(self, account: Mapping[str, Any]) -> dict[str, str]:
        if not account["credentials"]["present"]:
            raise SessionUnavailable(
                "no credentials are stored for this account",
                code="CREDENTIALS_MISSING",
            )
        return self.accounts.get_credentials(str(account["id"]))

    def _require_live_permission(self, account: Mapping[str, Any]) -> None:
        """A live account needs the deployment conjunction *and* its own record.

        Reading a live balance is not an order, but it is the same money, so the
        same two keys open it: the deployment's AM-1 conjunction and the
        account's recorded authorisation. Neither is inferred.
        """

        if str(account.get("environment") or "").lower() != "live":
            return
        if not self.config.live_trading_permitted:
            raise SessionUnavailable(
                "live trading is not permitted by this deployment: "
                + "; ".join(self.config.live_blocking_reasons),
                code="LIVE_ACCOUNT_LOCKED",
            )
        if not account.get("live_trading_authorised"):
            raise SessionUnavailable(
                "this account has no recorded live authorisation",
                code="LIVE_ACCOUNT_NOT_AUTHORISED",
            )

    def _open_ctrader(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> tuple[CTraderAccountSession, dict[str, Any]]:
        account = self._account(account_id, owner_scope)
        self._require_live_permission(account)
        credentials = self._credentials(account)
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

    def _gateway(self) -> MT5GatewayClient:
        if self._gateway_factory is not None:
            return self._gateway_factory()
        if not gateway_configured(self.config):
            raise SessionUnavailable(
                "Set MT5_BRIDGE_URL and MT5_BRIDGE_TOKEN to the Windows gateway; "
                "no terminal is contacted without it.",
                code="MT5_GATEWAY_NOT_CONFIGURED",
            )
        try:
            return MT5GatewayClient.from_settings(self.config)
        except Exception as exc:  # noqa: BLE001
            raise SessionUnavailable(
                str(exc), code=str(getattr(exc, "code", "MT5_GATEWAY_NOT_CONFIGURED"))
            ) from exc

    def _open_mt5(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> tuple[MT5GatewayClient, dict[str, Any], dict[str, str]]:
        account = self._account(account_id, owner_scope)
        self._require_live_permission(account)
        credentials = self._credentials(account)
        missing = [
            name
            for name in ("login", "password", "server")
            if not (credentials.get(name) or "").strip()
        ]
        if missing:
            raise SessionUnavailable(
                "the stored MT5 credentials are incomplete: " + ", ".join(missing),
                code="CREDENTIALS_INCOMPLETE",
            )
        client = self._gateway()
        try:
            client.start_session(
                account_id,
                login=credentials["login"],
                password=credentials["password"],
                server=credentials["server"],
                environment=str(account.get("environment") or "demo").lower(),
                symbols=[str(item).upper() for item in account.get("symbols") or []]
                or None,
            )
        except Exception as exc:  # noqa: BLE001 - gateway refusal
            raise SessionUnavailable(
                str(exc), code=str(getattr(exc, "code", "SESSION_UNAVAILABLE"))
            ) from exc
        return client, account, credentials

    # --- paper ledger ---------------------------------------------------
    def _paper_ledger(self, account: Mapping[str, Any]):
        from app.paper.ledger import PaperLedger

        session = self._db()
        return session, PaperLedger(session, account, self.config)

    def _paper_snapshot(self, account_id: str, account: Mapping[str, Any]) -> dict:
        session, ledger = self._paper_ledger(account)
        try:
            ledger.settle()
            summary = ledger.account_summary()
            positions = [
                {
                    "position_id": str(row.id),
                    "symbol": row.symbol,
                    "side": str(row.direction).lower(),
                    "volume": float(row.lots),
                    "entry_price": float(row.entry_price),
                    "stop_price": float(row.stop_price) or None,
                    "target_price": float(row.target_price) or None,
                    "unrealised_pnl": None
                    if ledger.mark(row.symbol, row.timeframe) is None
                    else round(
                        ledger.unrealised(
                            row, ledger.mark(row.symbol, row.timeframe)
                        ),
                        2,
                    ),
                    "opened_at": row.opened_at.isoformat() if row.opened_at else None,
                }
                for row in ledger.positions()
            ]
            pending = [
                {
                    "order_id": str(row.id),
                    "client_order_id": row.client_order_id,
                    "symbol": row.symbol,
                    "side": row.direction.lower(),
                    "order_type": row.order_type.lower(),
                    "volume": float(row.volume),
                    "price": float(row.requested_price),
                    "stop_price": float(row.stop_price) or None,
                    "target_price": float(row.target_price) or None,
                }
                for row in ledger.pending_orders()
            ]
        finally:
            session.close()
        return {
            "account_id": account_id,
            "name": account["name"],
            "account": "",
            "broker": "paper",
            "environment": "paper",
            "currency": summary["currency"],
            "balance": summary["balance"],
            "equity": summary["equity"],
            "free_margin": summary["free_margin"],
            "margin_used": summary["used_margin"],
            "margin_free": summary["free_margin"],
            "margin_level": summary["margin_level"],
            "leverage": summary["leverage"],
            "equity_source": "paper ledger (balance+floating)",
            "positions": positions,
            "pending_orders": pending,
            "positions_count": len(positions),
            "pending_orders_count": len(pending),
            "captured_at": _now_iso(),
            "verified": False,
            "broker_connected": False,
            "simulated": True,
            "balance_status": "SIMULATED BALANCE",
            "warnings": [
                "this is a simulated ledger: no broker was contacted and the "
                "figures are not broker balances"
            ],
            **{key: summary[key] for key in (
                "floating_pnl",
                "realised_pnl",
                "daily_realised_pnl",
                "starting_balance",
                "drawdown_pct",
                "open_risk",
            )},
        }

    def _paper_positions(self, account_id: str, account: Mapping[str, Any]) -> dict:
        snapshot = self._paper_snapshot(account_id, account)
        return {
            "account_id": account_id,
            "positions": snapshot["positions"],
            "pending_orders": snapshot["pending_orders"],
            "count": snapshot["positions_count"],
            "pending_count": snapshot["pending_orders_count"],
            "simulated": True,
        }

    def _paper_deals(self, account_id: str, account: Mapping[str, Any]) -> dict:
        session, ledger = self._paper_ledger(account)
        try:
            trades = ledger.trades(limit=1000)
            rows = [
                {
                    "deal_id": str(trade.id),
                    "position_id": str(trade.position_id or ""),
                    "symbol": trade.symbol,
                    "side": str(trade.direction).lower(),
                    "volume": float(trade.lots),
                    "price": float(trade.exit_price),
                    "profit": float(trade.pnl),
                    "commission": None
                    if trade.commission is None
                    else float(trade.commission),
                    "swap": None if trade.swap is None else float(trade.swap),
                    "closed_at": trade.closed_at.isoformat()
                    if trade.closed_at
                    else None,
                    "comment": f"paper {trade.exit_reason}",
                }
                for trade in trades
            ]
        finally:
            session.close()
        return {"account_id": account_id, "deals": rows, "simulated": True}

    # --- dispatch ------------------------------------------------------
    def snapshot(self, account_id: str, *, owner_scope: str | None = None) -> dict:
        account = self._account(account_id, owner_scope)
        if str(account.get("execution_mode") or "").lower() == "paper":
            return self._paper_snapshot(account_id, account)
        if account["broker"] == "mt5":
            return self._mt5_snapshot(account_id, owner_scope=owner_scope)
        session, account = self._open_ctrader(account_id, owner_scope=owner_scope)
        try:
            payload = session.snapshot().to_dict()
        finally:
            session.close()
        return {"account_id": account_id, "name": account["name"], **payload}

    def symbols(
        self,
        account_id: str,
        symbols: list[str] | None = None,
        *,
        owner_scope: str | None = None,
    ) -> dict:
        account = self._account(account_id, owner_scope)
        wanted = symbols or list(account.get("symbols") or [])
        if account["broker"] == "mt5":
            return self._mt5_symbols(account_id, wanted, owner_scope=owner_scope)
        session, account = self._open_ctrader(account_id, owner_scope=owner_scope)
        try:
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
        account = self._account(account_id, owner_scope)
        if account["broker"] == "mt5":
            return self._mt5_candles(
                account_id, symbol, timeframe, count, owner_scope=owner_scope
            )
        session, _account = self._open_ctrader(account_id, owner_scope=owner_scope)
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
        account = self._account(account_id, owner_scope)
        if str(account.get("execution_mode") or "").lower() == "paper":
            return self._paper_positions(account_id, account)
        if account["broker"] == "mt5":
            return self._mt5_positions(account_id, owner_scope=owner_scope)
        session, _account = self._open_ctrader(account_id, owner_scope=owner_scope)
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
        account = self._account(account_id, owner_scope)
        if str(account.get("execution_mode") or "").lower() == "paper":
            return self._paper_deals(account_id, account)
        if account["broker"] == "mt5":
            return self._mt5_deals(account_id, days, owner_scope=owner_scope)
        session, _account = self._open_ctrader(account_id, owner_scope=owner_scope)
        try:
            deals = session.deals(days=days)
        finally:
            session.close()
        return {"account_id": account_id, "days": days, "deals": deals}

    def session_health(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict:
        account = self._account(account_id, owner_scope)
        if account["broker"] == "mt5":
            return self._mt5_health(account_id, owner_scope=owner_scope)
        session, account = self._open_ctrader(account_id, owner_scope=owner_scope)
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
        account = self._account(account_id, owner_scope)
        if account["broker"] == "mt5":
            client = self._gateway()
            listing = client.sessions()
            return {
                "account_id": account_id,
                "environment": account["environment"],
                "discovered": [
                    {
                        "account_id": row.get("account_id"),
                        "environment": row.get("environment"),
                        "state": row.get("state"),
                    }
                    for row in listing.get("accounts") or []
                ],
                "matches_registered": any(
                    row.get("account_id") == account_id
                    for row in listing.get("accounts") or []
                ),
                "note": (
                    "MT5 discovery lists the sessions this gateway is running; an "
                    "account is added by storing its credentials and verifying it."
                ),
            }
        session, account = self._open_ctrader(account_id, owner_scope=owner_scope)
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

    def reconciliation(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict:
        """Compare this account's broker positions with locally tracked ones.

        Rows written before accounts existed carry no account id.  They are
        included, and the answer says so, because silently comparing against an
        empty set would look clean when it is merely uninformed.
        """

        account = self._account(account_id, owner_scope)
        broker = account["broker"]
        db = self._db()
        try:
            rows = db.execute(
                select(TrackedPosition).where(
                    TrackedPosition.broker == broker,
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

        if broker == "mt5":
            client, _account, _creds = self._open_mt5(account_id, owner_scope=owner_scope)
            positions = self._mt5_position_dicts(client, account_id)
            report = self._compare(positions, tracked_ids, account_id=account_id)
            report["ledger_scope"] = scope
            report["tracked_count"] = len(tracked_ids)
            return report

        session, _account = self._open_ctrader(account_id, owner_scope=owner_scope)
        try:
            report = session.reconciliation(tracked_ids)
        finally:
            session.close()
        report["ledger_scope"] = scope
        report["tracked_count"] = len(tracked_ids)
        report["account_id"] = account_id
        return report

    # --- MT5 helpers ---------------------------------------------------
    @staticmethod
    def _mt5_position_dicts(
        client: MT5GatewayClient, account_id: str
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for row in client.positions(account_id) or []:
            ticket = row.get("ticket")
            if ticket is None:
                continue
            rows.append(
                {
                    "position_id": str(ticket),
                    "symbol": str(row.get("symbol") or ""),
                    "side": "buy" if int(row.get("type") or 0) == 0 else "sell",
                    "volume": float(row.get("volume") or 0.0),
                    "entry_price": float(row.get("price_open") or 0.0),
                    "stop_price": row.get("sl") or None,
                    "target_price": row.get("tp") or None,
                    "unrealised_pnl": float(row.get("profit") or 0.0),
                    "commission": row.get("commission"),
                    "swap": row.get("swap"),
                    "protection": bool(row.get("sl")),
                    "client_order_id": str(row.get("comment") or ""),
                }
            )
        return rows

    @staticmethod
    def _mt5_order_dicts(
        client: MT5GatewayClient, account_id: str
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for row in client.orders(account_id) or []:
            ticket = row.get("ticket")
            if ticket is None:
                continue
            rows.append(
                {
                    "order_id": str(ticket),
                    "symbol": str(row.get("symbol") or ""),
                    "side": str(row.get("side") or "").lower(),
                    "order_type": str(row.get("type") or "").lower(),
                    "volume": float(row.get("volume") or 0.0),
                    "price": float(row.get("price") or 0.0),
                    "stop_price": row.get("sl") or None,
                    "target_price": row.get("tp") or None,
                }
            )
        return rows

    def _mt5_snapshot(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict[str, Any]:
        client, account, credentials = self._open_mt5(
            account_id, owner_scope=owner_scope
        )
        raw = client.account(account_id)
        positions = self._mt5_position_dicts(client, account_id)
        orders = self._mt5_order_dicts(client, account_id)
        try:
            symbol_rows = client.symbols(account_id)
        except Exception:  # noqa: BLE001 - the snapshot stands without it
            symbol_rows = []
        login = str(raw.get("login") or credentials.get("login") or "")
        balance = None if raw.get("balance") is None else float(raw["balance"])
        equity = None if raw.get("equity") is None else float(raw["equity"])
        return {
            "account_id": account_id,
            "name": account["name"],
            "account": _mask(login),
            "broker": "mt5",
            "environment": "demo",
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
            "positions": positions,
            "pending_orders": orders,
            "positions_count": len(positions),
            "pending_orders_count": len(orders),
            "symbols_count": len(symbol_rows or []),
            "captured_at": _now_iso(),
            "warnings": [],
        }

    def _mt5_symbols(
        self, account_id: str, wanted: list[str], *, owner_scope: str | None = None
    ) -> dict[str, Any]:
        client, _account, _creds = self._open_mt5(account_id, owner_scope=owner_scope)
        rows = client.symbols(account_id) or []
        suffix = (self.config.mt5_symbol_suffix or "").upper()
        by_app: dict[str, dict[str, Any]] = {}
        for row in rows:
            # Keep the terminal's own spelling; only compare in upper case.
            broker_symbol = str(row.get("name") or "").strip()
            broker_key = broker_symbol.upper()
            app_symbol = broker_key
            if suffix and broker_key.endswith(suffix):
                app_symbol = broker_key[: -len(suffix)]
            by_app[app_symbol] = {
                "symbol": app_symbol,
                "symbol_id": None,
                "broker_symbol": broker_symbol,
                "digits": row.get("digits"),
                "pip_position": None,
                "lot_size_cents": None,
                "min_volume": row.get("volume_min"),
                "max_volume": row.get("volume_max"),
                "step_volume": row.get("volume_step"),
                "stops_level_points": row.get("trade_stops_level"),
                "trade_allowed": row.get("trade_allowed"),
                "listed": True,
            }
        result = [
            by_app.get(symbol.upper())
            or {
                "symbol": symbol.upper(),
                "symbol_id": None,
                "listed": False,
                "detail": "the terminal does not offer this symbol",
            }
            for symbol in wanted
        ]
        return {
            "account_id": account_id,
            "requested": wanted,
            "symbols": result,
            "listed": sum(1 for row in result if row.get("listed")),
            "note": (
                "MT5 reports volumes in lots, not protocol cents; the terminal's "
                "own minimum and step are shown unchanged."
            ),
        }

    def _mt5_candles(
        self,
        account_id: str,
        symbol: str,
        timeframe: str,
        count: int,
        *,
        owner_scope: str | None = None,
    ) -> dict[str, Any]:
        client, _account, _creds = self._open_mt5(account_id, owner_scope=owner_scope)
        rows = client.candles(account_id, symbol, timeframe, count) or []
        return {
            "account_id": account_id,
            "symbol": symbol.upper(),
            "timeframe": timeframe.upper(),
            "count": len(rows),
            "source": "mt5",
            "is_synthetic": False,
            "candles": rows,
        }

    def _mt5_positions(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict[str, Any]:
        client, _account, _creds = self._open_mt5(account_id, owner_scope=owner_scope)
        positions = self._mt5_position_dicts(client, account_id)
        orders = self._mt5_order_dicts(client, account_id)
        return {
            "account_id": account_id,
            "positions": positions,
            "pending_orders": orders,
            "count": len(positions),
            "pending_count": len(orders),
        }

    def _mt5_deals(
        self, account_id: str, days: int, *, owner_scope: str | None = None
    ) -> dict[str, Any]:
        client, _account, _creds = self._open_mt5(account_id, owner_scope=owner_scope)
        rows = client.history(account_id, days) or []
        return {
            "account_id": account_id,
            "days": days,
            "deals": [
                {
                    "deal_id": row.get("ticket"),
                    "position_id": str(row.get("position_id") or ""),
                    "symbol": row.get("symbol"),
                    "type": row.get("type"),
                    "entry": row.get("entry"),
                    "volume": row.get("volume"),
                    "price": row.get("price"),
                    "profit": row.get("profit"),
                    "commission": row.get("commission"),
                    "swap": row.get("swap"),
                    "fee": row.get("fee"),
                    "closed": int(row.get("entry") or 0) == 1,
                    "time": row.get("time"),
                    "comment": row.get("comment"),
                }
                for row in rows
            ],
        }

    def _mt5_health(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict[str, Any]:
        client, account, _creds = self._open_mt5(account_id, owner_scope=owner_scope)
        try:
            status = client.status(account_id)
        except Exception as exc:  # noqa: BLE001 - report, never raise for a probe
            return {
                "account_id": account_id,
                "name": account["name"],
                "broker": "mt5",
                "environment": "demo",
                "state": "gateway_error",
                "connected": False,
                "order_capable": False,
                "detail": str(exc),
                "code": getattr(exc, "code", type(exc).__name__),
            }
        state = str(status.get("state") or "unknown")
        return {
            "account_id": account_id,
            "name": account["name"],
            "broker": "mt5",
            "environment": "demo",
            "host": client.base_url,
            "state": state,
            "terminal_available": bool(status.get("terminal_available")),
            "authenticated": bool(status.get("authenticated")),
            "connected": state == "connected",
            "is_demo": status.get("is_demo"),
            "trade_allowed": bool(status.get("trade_allowed")),
            "order_capable": False,
            "login": status.get("login_masked"),
        }

    @staticmethod
    def _compare(
        positions: list[dict[str, Any]],
        tracked_ids: set[str],
        *,
        account_id: str,
    ) -> dict[str, Any]:
        broker_ids = {str(position["position_id"]) for position in positions}
        matched = sorted(broker_ids & tracked_ids)
        broker_only = sorted(broker_ids - tracked_ids)
        local_only = sorted(tracked_ids - broker_ids)
        unprotected = sorted(
            position["position_id"]
            for position in positions
            if not position.get("protection")
        )
        return {
            "broker": "mt5",
            "account_id": account_id,
            "environment": "demo",
            "clean": not (broker_only or local_only),
            "matched": matched,
            "broker_only": broker_only,
            "local_only": local_only,
            "unprotected": unprotected,
            "positions": positions,
            "checked_at": _now_iso(),
        }
