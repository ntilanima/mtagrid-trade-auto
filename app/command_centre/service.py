"""The command centre's single snapshot.

One request answers "what is happening right now?" for the whole deployment, and
it answers it from **durable data only**:

* engine records (state, owner, heartbeat, ticks, counters) plus the live process
  view (thread alive, staleness) from the supervisor;
* the order ledger and the append-only event stream;
* each account's trading day and halt scope;
* realised performance from settled orders;
* notification configuration and delivery counts.

It deliberately performs **no broker I/O**. A dashboard that polls every five
seconds and opens a broker session per account would be a load test on the broker's
API; broker truth is one deliberate request away on the account's own endpoints,
and this snapshot says where it lives instead of pretending to have it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.accounts import AccountService
from app.analytics.ledger import performance
from app.config import settings
from app.execution.control import DatabaseExecutionControl, GLOBAL_SCOPE
from app.execution.history import order_counts_today, orders_for_account, recent_events
from app.execution.state import OPEN_STATUSES
from app.observability.notifications import get_notifier
from app.risk.account_state import AccountDailyStateService

__all__ = ["snapshot"]

#: How many settled days the command centre charts by default.
SERIES_DAYS = 30

NO_BROKER_IO = (
    "This snapshot is assembled from the platform's own records. Broker positions "
    "and balances are read on demand from /api/accounts/{id}/snapshot|positions, "
    "never by the dashboard poll."
)


def _scope_halted(control: DatabaseExecutionControl, scope: str) -> dict[str, Any]:
    try:
        record = control.load(scope)
    except Exception:  # noqa: BLE001 - an unreadable switch is reported as halted
        return {"halted": True, "reason": "CONTROL_STATE_UNAVAILABLE", "at": None}
    return {
        "halted": bool(record.halted),
        "reason": record.halt_reason or "",
        "at": None if record.halted_at is None else record.halted_at.isoformat(),
    }


def _count_by(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key) or "unknown")
        counts[value] = counts.get(value, 0) + 1
    return counts



def snapshot(
    *, activity_limit: int = 25, engine_view: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Assemble the deployment-wide view.  Never raises for a missing account."""

    accounts = AccountService().list_accounts()
    state_service = AccountDailyStateService()
    control = DatabaseExecutionControl()

    if engine_view is None:
        from app.engines.supervisor import supervisor

        engine_view = supervisor.status()

    engines = engine_view.get("engines") or []
    engines_by_account = {engine["account_id"]: engine for engine in engines}

    account_rows: list[dict[str, Any]] = []
    risk_rows: list[dict[str, Any]] = []
    open_orders: list[dict[str, Any]] = []
    blocked = 0
    for account in accounts:
        engine = engines_by_account.get(account["id"])
        scope = _scope_halted(control, f"account:{account['id']}")
        day = state_service.read(account["id"])
        policies = {} if day is None else dict(day.get("policy_state") or {})
        if scope["halted"] or policies:
            blocked += 1
        account_rows.append(
            {
                "id": account["id"],
                "name": account["name"],
                "broker": account["broker"],
                "environment": account["environment"],
                "execution_mode": account["execution_mode"],
                "currency": account["currency"],
                "is_enabled": account["is_enabled"],
                "credentials": bool((account.get("credentials") or {}).get("present")),
                "engine": None
                if engine is None
                else {
                    "engine_id": engine["engine_id"],
                    "state": engine["state"],
                    "desired_state": engine["desired_state"],
                    "thread_alive": engine.get("thread_alive"),
                    "stale": engine.get("stale"),
                    "heartbeat_at": engine.get("heartbeat_at"),
                    "ticks": engine.get("ticks", 0),
                    "orders_submitted": engine.get("orders_submitted", 0),
                    "orders_rejected": engine.get("orders_rejected", 0),
                    "pause_reason": engine.get("pause_reason", ""),
                    "last_error": engine.get("last_error", ""),
                },
                "halted": scope,
                "policies": policies,
            }
        )
        risk_rows.append(
            {
                "account_id": account["id"],
                "name": account["name"],
                "currency": account["currency"],
                "trading_day": None if day is None else day["trading_day"],
                "opening_balance": None if day is None else day["opening_balance"],
                "high_water_equity": None if day is None else day["high_water_equity"],
                "realised_pnl": None if day is None else day["realised_pnl"],
                "consecutive_losses": None if day is None else day["consecutive_losses"],
                "policies": policies,
                "halted": scope["halted"],
            }
        )
        for order in orders_for_account(account["id"], limit=20):
            if order["status"] in OPEN_STATUSES:
                open_orders.append({**order, "account_name": account["name"]})

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": {
            "kind": "durable",
            "broker_io": False,
            "note": NO_BROKER_IO,
            "broker_reads": [
                "/api/accounts/{id}/snapshot",
                "/api/accounts/{id}/positions",
                "/api/accounts/{id}/exposure",
            ],
        },
        "deployment": {
            "app": settings.app_name,
            "version": settings.app_version,
            "environment": settings.app_env,
            "trading_mode": settings.trading_mode,
            "live_trading_enabled": bool(settings.live_trading_enabled),
            "live_trading_permitted": bool(settings.live_trading_permitted),
            "api_auth_enabled": settings.api_auth_enabled,
            "global_halt": _scope_halted(control, GLOBAL_SCOPE),
        },
        "engines": {
            "running": engine_view.get("running", 0),
            "errors": engine_view.get("errors", 0),
            "stale": engine_view.get("stale", 0),
            "registered": len(engines),
            "runner": engine_view.get("runner", ""),
            "items": engines,
        },
        "accounts": {
            "total": len(account_rows),
            "blocked": blocked,
            "by_broker": _count_by(account_rows, "broker"),
            "by_environment": _count_by(account_rows, "environment"),
            "items": account_rows,
        },
        "orders": {"today": order_counts_today(), "open": open_orders},
        "risk": {"accounts": risk_rows},
        "performance": performance(days=SERIES_DAYS),
        "activity": recent_events(limit=max(1, activity_limit)),
        "notifications": get_notifier().status(),
    }
