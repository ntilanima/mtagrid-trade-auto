"""Read models for Intelligence Desk, Trading Pipeline, System Health and Failure & Recovery.

Everything here is assembled from data the platform already holds:

* agent runs — durable ``agent_runs`` history plus this process's live memory store;
* orders and events — ``execution_records`` / ``execution_events``;
* signals — ``signals``;
* incidents and acknowledgements — the append-only ``notification_events`` log;
* health — the same checks ``/ready`` and ``/api/status`` already use.

There is no fabricated status. Where a fact is not recorded (a SKEPTIC verdict for an
order that never reached that stage, CPU utilisation without a metrics exporter), the
row says ``not_recorded`` or ``unavailable`` and names why.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.db.database import SessionLocal
from app.db.models import (
    ExecutionEvent,
    ExecutionRecord,
    IncidentRecord,
    NotificationEvent,
    RecoveryActionRecord,
    SignalRecord,
)

__all__ = [
    "acknowledge_incident",
    "health_snapshot",
    "incident_detail",
    "incidents_snapshot",
    "intelligence_snapshot",
    "pipeline_snapshot",
    "record_recovery_request",
]

#: The nine components the operator must be able to account for.
AGENT_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "SCOUT",
        "responsibility": "Discovers market conditions and opportunities.",
        "permissions": {"discover": True, "analyse": False, "veto": False, "approve": False, "execute": False},
    },
    {
        "name": "ANALYST",
        "responsibility": "Evaluates the strategy's plan and emits a proposal.",
        "permissions": {"discover": False, "analyse": True, "veto": False, "approve": False, "execute": False},
    },
    {
        "name": "SKEPTIC",
        "responsibility": "Challenges proposals; a veto blocks the cycle.",
        "permissions": {"discover": False, "analyse": True, "veto": True, "approve": False, "execute": False},
    },
    {
        "name": "RISK",
        "responsibility": "Deterministic account-level risk approval within configured limits.",
        "permissions": {"discover": False, "analyse": False, "veto": True, "approve": True, "execute": False},
    },
    {
        "name": "PORTFOLIO GUARD",
        "responsibility": "Aggregate exposure checks; may reduce or reject, never increase.",
        "permissions": {"discover": False, "analyse": False, "veto": True, "approve": True, "execute": False},
    },
    {
        "name": "SUPERVISOR",
        "responsibility": "Sequences the cycle and is the sole issuer of execution authorisation.",
        "permissions": {"discover": False, "analyse": False, "veto": False, "approve": False, "execute": False},
    },
    {
        "name": "DATA GUARD",
        "responsibility": "Validates market data before any decision is considered.",
        "permissions": {"discover": False, "analyse": False, "veto": True, "approve": False, "execute": False},
    },
    {
        "name": "EXECUTOR",
        "responsibility": "Submits only a verified, signed authorisation to the broker.",
        "permissions": {"discover": False, "analyse": False, "veto": False, "approve": False, "execute": True},
    },
    {
        "name": "LOGGER",
        "responsibility": "Records and verifies the audit trail; failure blocks new entries.",
        "permissions": {"discover": False, "analyse": False, "veto": False, "approve": False, "execute": False},
    },
)

PIPELINE_STAGES: tuple[str, ...] = (
    "SCOUT",
    "DATA GUARD",
    "ANALYST",
    "SKEPTIC",
    "RISK",
    "PORTFOLIO GUARD",
    "SUPERVISOR",
    "EXECUTOR",
    "LOGGER",
)

#: Existing lifecycle events mapped onto the pipeline stages. A stage with no mapping
#: is reported as ``not_recorded``, which is the honest answer for a veto that stopped
#: the cycle before the execution ledger was touched.
_EVENT_STAGE = {
    "data": "DATA GUARD",
    "signal": "ANALYST",
    "risk": "RISK",
    "portfolio": "PORTFOLIO GUARD",
    "authorisation": "SUPERVISOR",
    "submission": "EXECUTOR",
    "acknowledgement": "EXECUTOR",
    "position": "EXECUTOR",
    "modification": "EXECUTOR",
    "closure": "EXECUTOR",
    "reconciliation": "LOGGER",
}

#: Deterministic components prove their work through lifecycle events, not agent runs.
_COMPONENT_EVENT_STAGES = {
    "RISK": ("risk",),
    "PORTFOLIO GUARD": ("portfolio",),
    "SUPERVISOR": ("authorisation",),
    "DATA GUARD": ("data",),
    "EXECUTOR": (
        "submission",
        "acknowledgement",
        "position",
        "modification",
        "closure",
    ),
    "LOGGER": ("reconciliation",),
}

_EVENT_STATUS = {
    "ok": "COMPLETED",
    "info": "COMPLETED",
    "pending": "RUNNING",
    "rejected": "BLOCKED",
    "uncertain": "DEGRADED",
}

_INCIDENT_CATEGORIES = (
    ("market_data", "MARKET_DATA_FAILURE"),
    ("broker", "BROKER_DISCONNECTION"),
    ("execution", "EXECUTION_FAILURE"),
    ("risk", "RISK_BREACH"),
    ("agent", "AGENT_FAILURE"),
    ("supervisor", "SUPERVISOR_FAILURE"),
    ("logger", "LOGGER_FAILURE"),
    ("database", "DATABASE_FAILURE"),
    ("api", "API_FAILURE"),
    ("websocket", "WEBSOCKET_FAILURE"),
    ("duplicate", "DUPLICATE_ORDER"),
    ("account", "ACCOUNT_SYNC_FAILURE"),
    ("strategy", "STRATEGY_DEGRADATION"),
)

_ACK_EVENT = "operations.acknowledged"
_RECOVERY_EVENT = "operations.recovery"

logger = logging.getLogger(__name__)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _now() -> datetime:
    return datetime.now(UTC)


def _rows(db: Session, model, *, order, limit: int) -> list:
    return list(db.execute(select(model).order_by(order).limit(max(1, limit))).scalars().all())


def _as_number(value: Any) -> Any:
    try:
        return round(float(value), 6)
    except (TypeError, ValueError):
        return value


# ---------------------------------------------------------------------------
# Intelligence Desk
# ---------------------------------------------------------------------------


def _agent_state(runs: list[dict[str, Any]], name: str) -> dict[str, Any]:
    rows = [run for run in runs if run.get("agent") == name]
    completed = sum(1 for run in rows if run.get("status") == "OK")
    blocked = sum(1 for run in rows if run.get("status") in ("BLOCKED", "SKIPPED"))
    failed = sum(1 for run in rows if run.get("status") in ("ERROR", "TIMEOUT"))
    latest = rows[0] if rows else None

    if latest is None:
        status = "UNAVAILABLE"
        task = "no run recorded"
        last_activity = None
        duration = None
    else:
        mapping = {
            "OK": "COMPLETED",
            "BLOCKED": "BLOCKED",
            "SKIPPED": "IDLE",
            "ERROR": "FAILED",
            "TIMEOUT": "FAILED",
        }
        status = mapping.get(str(latest.get("status")), "UNKNOWN")
        task = latest.get("message") or latest.get("code") or latest.get("status") or ""
        last_activity = latest.get("ended_at")
        duration = latest.get("duration_ms")

    return {
        "status": status,
        "current_task": task,
        "last_activity": last_activity,
        "duration_ms": duration,
        "completed": completed,
        "failed": failed,
        "blocked": blocked,
        "runs": len(rows),
        "latest": latest,
    }


def _recent_execution_events(
    db: Session | None, limit: int = 200
) -> tuple[list[ExecutionEvent], bool]:
    """Read the lifecycle ledger used as evidence for the deterministic components."""

    owns_session = db is None
    session = db or SessionLocal()
    try:
        rows = (
            session.execute(
                select(ExecutionEvent).order_by(ExecutionEvent.id.desc()).limit(max(1, limit))
            )
            .scalars()
            .all()
        )
        return list(rows), True
    except SQLAlchemyError:
        #: A read model must not take the whole console down when the ledger table
        #: is absent (for example while a migration is pending). The cards say the
        #: evidence is unavailable; they do not invent activity.
        logger.exception("execution events are unavailable for the intelligence snapshot")
        session.rollback()
        return [], False
    finally:
        if owns_session:
            session.close()


def _component_state(
    events: list[ExecutionEvent], name: str, *, available: bool
) -> dict[str, Any]:
    """State of one deterministic component, reconstructed from its ledger events."""

    if not available:
        return {
            "status": "UNAVAILABLE",
            "current_task": "execution event history is unavailable",
            "last_activity": None,
            "duration_ms": None,
            "completed": 0,
            "failed": 0,
            "blocked": 0,
            "runs": 0,
            "latest": None,
        }

    stages = _COMPONENT_EVENT_STAGES[name]
    rows = [event for event in events if event.stage in stages]
    if not rows:
        return {
            "status": "IDLE",
            "current_task": "no execution event records this component",
            "last_activity": None,
            "duration_ms": None,
            "completed": 0,
            "failed": 0,
            "blocked": 0,
            "runs": 0,
            "latest": None,
        }

    latest = rows[0]
    completed = sum(1 for event in rows if event.outcome in ("ok", "info"))
    blocked = sum(1 for event in rows if event.outcome == "rejected")
    failed = sum(1 for event in rows if event.outcome == "uncertain")
    return {
        "status": _EVENT_STATUS.get(latest.outcome, "UNKNOWN"),
        "current_task": latest.message or latest.code or latest.stage,
        "last_activity": _iso(latest.created_at),
        "duration_ms": None,
        "completed": completed,
        "failed": failed,
        "blocked": blocked,
        "runs": len(rows),
        "latest": {
            "agent": name,
            "status": latest.outcome.upper(),
            "code": latest.code or "",
            "message": latest.message or "",
            "evidence": [
                {"source": "execution_event", "ref": f"execution:{latest.id}"}
            ],
            "ended_at": _iso(latest.created_at),
            "duration_ms": None,
        },
    }


def intelligence_snapshot(
    db: Session | None = None, *, limit: int = 200
) -> dict[str, Any]:
    """Agent cards, activity stream and authority matrix from real run records."""

    from app.intelligence.review import AGENT_RUN_STORE

    if hasattr(AGENT_RUN_STORE, "latest_with_history"):
        history, durable = AGENT_RUN_STORE.latest_with_history(limit)
    else:  # pragma: no cover - a custom store is still readable
        history, durable = AGENT_RUN_STORE.latest(limit), True
    runs = [run.to_dict() for run in history]
    runs.sort(key=lambda row: row.get("ended_at") or "", reverse=True)

    events, events_available = _recent_execution_events(db, limit)

    cards: list[dict[str, Any]] = []
    for definition in AGENT_DEFINITIONS:
        name = definition["name"]
        if name in ("SCOUT", "ANALYST", "SKEPTIC"):
            state = _agent_state(runs, name)
            source = "AGENT RUN STORE"
        else:
            state = _component_state(events, name, available=events_available)
            source = "EXECUTION LEDGER"
        cards.append({**definition, **state, "source": source})

    activity = [
        {
            "timestamp": run.get("ended_at") or run.get("started_at"),
            "agent": run.get("agent"),
            "cycle_id": run.get("cycle_id"),
            "trade_id": None,
            "description": run.get("message") or run.get("code") or f"{run.get('agent')} {run.get('status')}",
            "outcome": run.get("status"),
            "evidence": run.get("evidence") or [],
            "code": run.get("code") or "",
            "source": "AGENT RUN STORE",
        }
        for run in runs
    ]

    #: The deterministic guards have no agent run of their own. Put their ledger
    #: evidence in the same stream so a completed risk/execution/reconciliation step
    #: is visible next to the agent decisions that preceded it.
    deterministic_stages = {
        stage
        for stages in _COMPONENT_EVENT_STAGES.values()
        for stage in stages
    }
    activity.extend(
        {
            "timestamp": _iso(event.created_at),
            "agent": _EVENT_STAGE.get(event.stage, event.stage.upper()),
            "cycle_id": event.client_order_id,
            "trade_id": f"{event.broker}:{event.client_order_id}",
            "description": event.message or event.code or f"{event.stage} {event.outcome}",
            "outcome": event.outcome.upper(),
            "evidence": [
                {"source": "execution_event", "ref": f"execution:{event.id}"}
            ],
            "code": event.code or "",
            "source": "EXECUTION LEDGER",
        }
        for event in events
        if event.stage in deterministic_stages
    )
    activity.sort(key=lambda row: row.get("timestamp") or "", reverse=True)
    stream = activity[:50]
    active_cycle = next((run.get("cycle_id") for run in runs if run.get("cycle_id")), None)
    failed = sum(1 for card in cards for _ in range(card["failed"]))
    blocked = sum(1 for card in cards for _ in range(card["blocked"]))
    completed = sum(1 for card in cards for _ in range(card["completed"]))
    last_update = max(
        (
            value
            for value in (
                runs[0].get("ended_at") if runs else None,
                _iso(events[0].created_at) if events else None,
            )
            if value
        ),
        default=None,
    )

    return {
        "overall": "DEGRADED" if failed else ("IDLE" if not runs and not events else "HEALTHY"),
        "source": (
            "agent_runs (durable history) + this process's live runs + "
            "execution_events (deterministic components)"
        ),
        "persisted": durable,
        "execution_events_available": events_available,
        "active_cycle_id": active_cycle,
        "active_agents": sum(1 for card in cards if card["status"] in ("RUNNING", "COMPLETED")),
        "completed_tasks": completed,
        "blocked_decisions": blocked,
        "failed_tasks": failed,
        "last_update": last_update,
        "generated_at": _now().isoformat(),
        "agents": cards,
        "activity": stream,
        "authority_matrix": [
            {"agent": card["name"], **card["permissions"]} for card in cards
        ],
    }


# ---------------------------------------------------------------------------
# Trading Pipeline
# ---------------------------------------------------------------------------


def _stage_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for stage in PIPELINE_STAGES:
        matched = [
            event
            for event in events
            if _EVENT_STAGE.get(str(event.get("stage"))) == stage
        ]
        if not matched:
            rows.append(
                {
                    "stage": stage,
                    "status": "not_recorded",
                    "code": "",
                    "message": "no execution event records this stage",
                    "at": None,
                }
            )
            continue
        last = matched[-1]
        outcome = str(last.get("outcome") or "")
        status = (
            "rejected"
            if outcome in ("rejected", "error")
            else "completed"
        )
        rows.append(
            {
                "stage": stage,
                "status": status,
                "code": last.get("code") or "",
                "message": last.get("message") or "",
                "at": last.get("created_at"),
            }
        )
    return rows


def _event(row: ExecutionEvent) -> dict[str, Any]:
    return {
        "id": f"execution:{row.id}",
        "stage": row.stage,
        "outcome": row.outcome,
        "code": row.code or "",
        "message": row.message or "",
        "detail": dict(row.detail or {}),
        "created_at": _iso(row.created_at),
    }


def pipeline_snapshot(
    db: Session,
    *,
    limit: int = 50,
    symbol: str | None = None,
    status: str | None = None,
    account_id: str | None = None,
    broker: str | None = None,
    environment: str | None = None,
    cycle: str | None = None,
) -> dict[str, Any]:
    """Reconstruct order lifecycles from the durable execution ledger."""

    query = select(ExecutionRecord).order_by(ExecutionRecord.created_at.desc()).limit(max(1, min(limit, 200)))
    if symbol:
        query = query.where(ExecutionRecord.symbol == symbol.upper())
    if status:
        query = query.where(ExecutionRecord.status == status)
    if account_id:
        query = query.where(ExecutionRecord.account_id == account_id)
    if broker:
        query = query.where(ExecutionRecord.broker == broker)
    if environment:
        query = query.where(ExecutionRecord.mode == environment)
    records = list(db.execute(query).scalars().all())

    trades: list[dict[str, Any]] = []
    for record in records:
        if cycle and cycle not in (record.client_order_id or ""):
            continue
        events = [
            _event(row)
            for row in db.execute(
                select(ExecutionEvent)
                .where(
                    ExecutionEvent.broker == record.broker,
                    ExecutionEvent.client_order_id == record.client_order_id,
                )
                .order_by(ExecutionEvent.id)
            ).scalars().all()
        ]
        request = dict(record.request or {})
        trades.append(
            {
                "trade_id": f"{record.broker}:{record.client_order_id}",
                "cycle_id": record.client_order_id,
                "instrument": record.symbol,
                "strategy": request.get("strategy") or "not_recorded",
                "timeframe": request.get("timeframe") or "not_recorded",
                "broker": record.broker,
                "account_id": record.account_id,
                "environment": record.mode,
                "direction": record.side,
                "status": record.status,
                "mode": record.mode,
                "created_at": _iso(record.created_at),
                "updated_at": _iso(record.updated_at),
                "parameters": {
                    "entry_price": request.get("entry_price"),
                    "stop_price": record.stop_price,
                    "target_price": record.target_price,
                    "volume": _as_number(record.volume),
                    "risk_pct": request.get("risk_pct"),
                    "reward_risk": request.get("reward_risk"),
                    "signal_time": request.get("bar_time"),
                },
                "execution": {
                    "broker_order_id": record.broker_order_id,
                    "acknowledged_price": record.average_price,
                    "filled_volume": _as_number(record.filled_volume),
                    "commission": record.commission,
                    "slippage": request.get("slippage"),
                    "code": record.code or "",
                    "message": record.message or "",
                },
                "stages": _stage_rows(events),
                "timeline": events,
                "evidence": {
                    "execution_record": record.id,
                    "event_ids": [event["id"] for event in events],
                },
                "source": "EXECUTION LEDGER",
            }
        )

    since = _now() - timedelta(hours=24)
    signal_rows = list(
        db.execute(
            select(SignalRecord)
            .where(SignalRecord.created_at >= since)
            .order_by(SignalRecord.created_at.desc())
            .limit(100)
        ).scalars().all()
    )

    def count(values: Iterable[str]) -> int:
        return sum(1 for value in values if value)

    statuses = [trade["status"] for trade in trades]
    executed = count(1 for value in statuses if value in ("submitted", "filled", "placed", "partial"))
    rejected = count(1 for value in statuses if value == "rejected")
    return {
        "generated_at": _now().isoformat(),
        "source": "execution_records + execution_events + signals",
        "summary": {
            "active_cycles": count(1 for value in statuses if value in ("submitted", "accepted", "partial")),
            "opportunities_discovered": len(signal_rows),
            "under_evaluation": sum(1 for row in signal_rows if row.approved and not row.execution),
            "approved": sum(1 for row in signal_rows if row.approved),
            "rejected": rejected,
            "executed": executed,
            "blocked": count(1 for value in statuses if value not in ("submitted", "filled", "placed", "partial", "rejected")),
        },
        "filters": {
            "symbol": symbol,
            "status": status,
            "account_id": account_id,
            "broker": broker,
            "environment": environment,
            "cycle": cycle,
        },
        "trades": trades,
        "stage_order": list(PIPELINE_STAGES),
        "note": (
            "SKEPTIC and PORTFOLIO GUARD stages are marked not_recorded when no execution "
            "event carries their verdict; a veto stops the cycle before the ledger row."
        ),
    }


# ---------------------------------------------------------------------------
# System Health
# ---------------------------------------------------------------------------


def _alert_calendar_unavailable(db: Session, status: dict[str, Any]) -> None:
    """Record one durable alert per window when the feed is unavailable.

    The health endpoint already prefetches the calendar, so this is the scheduled
    check in practice: the console polls health, the provider refreshes its cached
    window, and a failure becomes a ``market_data_failure`` notification (and thus a
    Failure & Recovery incident). Deduplicated in the database so a 15-second poll
    cannot flood the log.
    """

    if status.get("available"):
        return
    cutoff = _now() - timedelta(hours=6)
    recent = db.execute(
        select(NotificationEvent)
        .where(
            NotificationEvent.event == "market_data_failure",
            NotificationEvent.occurred_at >= cutoff,
        )
        .order_by(NotificationEvent.occurred_at.desc())
        .limit(50)
    ).scalars().all()
    for row in recent:
        if (row.fields or {}).get("component") == "economic_calendar":
            return
    db.add(
        NotificationEvent(
            event="market_data_failure",
            severity="warning",
            category="market_data",
            message=(
                f"Economic calendar unavailable ({status.get('provider')}): "
                f"{status.get('reason')}"
            ),
            fields={
                "component": "economic_calendar",
                "provider": status.get("provider"),
                "reason": status.get("reason"),
            },
            environment=settings.execution_environment,
            delivery_status="suppressed",
            delivery_channel="operations",
            source="health_check",
        )
    )
    db.commit()


def _service(name: str, state: str, *, detail: str = "", source: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "state": state,
        "detail": detail,
        "source": source,
        "checked_at": _now().isoformat(),
    }


def health_snapshot(db: Session) -> dict[str, Any]:
    """Aggregate the platform's existing health checks. Unknown is never healthy."""

    from app.api.routes_system import (
        _database_ok,
        _execution_authorisation,
        _kill_switch_state,
        _market_data_state,
    )
    from app.engines.supervisor import supervisor
    from app.execution.scheduler import scheduler
    from app.observability import metrics
    from app.observability.notifications import get_notifier

    services: list[dict[str, Any]] = []
    db_ok, db_detail = _database_ok()
    services.append(_service("database", "HEALTHY" if db_ok else "CRITICAL", detail=db_detail, source="DB"))

    try:
        market = _market_data_state(db)
        market_state = "HEALTHY" if (market["fresh"] or market["synthetic"]) else "DEGRADED"
        services.append(
            _service(
                "market_data",
                market_state,
                detail=f"{market['provider']} · {market['symbol']} {market['timeframe']} · age {market['age_minutes']}m",
                source="MARKET DATA",
            )
        )
    except Exception as exc:  # noqa: BLE001 - a failed health check is a state
        market = {"available": False, "detail": type(exc).__name__}
        services.append(_service("market_data", "UNKNOWN", detail=type(exc).__name__, source="MARKET DATA"))

    control = _kill_switch_state()
    services.append(
        _service(
            "kill_switch",
            "HEALTHY" if control.get("available") else "CRITICAL",
            detail=("halted: " + str(control.get("reason") or "")) if control.get("halted") else "released",
            source="CONTROL",
        )
    )

    execution = _execution_authorisation()
    services.append(
        _service(
            "execution_layer",
            "HEALTHY",
            detail="live locked; demo/paper only" if not execution["real_money_authorised"] else "LIVE AUTHORISED",
            source="POLICY",
        )
    )

    engine_view = supervisor.status()
    engines = engine_view.get("engines") or []
    if not engines:
        services.append(_service("trading_engines", "UNKNOWN", detail="no engine registered", source="ENGINE SUPERVISOR"))
    else:
        bad = [engine for engine in engines if engine.get("state") in ("ERROR",) or engine.get("stale")]
        services.append(
            _service(
                "trading_engines",
                "DEGRADED" if bad else "HEALTHY",
                detail=f"{len(engines)} registered · {len(bad)} degraded",
                source="ENGINE SUPERVISOR",
            )
        )

    sched = scheduler.status()
    services.append(
        _service(
            "scheduler",
            "HEALTHY" if not sched.get("enabled") or sched.get("running") else "DEGRADED",
            detail=f"enabled={sched.get('enabled')} running={sched.get('running')} ticks={sched.get('ticks')}",
            source="SCHEDULER",
        )
    )

    from app.api.routes_operations_ws import active_connections

    live = active_connections()
    services.append(
        _service(
            "websocket",
            "HEALTHY" if live else "IDLE",
            detail=(
                f"{live} live operations connection(s)"
                if live
                else "live channel available; no console connected"
            ),
            source="WS /ws/operations",
        )
    )
    services.append(_service("frontend", "HEALTHY", detail="bundle served by this process", source="STATIC"))
    services.append(_service("background_workers", "HEALTHY" if engine_view.get("running") else "IDLE", detail="driven by the engine supervisor", source="ENGINE SUPERVISOR"))

    #: Economic calendar — the feed SCOUT actually reads.
    from app.market_data.events import get_default_provider

    calendar_provider = get_default_provider()
    calendar_status = calendar_provider.status()
    try:
        upcoming = [
            calendar_provider.to_dict(event)
            for event in calendar_provider.high_impact_within(hours=48)
        ]
    except Exception:  # noqa: BLE001
        upcoming = []
    calendar_available = bool(calendar_status.get("available"))
    _alert_calendar_unavailable(db, calendar_status)
    services.append(
        _service(
            "economic_calendar",
            "HEALTHY" if calendar_available else "DEGRADED",
            detail=(
                f"{calendar_status.get('provider')} · {len(upcoming)} high-impact in 48h"
                if calendar_available
                else f"{calendar_status.get('provider')} unavailable: {calendar_status.get('reason')}"
            ),
            source="ECONOMIC EVENTS",
        )
    )

    notifications = get_notifier().status()
    services.append(
        _service(
            "notifications",
            "HEALTHY" if notifications.get("monitoring_only") else "DEGRADED",
            detail="monitoring only" if notifications.get("monitoring_only") else "delivery configured",
            source="NOTIFIER",
        )
    )

    #: Broker connectivity, read from the existing diagnostics endpoint. A broker with
    #: no registered account is "not_configured", which is not a failure.
    brokers: list[dict[str, Any]] = []
    try:
        from app.api.routes_autotrader import brokers_health

        payload = brokers_health()
        for name, row in (payload.get("brokers") or {}).items():
            state = str(row.get("state") or "unknown")
            brokers.append(
                {
                    "broker": name,
                    "state": state,
                    "healthy": bool(row.get("healthy")),
                    "detail": row.get("detail") or row.get("message") or state,
                }
            )
            if state in ("no_registered_account", "not_configured"):
                continue
            services.append(
                _service(
                    f"broker_{name}",
                    "HEALTHY" if row.get("healthy") else "DEGRADED",
                    detail=state,
                    source="BROKER",
                )
            )
    except Exception as exc:  # noqa: BLE001
        services.append(_service("brokers", "UNKNOWN", detail=type(exc).__name__, source="BROKER"))

    #: Agent visibility: a failed/timeout run is a degraded service, and the count
    #: includes durable history rather than only this process.
    from app.intelligence.review import AGENT_RUN_STORE

    if hasattr(AGENT_RUN_STORE, "latest_with_history"):
        runs, _durable = AGENT_RUN_STORE.latest_with_history(50)
    else:  # pragma: no cover
        runs = AGENT_RUN_STORE.latest(50)
    failed_runs = [run for run in runs if run.status in ("ERROR", "TIMEOUT")]
    services.append(
        _service(
            "intelligence_agents",
            "DEGRADED" if failed_runs else ("HEALTHY" if runs else "IDLE"),
            detail=(
                f"{len(failed_runs)} failed of {len(runs)} recorded runs"
                if runs
                else "no agent run recorded"
            ),
            source="AGENT RUNS",
        )
    )

    states = [service["state"] for service in services]
    if "CRITICAL" in states or not db_ok:
        overall = "CRITICAL"
    elif "UNKNOWN" in states and not any(state in ("HEALTHY", "DEGRADED") for state in states):
        overall = "UNKNOWN"
    elif "DEGRADED" in states or "UNKNOWN" in states:
        overall = "DEGRADED"
    else:
        overall = "HEALTHY"

    performance = metrics.snapshot()
    performance["cpu_percent"] = None
    performance["memory_percent"] = None
    performance["disk_percent"] = None
    performance["note"] = "CPU/memory/disk are unavailable: no host metrics exporter is installed."

    history = [
        {
            "id": row.id,
            "occurred_at": _iso(row.occurred_at),
            "event": row.event,
            "severity": row.severity,
            "category": row.category,
            "message": row.message,
        }
        for row in db.execute(
            select(NotificationEvent)
            .where(NotificationEvent.severity.in_(("warning", "error", "critical")))
            .order_by(NotificationEvent.occurred_at.desc())
            .limit(20)
        ).scalars().all()
    ]

    return {
        "overall": overall,
        "generated_at": _now().isoformat(),
        "environment": settings.execution_environment,
        "trading_mode": settings.trading_mode,
        "automation": {
            "scheduler": sched,
            "engines": len(engines),
            "live_authorised": execution["real_money_authorised"],
        },
        "uptime_seconds": performance.get("uptime_seconds"),
        "services": services,
        "market_data": market,
        "brokers": brokers,
        "calendar": {
            "status": calendar_status,
            "upcoming_high_impact": upcoming,
        },
        "performance": performance,
        "history": history,
        "incidents": _incident_summary(db),
    }


