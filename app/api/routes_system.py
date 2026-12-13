"""Operational endpoints: readiness, metrics and a consolidated status view.

Everything here is read-only and inexpensive: no broker connection is opened,
no market data is fetched, and no secret is returned.  ``/health`` (in
``app.main``) answers "is the process up?"; ``/ready`` answers "can it safely do
useful work?"; ``/api/status`` is the one call an operator or the dashboard can
use to see the safety posture at a glance.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.db.database import SessionLocal, engine, get_db
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.control import DatabaseExecutionControl
from app.execution.readiness import automation_readiness
from app.market_data.service import MarketDataService
from app.observability import metrics
from app.observability.notifications import get_notifier
from app.paper.service import PaperTradingService
from app.safety import safety_status

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])


def _database_ok() -> tuple[bool, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True, "ok"
    except Exception as exc:  # pragma: no cover - infrastructure failure
        return False, type(exc).__name__


def _execution_authorisation() -> dict:
    authorisation = ExecutionAuthorisation.from_settings(settings)
    return {
        "mode": "live" if authorisation.live_allowed else "demo",
        "real_money_authorised": authorisation.live_allowed,
        "simulated_only": not authorisation.broker_order_capable,
        "all_adapters_simulated": authorisation.simulated_only,
        **authorisation.describe(),
    }


_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def restrictions_view() -> dict:
    """The runtime restriction that can stop an order, which no page used to report.

    ``restrictions.paused`` is checked in ``ExecutionEngine.submit`` and refuses with
    ``EXECUTION_PAUSED``. It was set to true in this deployment and the only trace anywhere in
    the console was a line in the settings audit — so an operator could see READY and be
    refused. This surfaces it where the shell and the controls can read it.
    """

    from app.runtime_config.service import runtime

    try:
        paused = bool(runtime.execution_paused())
    except Exception as exc:  # pragma: no cover - a settings outage must not break status
        return {
            "paused": True,
            "available": False,
            "detail": type(exc).__name__,
            "note": "the restriction state is unreadable, so it is reported as paused",
        }
    return {
        "paused": paused,
        "available": True,
        "note": (
            "Order submission is paused by the runtime settings: the engine refuses with "
            "EXECUTION_PAUSED. Paper entries are unaffected."
            if paused
            else "No runtime restriction is blocking order submission."
        ),
    }


def session_view(now: datetime | None = None) -> dict:
    """Whether the session filter would accept an entry now, and when it would next.

    Computed from the same policy function the risk gate calls (``session_allows``), so the
    console cannot disagree with the engine. The Economic Calendar page reports this instead
    of a table of invented events, and until now nothing surfaced it at all: the filter ships
    *disabled*, which means the weekend block is configured but not in force — a fact an
    operator needs and no page stated.
    """

    from app.runtime_config.service import SESSION_WINDOWS, runtime, session_allows

    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    policy = runtime.sessions()
    allowed, reason = session_allows(policy, moment)

    sessions = []
    for name, (start_hour, end_hour) in SESSION_WINDOWS.items():
        inside = (
            start_hour <= moment.hour < end_hour
            if start_hour < end_hour
            else moment.hour >= start_hour or moment.hour < end_hour
        )
        sessions.append(
            {
                "name": name,
                "start_hour": start_hour,
                "end_hour": end_hour,
                "window": f"{start_hour:02d}:00–{end_hour:02d}:00 UTC",
                "enabled": name in policy.sessions,
                "open_now": inside,
            }
        )

    #: The next moment the same policy would allow, found by asking it rather than by
    #: re-deriving the rules here. 15-minute steps for a week is cheap and precise enough
    #: to say "opens in about an hour".
    next_open = None
    if policy.enforce and not allowed:
        probe = moment.replace(second=0, microsecond=0)
        for _ in range(7 * 24 * 4):
            probe += timedelta(minutes=15)
            if session_allows(policy, probe)[0]:
                next_open = probe.isoformat()
                break

    return {
        "now": moment.isoformat(),
        "enforced": bool(policy.enforce),
        "allowed": bool(allowed),
        "reason": reason,
        "weekday": moment.weekday(),
        "weekday_name": _WEEKDAYS[moment.weekday()],
        "weekend_now": moment.weekday() >= 5,
        "block_weekend": bool(policy.block_weekend),
        "trading_days": list(policy.trading_days),
        "window": {"start": policy.window_start_utc, "end": policy.window_end_utc},
        "sessions": sessions,
        "next_open": next_open,
        "note": (
            "The session filter is disabled: entries are accepted at any hour, and the "
            "weekend block below is not in force."
            if not policy.enforce
            else "The session filter is enforced by the risk gate."
        ),
    }


def _kill_switch_state() -> dict:
    try:
        record = DatabaseExecutionControl().load()
    except Exception as exc:  # fail closed in the report too
        return {
            "available": False,
            "halted": True,
            "reason": "CONTROL_STATE_UNAVAILABLE",
            "detail": type(exc).__name__,
        }
    return {
        "available": True,
        "halted": record.halted,
        "reason": record.halt_reason,
        "halted_at": None if record.halted_at is None else record.halted_at.isoformat(),
        "trades_today": record.trades_today,
        "day": None if record.day is None else record.day.isoformat(),
    }


def _market_data_state(db: Session) -> dict:
    service = MarketDataService(db, settings)
    provider = service.health()
    symbol = settings.default_symbol
    timeframe = settings.default_timeframe
    latest = service.latest_timestamp(symbol, timeframe)
    age_minutes: float | None = None
    source_age_minutes: float | None = None
    bar_close: datetime | None = None
    if latest is not None:
        current = datetime.now(timezone.utc)
        if latest.tzinfo is None:  # pragma: no cover - defensive
            latest = latest.replace(tzinfo=timezone.utc)
        from app.market_data.instruments import timeframe_minutes

        minutes = float(timeframe_minutes(timeframe))
        bar_close = latest + timedelta(minutes=minutes)
        age_minutes = round((current - bar_close).total_seconds() / 60.0, 1)
        source_age_minutes = round((current - latest).total_seconds() / 60.0, 1)
    else:
        from app.market_data.instruments import timeframe_minutes

        minutes = float(timeframe_minutes(timeframe))
    #: A closed bar is what a strategy can act on. Allow one interval for the
    #: next close, and report the source (open) age separately so the console
    #: does not call a 115-minute-old bar open timestamp "115 minutes stale"
    #: when the bar closed 55 minutes ago.
    limit = minutes
    return {
        "provider": provider,
        "symbol": symbol,
        "timeframe": timeframe,
        "latest_bar": None if latest is None else latest.isoformat(),
        "latest_bar_close": None if bar_close is None else bar_close.isoformat(),
        "age_minutes": age_minutes,
        "source_age_minutes": source_age_minutes,
        "max_age_minutes": limit,
        "bar_age_basis": "bar_close",
        "fresh": age_minutes is not None and age_minutes <= limit,
        "synthetic": bool(provider.get("simulated")),
    }


@router.get("/ready", tags=["system"])
def ready(response: Response) -> dict:
    """Readiness probe: can this process serve safe, correct work?"""

    database_ok, database_detail = _database_ok()
    checks: dict[str, dict] = {
        "database": {"ok": database_ok, "detail": database_detail},
    }
    db = SessionLocal()
    try:
        try:
            market = _market_data_state(db)
            checks["market_data"] = {
                "ok": market["fresh"] or market["synthetic"],
                "detail": (
                    "synthetic feed (explicitly simulated)"
                    if market["synthetic"]
                    else f"newest {market['timeframe']} bar is {market['age_minutes']}m old"
                ),
            }
        except Exception as exc:  # pragma: no cover - provider failure
            market = None
            checks["market_data"] = {"ok": False, "detail": type(exc).__name__}
    finally:
        db.close()

    control = _kill_switch_state()
    #: A halted switch is a *failed* readiness check, not a healthy one: the
    #: process can answer requests but it cannot trade, and an operator reading
    #: only the probe used to see green while every order was being refused.
    checks["kill_switch"] = {
        "ok": control["available"] and not control["halted"],
        "detail": f"halted: {control['reason']}" if control["halted"] else "released",
    }
    #: The loop's own gate (session, opt-in, routed account). It is reported even
    #: when automation is off; it only affects the HTTP status when the operator
    #: has asked the scheduler to run, because otherwise "idle" is expected.
    from app.execution.scheduler import current_readiness

    automation = current_readiness(settings)
    checks["automation"] = {
        "ok": automation["state"] == "ready",
        "detail": automation["detail"],
    }
    authorisation = _execution_authorisation()
    checks["execution_authorisation"] = {
        "ok": True,
        "detail": (
            "LIVE TRADING AUTHORISED"
            if authorisation["real_money_authorised"]
            else "live trading locked; demo/paper only"
        ),
    }

    automation_required = bool(settings.autotrade_scheduler_enabled)
    is_ready = (
        database_ok
        and checks["kill_switch"]["ok"]
        and (checks["automation"]["ok"] or not automation_required)
    )
    if not is_ready:
        response.status_code = 503
    metrics.gauge("ready", 1 if is_ready else 0)
    if not is_ready:
        logger.error("Readiness check failed", extra={"event": "readiness_failed"})
    return {
        "ready": is_ready,
        "status": "ready" if is_ready else "degraded",
        "environment": settings.app_env,
        "mode": settings.trading_mode,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
        "authorisation": authorisation,
        "kill_switch": control,
        "automation": automation,
        "market_data": market,
    }


@router.get("/metrics", tags=["system"])
def metrics_endpoint() -> dict:
    """Process counters and gauges (no identifiers, no balances)."""

    snapshot = metrics.snapshot()
    control = _kill_switch_state()
    snapshot["gauges"]["kill_switch_halted"] = 1 if control["halted"] else 0
    snapshot["gauges"]["kill_switch_available"] = 1 if control["available"] else 0
    snapshot["gauges"]["live_trading_authorised"] = (
        1 if _execution_authorisation()["real_money_authorised"] else 0
    )
    return snapshot


@router.get("/api/status", tags=["system"])
def status_summary(db: Session = Depends(get_db)) -> dict:
    """One read-only view of the safety posture, for the dashboard and ops."""

    database_ok, database_detail = _database_ok()
    market = _market_data_state(db)
    control = _kill_switch_state()
    authorisation = _execution_authorisation()

    paper_summary: dict
    try:
        paper = PaperTradingService(db, settings)
        account = paper.account_summary()
        week_pnl, month_pnl, peak_equity, streak = paper._risk_history(paper.get_account())
        paper_summary = {
            "available": True,
            "account": account,
            "week_realised_pnl": week_pnl,
            "month_realised_pnl": month_pnl,
            "peak_equity": peak_equity,
            "consecutive_losses": streak,
        }
    except Exception as exc:  # pragma: no cover - schema not ready
        paper_summary = {"available": False, "detail": type(exc).__name__}

    # Imported lazily: the autotrader router owns the process-local engine and
    # imports this module's peers, so a module-level import would be circular.
    from app.api.routes_autotrader import engine_state

    session = engine_state()
    #: ``authorisation`` above is the *payload* (a dict); readiness needs the
    #: policy object, which answers permits_broker/routes_broker per scope.
    policy = ExecutionAuthorisation.from_settings(settings)
    automation = automation_readiness(
        authorisation=policy,
        halted=bool(control.get("halted")),
        engine_connected=bool(session.get("connected")),
        cycle_enabled=bool(settings.ctrader_demo_autotrade_enabled),
        session_environments=session.get("environments") or {},
    )

    # The loop that actually runs cycles, and the cached money per account, so
    # the header can speak for every account instead of the paper ledger alone.
    from app.execution.scheduler import scheduler as autotrade_scheduler

    automation["scheduler"] = autotrade_scheduler.status()
    automation["accounts"]["money"] = {
        f"{broker}_{environment}": snapshot
        for broker, environment in (session.get("environments") or {}).items()
        if (snapshot := (session.get("accounts") or {}).get(broker))
    }

    return {
        "app": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
        "trading_mode": settings.trading_mode,
        "safety": safety_status(settings),
        "live_trading": {
            "authorised": authorisation["real_money_authorised"],
            "permitted": authorisation["live_permitted"],
            "acknowledgement_ok": authorisation["acknowledgement_ok"],
            "environment": authorisation["environment"],
            "blocking_reasons": settings.live_blocking_reasons,
            "notice": (
                "LIVE TRADING IS AUTHORISED by operator configuration. Each "
                "account still needs its own recorded authorisation and a "
                "released kill switch."
                if authorisation["real_money_authorised"]
                else "Live trading is locked by this deployment: it is not "
                "permitted. See blocking_reasons for the condition that is "
                "missing."
            ),
        },
        "execution": authorisation,
        "automation": automation,
        "kill_switch": control,
        "market_data": market,
        "risk_policy": settings.risk_policy,
        "session": session_view(),
        "restrictions": restrictions_view(),
        "paper": paper_summary,
        "database": {"ok": database_ok, "detail": database_detail},
        "notifications": get_notifier().status(),
        "security": {
            "api_auth_enabled": settings.api_auth_enabled,
            "rate_limit_enabled": settings.rate_limit_enabled,
            "security_headers_enabled": settings.security_headers_enabled,
            "docs_available": settings.docs_available,
            #: A user login exists only when users are switched on *and* a signing
            #: secret is present. The console draws a sign-in form from this fact
            #: rather than from a failed request.
            "users_enabled": bool(settings.auth_users_enabled),
            "user_login_available": bool(settings.user_login_available),
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