def _incident_summary(db: Session) -> dict[str, int]:
    rows = incidents_snapshot(db, limit=100)
    incidents = rows["incidents"]
    return {
        "active": sum(1 for row in incidents if row["status"] != "RESOLVED"),
        "critical": sum(1 for row in incidents if row["severity"] == "CRITICAL"),
        "warnings": sum(1 for row in incidents if row["severity"] in ("LOW", "MEDIUM")),
        "resolved": sum(1 for row in incidents if row["status"] == "RESOLVED"),
    }


# ---------------------------------------------------------------------------
# Failure & Recovery
# ---------------------------------------------------------------------------

_SEVERITY = {"info": "INFO", "warning": "MEDIUM", "error": "HIGH", "critical": "CRITICAL"}


def _classify(text: str) -> str:
    lowered = (text or "").lower()
    for needle, category in _INCIDENT_CATEGORIES:
        if needle in lowered:
            return category
    return "UNKNOWN_FAILURE"


def _persistence_ready(db: Session) -> bool:
    """Whether the 0022 tables exist. A read must not 500 before the migration runs."""

    cached = db.info.get("incidents_ready")
    if cached is not None:
        return bool(cached)
    try:
        db.execute(select(IncidentRecord.id).limit(1)).all()
        ready = True
    except Exception:  # noqa: BLE001 - an unmigrated database is a state, not a crash
        db.rollback()
        ready = False
    db.info["incidents_ready"] = ready
    return ready


def _acknowledgements(db: Session, limit: int = 200) -> dict[str, dict[str, Any]]:
    """Latest acknowledgement per incident, from the append-only action table."""

    if not _persistence_ready(db):
        return {}
    rows = db.execute(
        select(RecoveryActionRecord)
        .where(RecoveryActionRecord.action == "acknowledge")
        .order_by(RecoveryActionRecord.created_at.desc())
        .limit(max(1, limit))
    ).scalars().all()
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        incident_id = str(row.incident_id or "")
        if incident_id and incident_id not in result:
            result[incident_id] = {
                "acknowledged_at": _iso(row.created_at),
                "actor": row.actor or "operator",
                "result": row.result or "investigated",
                "note": row.note or "",
                "action_id": row.id,
            }
    return result


def _persisted_incident(db: Session, row: IncidentRecord, ack: dict | None) -> dict[str, Any]:
    return {
        "incident_id": row.id,
        "timestamp": _iso(row.last_occurrence),
        "severity": row.severity,
        "category": row.category,
        "component": row.component,
        "engine_id": row.engine_id,
        "account_id": row.account_id,
        "status": row.status,
        "recovery_status": row.recovery_status,
        "description": row.description,
        "detection_source": row.detection_source,
        "first_occurrence": _iso(row.first_occurrence),
        "last_occurrence": _iso(row.last_occurrence),
        "root_cause": row.root_cause,
        "suspected_cause": row.suspected_cause,
        "acknowledgement": ack,
        "related_cycles": list(row.related_cycles or []),
        "evidence_reference": row.evidence_reference,
        "persisted": True,
    }


#: Health, the incidents page and one socket per tab can derive the same incident at
#: the same moment. A process lock plus one retry keeps the insert idempotent; the
#: unique primary key is the final authority across worker processes.
_INCIDENT_WRITE_LOCK = Lock()


def _upsert_incidents(db: Session, derived: list[dict[str, Any]]) -> None:
    """Persist the derived projection without overwriting operator decisions."""

    if not _persistence_ready(db):
        return
    with _INCIDENT_WRITE_LOCK:
        for attempt in range(2):
            try:
                _write_incidents(db, derived)
                db.commit()
                return
            except IntegrityError:
                db.rollback()
                if attempt:
                    raise


def _write_incidents(db: Session, derived: list[dict[str, Any]]) -> None:
    """Stage the rows; the caller owns the transaction."""

    for row in derived:
        incident_id = str(row["incident_id"])
        existing = db.get(IncidentRecord, incident_id)
        last = row.get("last_occurrence") or row.get("timestamp")
        last_at = None
        if last:
            try:
                last_at = datetime.fromisoformat(str(last))
            except ValueError:
                last_at = None
        first = row.get("first_occurrence") or row.get("timestamp")
        first_at = None
        if first:
            try:
                first_at = datetime.fromisoformat(str(first))
            except ValueError:
                first_at = None
        if existing is None:
            db.add(
                IncidentRecord(
                    id=incident_id,
                    category=str(row["category"]),
                    severity=str(row["severity"]),
                    component=str(row["component"]),
                    engine_id=row.get("engine_id"),
                    account_id=row.get("account_id"),
                    status=str(row.get("status") or "DETECTED"),
                    recovery_status=str(row.get("recovery_status") or "PENDING"),
                    description=str(row.get("description") or ""),
                    detection_source=str(row.get("detection_source") or ""),
                    suspected_cause=str(row.get("suspected_cause") or "")[:240],
                    first_occurrence=first_at,
                    last_occurrence=last_at,
                    evidence_reference=str(row.get("evidence_reference") or ""),
                    related_cycles=list(row.get("related_cycles") or []),
                )
            )
            continue
        #: Refresh facts, preserve decisions: an acknowledgement or a resolved
        #: status is the operator's record and is never rewritten by a poll.
        existing.description = str(row.get("description") or existing.description)
        existing.severity = str(row.get("severity") or existing.severity)
        existing.category = str(row.get("category") or existing.category)
        existing.component = str(row.get("component") or existing.component)
        existing.suspected_cause = str(row.get("suspected_cause") or "")[:240]
        existing.evidence_reference = str(
            row.get("evidence_reference") or existing.evidence_reference
        )
        if last_at is not None:
            existing.last_occurrence = last_at
        if existing.first_occurrence is None and first_at is not None:
            existing.first_occurrence = first_at


def incidents_snapshot(db: Session, *, limit: int = 50) -> dict[str, Any]:
    """Derived incidents from alerts, execution errors, engine errors and the calendar."""

    acks = _acknowledgements(db)
    incidents: list[dict[str, Any]] = []

    notification_rows = db.execute(
        select(NotificationEvent)
        .where(NotificationEvent.severity.in_(("warning", "error", "critical")))
        .order_by(NotificationEvent.occurred_at.desc())
        .limit(max(1, min(limit, 200)))
    ).scalars().all()
    for row in notification_rows:
        incident_id = f"notification:{row.id}"
        ack = acks.get(incident_id)
        incidents.append(
            {
                "incident_id": incident_id,
                "timestamp": _iso(row.occurred_at),
                "severity": _SEVERITY.get(row.severity, "MEDIUM"),
                "category": _classify(f"{row.event} {row.category}"),
                "component": row.category,
                "engine_id": row.engine_id,
                "account_id": row.account_id,
                "status": "INVESTIGATING" if ack else "DETECTED",
                "recovery_status": (
                    "RESOLVED" if ack and ack["result"] == "resolved" else
                    "ACKNOWLEDGED" if ack else "PENDING"
                ),
                "description": row.message or row.event,
                "detection_source": f"notification_events:{row.id}",
                "first_occurrence": _iso(row.occurred_at),
                "last_occurrence": _iso(row.occurred_at),
                "root_cause": None,
                "suspected_cause": row.event,
                "acknowledgement": ack,
                "related_cycles": [],
                "evidence_reference": f"notification_events:{row.id}",
            }
        )

    execution_rows = db.execute(
        select(ExecutionEvent)
        .where(ExecutionEvent.outcome.in_(("error", "rejected")))
        .order_by(ExecutionEvent.created_at.desc())
        .limit(max(1, min(limit, 100)))
    ).scalars().all()
    for row in execution_rows:
        incident_id = f"execution:{row.id}"
        ack = acks.get(incident_id)
        incidents.append(
            {
                "incident_id": incident_id,
                "timestamp": _iso(row.created_at),
                "severity": "HIGH" if row.outcome == "error" else "MEDIUM",
                "category": "EXECUTION_FAILURE",
                "component": f"execution.{row.stage}",
                "engine_id": None,
                "account_id": row.account_id,
                "status": "INVESTIGATING" if ack else "DETECTED",
                "recovery_status": (
                    "RESOLVED" if ack and ack["result"] == "resolved" else
                    "ACKNOWLEDGED" if ack else "PENDING"
                ),
                "description": f"{row.symbol} {row.side} {row.code or row.outcome}: {row.message or ''}".strip(),
                "detection_source": f"execution_events:{row.id}",
                "first_occurrence": _iso(row.created_at),
                "last_occurrence": _iso(row.created_at),
                "root_cause": None,
                "suspected_cause": row.code or row.outcome,
                "acknowledgement": ack,
                "related_cycles": [row.client_order_id],
                "evidence_reference": f"execution_events:{row.id}",
            }
        )

    try:
        from app.engines.supervisor import supervisor

        for engine in supervisor.status().get("engines") or []:
            if engine.get("state") != "ERROR" and not engine.get("last_error"):
                continue
            incident_id = f"engine:{engine.get('engine_id')}"
            ack = acks.get(incident_id)
            incidents.append(
                {
                    "incident_id": incident_id,
                    "timestamp": engine.get("updated_at") or engine.get("last_tick_at"),
                    "severity": "HIGH",
                    "category": "SUPERVISOR_FAILURE",
                    "component": "trading_engine",
                    "engine_id": engine.get("engine_id"),
                    "account_id": engine.get("account_id"),
                    "status": "INVESTIGATING" if ack else "DETECTED",
                    "recovery_status": (
                        "RESOLVED" if ack and ack["result"] == "resolved" else
                        "ACKNOWLEDGED" if ack else "PENDING"
                    ),
                    "description": engine.get("last_error") or f"engine state {engine.get('state')}",
                    "detection_source": "engine_supervisor",
                    "first_occurrence": engine.get("updated_at"),
                    "last_occurrence": engine.get("last_tick_at"),
                    "root_cause": None,
                    "suspected_cause": engine.get("state"),
                    "acknowledgement": ack,
                    "related_cycles": [],
                    "evidence_reference": f"engine:{engine.get('engine_id')}",
                }
            )
    except Exception:  # noqa: BLE001
        pass

    #: The calendar's own availability is an operational fact, not a fabricated event.
    from app.market_data.events import get_default_provider

    calendar = get_default_provider().status()
    if not calendar.get("available"):
        incident_id = "calendar:economic_events"
        ack = acks.get(incident_id)
        incidents.append(
            {
                "incident_id": incident_id,
                "timestamp": calendar.get("last_fetched_at") or _now().isoformat(),
                "severity": "MEDIUM",
                "category": "MARKET_DATA_FAILURE",
                "component": "economic_calendar",
                "engine_id": None,
                "account_id": None,
                "status": "INVESTIGATING" if ack else "DETECTED",
                "recovery_status": (
                    "RESOLVED" if ack and ack["result"] == "resolved" else
                    "ACKNOWLEDGED" if ack else "PENDING"
                ),
                "description": f"economic calendar {calendar.get('provider')} unavailable: {calendar.get('reason')}",
                "detection_source": "economic_events_provider",
                "first_occurrence": None,
                "last_occurrence": calendar.get("last_fetched_at"),
                "root_cause": None,
                "suspected_cause": calendar.get("reason"),
                "acknowledgement": ack,
                "related_cycles": [],
                "evidence_reference": "economic_events_provider.status",
            }
        )

    #: Persist the projection first, then read the operator's decisions back. An
    #: incident that no longer derives (its alert was pruned) still appears from the
    #: table, which is why a resolved incident has a history.
    _upsert_incidents(db, incidents)
    if _persistence_ready(db):
        derived_ids = {row["incident_id"] for row in incidents}
        persisted = db.execute(
            select(IncidentRecord)
            .order_by(IncidentRecord.last_occurrence.desc())
            .limit(200)
        ).scalars().all()
        for record in persisted:
            if record.id not in derived_ids:
                incidents.append(_persisted_incident(db, record, acks.get(record.id)))
        for row in incidents:
            record = db.get(IncidentRecord, row["incident_id"])
            if record is not None:
                row["status"] = record.status
                row["recovery_status"] = record.recovery_status
                row["root_cause"] = record.root_cause
                row["acknowledgement"] = acks.get(record.id)
                row["persisted"] = True

    incidents.sort(key=lambda row: row.get("timestamp") or "", reverse=True)
    incidents = incidents[: max(1, min(limit, 200))]

    history: list[dict[str, Any]] = []
    if _persistence_ready(db):
        history = [
            {
                "incident_id": row.incident_id,
                "action": row.action,
                "actor": row.actor,
                "result": row.result,
                "note": row.note,
                "changes_trading_state": bool(row.changes_trading_state),
                "recorded_at": _iso(row.created_at),
                "action_id": row.id,
            }
            for row in db.execute(
                select(RecoveryActionRecord)
                .order_by(RecoveryActionRecord.created_at.desc())
                .limit(50)
            ).scalars().all()
        ]

    def count(predicate) -> int:
        return sum(1 for row in incidents if predicate(row))

    return {
        "generated_at": _now().isoformat(),
        "source": "incidents + notification_events + execution_events + engine supervisor + economic calendar",
        "summary": {
            "active": count(lambda row: row["status"] != "RESOLVED"),
            "critical": count(lambda row: row["severity"] == "CRITICAL"),
            "warnings": count(lambda row: row["severity"] in ("LOW", "MEDIUM")),
            "resolved": count(lambda row: row["status"] == "RESOLVED"),
            "recovery_pending": count(lambda row: row["recovery_status"] == "PENDING"),
            "last_incident": incidents[0]["timestamp"] if incidents else None,
        },
        "incidents": incidents,
        "recovery_history": history,
        "persisted": _persistence_ready(db),
        "actions": {
            "acknowledge": _persistence_ready(db),
            "health_recheck": True,
            "request_resume": "records a request only; it never releases the kill switch",
        },
    }


def _action(row: RecoveryActionRecord) -> dict[str, Any]:
    return {
        "action_id": row.id,
        "action": row.action,
        "actor": row.actor,
        "result": row.result,
        "note": row.note,
        "changes_trading_state": bool(row.changes_trading_state),
        "detail": dict(row.detail or {}),
        "recorded_at": _iso(row.created_at),
    }


def _latest_acknowledgement(db: Session, incident_id: str) -> dict[str, Any] | None:
    row = db.execute(
        select(RecoveryActionRecord)
        .where(
            RecoveryActionRecord.incident_id == incident_id,
            RecoveryActionRecord.action == "acknowledge",
        )
        .order_by(RecoveryActionRecord.created_at.desc(), RecoveryActionRecord.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if row is None:
        return None
    return {
        "acknowledged_at": _iso(row.created_at),
        "actor": row.actor or "operator",
        "result": row.result or "investigated",
        "note": row.note or "",
        "action_id": row.id,
    }


def incident_detail(
    db: Session,
    incident_id: str,
    *,
    page: int = 1,
    limit: int = 50,
    action: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """One incident and its complete recovery-action history, paginated.

    The derived projection is refreshed first so an incident that exists only as a
    current fact can be opened; a persisted incident survives even when its source
    alert has been pruned. Actions are scoped by ``incident_id``: a resume request or
    another incident's acknowledgement never leaks into this history.
    """

    if not _persistence_ready(db):
        raise RuntimeError("INCIDENTS_TABLE_MISSING")
    incidents_snapshot(db, limit=200)
    record = db.get(IncidentRecord, incident_id)
    if record is None:
        raise KeyError(incident_id)

    page = max(1, int(page))
    limit = max(1, min(int(limit), 200))
    conditions = [RecoveryActionRecord.incident_id == incident_id]
    if action:
        conditions.append(RecoveryActionRecord.action == action.strip().lower())
    if actor:
        #: Substring match for a person, with LIKE wildcards escaped so an operator
        #: typing ``%`` does not silently match everyone.
        needle = (
            actor.strip()
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        conditions.append(RecoveryActionRecord.actor.ilike(f"%{needle}%", escape="\\"))
    total = int(
        db.scalar(
            select(func.count())
            .select_from(RecoveryActionRecord)
            .where(*conditions)
        )
        or 0
    )
    rows = db.execute(
        select(RecoveryActionRecord)
        .where(*conditions)
        .order_by(RecoveryActionRecord.created_at.desc(), RecoveryActionRecord.id.desc())
        .offset((page - 1) * limit)
        .limit(limit)
    ).scalars().all()
    pages = (total + limit - 1) // limit if total else 0

    return {
        "incident": _persisted_incident(
            db, record, _latest_acknowledgement(db, incident_id)
        ),
        "actions": [_action(row) for row in rows],
        "pagination": {
            "page": page,
            "limit": limit,
            "total": total,
            "pages": pages,
            "has_next": page < pages,
            "has_previous": page > 1,
            "filters": {"action": action or "", "actor": actor or ""},
        },
    }


def acknowledge_incident(
    db: Session,
    incident_id: str,
    *,
    actor: str,
    result: str = "investigated",
    note: str = "",
) -> dict[str, Any]:
    """Record an acknowledgement as a durable, append-only recovery action."""

    if not _persistence_ready(db):
        raise RuntimeError("INCIDENTS_TABLE_MISSING")
    snapshot = incidents_snapshot(db, limit=200)
    match = next(
        (row for row in snapshot["incidents"] if row["incident_id"] == incident_id),
        None,
    )
    if match is None:
        raise KeyError(incident_id)
    if result not in ("investigated", "contained", "resolved"):
        raise ValueError(result)

    action = RecoveryActionRecord(
        incident_id=incident_id,
        action="acknowledge",
        actor=actor[:64] or "operator",
        result=result,
        note=note[:600],
        changes_trading_state=False,
        detail={"category": match["category"], "severity": match["severity"]},
    )
    db.add(action)
    incident = db.get(IncidentRecord, incident_id)
    if incident is not None:
        incident.status = "RESOLVED" if result == "resolved" else "INVESTIGATING"
        incident.recovery_status = "RESOLVED" if result == "resolved" else "ACKNOWLEDGED"
    db.commit()
    db.refresh(action)
    return {
        "incident_id": incident_id,
        "acknowledged_at": _iso(action.created_at),
        "actor": action.actor,
        "result": result,
        "note": note,
        "action_id": action.id,
        "changes_trading_state": False,
    }


def record_recovery_request(
    db: Session, action: str, *, actor: str, note: str = ""
) -> dict[str, Any]:
    """Record a safe recovery request. Never changes trading state."""

    allowed = {"health_recheck", "request_resume"}
    if action not in allowed:
        raise ValueError(action)
    if not _persistence_ready(db):
        raise RuntimeError("INCIDENTS_TABLE_MISSING")
    row = RecoveryActionRecord(
        incident_id=None,
        action=action,
        actor=actor[:64] or "operator",
        result="requested" if action == "request_resume" else "recorded",
        note=note[:600],
        changes_trading_state=False,
        detail={"environment": settings.execution_environment},
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "action": action,
        "actor": actor,
        "recorded_at": _iso(row.created_at),
        "action_id": row.id,
        "changes_trading_state": False,
        "note": (
            "Recorded only. Live trading and the kill switch are unchanged; resuming "
            "automation requires the existing authorised controls."
            if action == "request_resume"
            else "Recorded. Use the health endpoint for a fresh reading."
        ),
    }
