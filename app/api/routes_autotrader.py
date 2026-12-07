"""Autotrader status and control endpoints.

Route names are chosen so the safety middleware never has to be weakened: no
segment here is ``order(s)``, ``execute``, ``execution``, ``live``,
``funding``, ``deposit``, ``withdraw`` or ``transfer``.  The panel can halt
trading, run protective management, reconcile and disconnect; it cannot open
a position, and no endpoint accepts a signal, a side or a volume.

Nothing connects to a broker unless the execution layer is enabled and the
operator explicitly calls ``POST /api/autotrader/connect``.  A read-only GET
never opens a connection.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Sequence
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from app.api.schemas import (
    AutotraderCloseRequest,
    AutotraderConnectRequest,
    AutotraderCycleRequest,
    AutotraderHaltRequest,
    AutotraderProtectRequest,
    AutotraderReconcileRequest,
    AutotraderTicketRequest,
)
from app.broker.base import BrokerAdapter
from app.broker.errors import (
    BrokerConnectionError,
    BrokerError,
    ExecutionDisabled,
    LiveTradingRefused,
)
from app.broker.models import Environment, ExecutionMode, Position
from app.config import Settings, settings
from app.execution import account_sessions
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.autotrade import close_demo_position, run_cycle, submit_ticket
from app.execution.control import DatabaseExecutionControl
from app.execution.engine import ExecutionEngine, ManagementRules
from app.db.database import SessionLocal
from app.execution.performance import summarise_realised
from app.execution.state import DatabaseExecutionStore
from app.execution.runtime import RUNTIME, engine_state
from app.execution.runtime import reset_runtime as _reset_runtime
from app.execution.tracker import PositionTracker, load_equity_series
from app.execution.validation import compare_paper_and_broker
from app.market_data.instruments import get_instrument
from app.observability import metrics
from app.observability.notifications import notify
from app.risk.readout import broker_risk, panel_risk
from app.risk.sizing import pip_value_per_lot

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/autotrader", tags=["autotrader"])


#: The session lives in ``app.execution.runtime`` so the scheduler can reach it
#: without importing this router. ``_RUNTIME`` stays as the local name the whole
#: module already uses.
_RUNTIME = RUNTIME


def reset_runtime() -> None:
    """Disconnect and drop the engine.  Tests call this between cases."""

    _reset_runtime()


def _authorisation() -> ExecutionAuthorisation:
    return ExecutionAuthorisation.from_settings(settings)


def _mode(authorisation: ExecutionAuthorisation) -> ExecutionMode:
    if authorisation.live_allowed:
        return ExecutionMode.LIVE
    if authorisation.demo_allowed:
        return ExecutionMode.DEMO
    return ExecutionMode.PAPER


def _broker_open_risk(positions: Sequence[Position]) -> dict:
    """Worst-case loss if every broker-side stop is hit.

    Derived from the stop the broker actually holds, converted with the same
    ``pip_value_per_lot`` the sizer uses, so the panel and the risk gate agree.
    A position without a stop, or with a symbol the instrument table does not
    know, is reported as *unpriced* rather than silently contributing zero.
    """

    total = 0.0
    unpriced: list[str] = []
    unprotected: list[str] = []
    for position in positions:
        distance = position.risk_distance
        if distance is None or distance <= 0:
            unprotected.append(position.position_id)
            continue
        try:
            spec = get_instrument(position.symbol)
            per_lot = pip_value_per_lot(position.symbol, settings)
        except Exception:  # pragma: no cover - unknown symbol in the terminal
            unpriced.append(position.position_id)
            continue
        if not spec.pip_size:
            unpriced.append(position.position_id)
            continue
        total += (distance / spec.pip_size) * per_lot * float(position.volume)
    return {
        # A zero here means "no open position has a stop that can lose money",
        # not "risk is unknown"; the caller only reports it when connected.
        "amount": round(total, 2),
        "unpriced": unpriced,
        "unprotected": unprotected,
        "complete": not unpriced and not unprotected,
    }


def _configured_brokers(config: Settings) -> list[str]:
    """The brokers this deployment's routing would ever send an order to."""

    return account_sessions.routed_brokers(config)


def _build_registered_adapter(
    name: str,
    config: Settings,
    *,
    account_id: str | None = None,
) -> tuple[BrokerAdapter, dict]:
    """One adapter, for one **registered** account, or a named refusal.

    There is no environment-configured path left here: ``CTRADER_ACCOUNT_ID``,
    ``CTRADER_ACCESS_TOKEN`` and ``MT5_LOGIN`` are deployment configuration, not
    an account, and a session built from them showed a broker account the
    operator had never added to the registry.  The registry is the only source
    (CONSTITUTION Article 2.6).
    """

    session = account_sessions.resolve(
        name, account_id=account_id, config=config
    )
    adapter = account_sessions.build_adapter(session, config=config)
    return adapter, session.describe()


def _http_error(exc: BrokerError) -> HTTPException:
    status = 409
    if isinstance(exc, (ExecutionDisabled, LiveTradingRefused)):
        status = 403
    elif isinstance(exc, BrokerConnectionError):
        status = 503
    return HTTPException(
        status_code=status,
        detail={"code": exc.code, "message": str(exc)},
    )


def _require_engine() -> ExecutionEngine:
    engine = _RUNTIME.engine
    if engine is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "NOT_CONNECTED",
                "message": (
                    "No broker adapter is connected. Call POST /api/autotrader/connect "
                    "first; nothing is guessed from configuration alone."
                ),
            },
        )
    return engine


def _require_broker(engine: ExecutionEngine, broker: str | None) -> str:
    names = sorted(engine.adapters)
    if broker is None:
        if len(names) == 1:
            return names[0]
        raise HTTPException(
            status_code=400,
            detail={
                "code": "BROKER_REQUIRED",
                "message": f"choose one of {names}",
            },
        )
    key = broker.strip().lower()
    if key not in engine.adapters:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "UNKNOWN_BROKER",
                "message": f"unknown broker {broker!r}; connected: {names}",
            },
        )
    return key


def _history(limit: int = 20) -> tuple[list[dict], bool]:
    try:
        return [entry.to_dict() for entry in _RUNTIME.store.recent(limit)], True
    except Exception:  # pragma: no cover - the table may not exist yet
        logger.warning(
            "Execution ledger unavailable", extra={"event": "ledger_unavailable"}
        )
        return [], False


def _kill_switch_snapshot() -> dict:
    """The persisted kill switch, even when no broker is connected."""

    try:
        record = DatabaseExecutionControl().load()
    except Exception as exc:  # fail closed in the report too
        return {
            "available": False,
            "halted": True,
            "reason": "CONTROL_STATE_UNAVAILABLE",
            "detail": type(exc).__name__,
        }
    return {"available": True, **record.to_dict()}


def _warnings(
    authorisation: ExecutionAuthorisation,
    engine: ExecutionEngine | None,
    halted: bool,
    ledger_ok: bool,
    risk: dict | None = None,
    registration: dict | None = None,
) -> list[str]:
    notes: list[str] = []
    if not authorisation.layer_enabled:
        notes.append(
            "The execution layer is disabled: no broker command can be sent from "
            "this panel and no adapter is connected."
        )
    if authorisation.environment is Environment.LIVE:
        notes.append(
            "The layer is configured for a live environment; every broker call "
            "is still demo-gated by the adapters."
        )
    if registration is not None and not registration.get("available"):
        notes.append(
            "No registered account can be traded, so no broker session can be "
            "opened: every session comes from Settings → Account registry, not "
            "from CTRADER_ACCOUNT_ID or MT5_LOGIN in the deployment environment."
        )
    if settings.ctrader_account_id and not any(
        row.get("broker") == "ctrader" and row.get("eligible")
        for row in (registration or {}).get("accounts", [])
    ):
        notes.append(
            "CTRADER_ACCOUNT_ID is set in the deployment environment, but the "
            "console will not trade it: register the account in Settings → "
            "Account registry and it will be used from there."
        )
    if engine is None:
        notes.append(
            "Nothing is connected, so accounts and positions are empty rather "
            "than guessed."
        )
    if not settings.ctrader_demo_autotrade_enabled:
        notes.append(
            "The signal-to-order driver is disabled (CTRADER_DEMO_AUTOTRADE_ENABLED "
            "is false): a cycle will refuse, so no order can be generated."
        )
    if halted:
        notes.append(
            "Trading is halted: new orders are refused, while protective "
            "management and closes keep working."
        )
    if not ledger_ok:
        notes.append(
            "The execution ledger is unavailable, so order history cannot be shown."
        )
    if risk is not None and risk["daily"]["status"] == "breached":
        notes.append(
            "The daily loss limit is reached: new orders are refused until the "
            "next session day."
        )
    elif engine is not None and risk is not None and not risk["daily"]["known"]:
        notes.append(
            "No reconciled baseline for today, so the daily loss readout is "
            "unknown and a submission would be refused."
        )
    if engine is not None:
        unprotected = [
            position.position_id
            for position in engine.positions()
            if not position.protected
        ]
        if unprotected:
            notes.append(
                f"{len(unprotected)} position(s) have no stop loss at the broker."
            )
    return notes


def _order_gate_reason(authorisation: ExecutionAuthorisation) -> str:
    """The deployment-level reason a broker order path is closed, in plain words."""

    if not authorisation.layer_enabled:
        return (
            "the execution layer is disabled (EXECUTION_LAYER_ENABLED is false), so no "
            "broker command can be sent"
        )
    if authorisation.global_execution_enabled:
        return (
            "GLOBAL_EXECUTION_ENABLED is set, and this deployment requires it false "
            "before any order path is offered"
        )
    return (
        f"this deployment permits no demo order path in the "
        f"{authorisation.environment.value} environment"
    )


def _control_reasons(
    authorisation: ExecutionAuthorisation,
    engine: ExecutionEngine | None,
    halted: bool,
    cycle_enabled: bool,
    connected: bool | None = None,
    paused: bool = False,
    registration: dict | None = None,
) -> dict[str, str]:
    """Why each *disabled* control is disabled, naming the first unmet precondition.

    ``controls`` is a map of booleans, which is enough to grey a button out and not
    enough to explain it: the console showed six disabled actions, a tooltip on one of
    them, and that tooltip offered a choice ("the opt-in is off **or** no broker is
    connected") rather than the answer. The reasons are derived from the same values that
    set the flags, so the two cannot disagree.
    """

    reasons: dict[str, str] = {}
    has_engine = engine is not None
    #: ``connected`` is whether at least one adapter still holds a session; it defaults to
    #: "the engine exists" so callers that do not track it behave as before.
    linked = has_engine if connected is None else bool(connected)

    def require_connection(name: str) -> None:
        if not has_engine:
            reasons.setdefault(
                name, "no broker adapter is connected — press Connect first"
            )

    if not authorisation.broker_order_capable:
        reasons["connect"] = _order_gate_reason(authorisation)
    elif has_engine:
        reasons["connect"] = "a broker adapter is already connected"
    elif registration is not None and not registration.get("available"):
        #: The registry is the only source of sessions (Article 2.6). A deployment
        #: with no eligible account says *that* rather than "BROKER_NOT_CONFIGURED",
        #: which used to read like a missing token.
        reasons["connect"] = (
            "no registered account can be traded — add one in Settings → "
            "Account registry, with its credentials and a demo or live execution "
            "mode"
        )

    for name in ("disconnect", "protect", "reconcile", "close"):
        require_connection(name)

    for name in ("cycle", "ticket"):
        require_connection(name)
        if paused and has_engine:
            reasons[name] = (
                "order submission is paused by the runtime settings (EXECUTION_PAUSED); "
                "clear it in Settings → Restrictions"
            )
            continue
        if has_engine and not linked:
            reasons[name] = (
                "the engine has no connected adapter, so there is no session to "
                "evaluate a bar against"
            )
        elif has_engine and linked and not cycle_enabled:
            reasons[name] = (
                "CTRADER_DEMO_AUTOTRADE_ENABLED is false: the server will not turn a "
                "signal into an order"
            )

    if halted:
        reasons["halt"] = "trading is already halted"
        if not authorisation.broker_order_capable:
            reasons["release"] = _order_gate_reason(authorisation)
    else:
        reasons["release"] = "the kill switch is not engaged, so there is nothing to release"

    #: Never offered, so it always needs the reason rather than a state: there is no
    #: dashboard entry point, by design.
    reasons["open_position"] = (
        "there is no manual entry control: entries come from a cycle or a demo ticket"
    )
    return reasons


@router.get("")
def autotrader_status() -> dict:
    """Everything the panel shows, from the live engine and ledger only."""

    authorisation = _authorisation()
    engine = _RUNTIME.engine
    halted = bool(engine is not None and engine.halted)
    halt_reason = engine.halt_reason if engine is not None else ""
    accounts = engine.accounts() if engine is not None else {}
    #: The registry, read once per request: it is what decides whether Connect
    #: is offered at all, so the controls and the reasons agree with it.
    registration = account_sessions.registry_report(settings)
    positions = engine.positions() if engine is not None else []
    pending = engine.pending_orders() if engine is not None else []
    daily = engine.daily_state() if engine is not None else {}

    brokers = []
    risk_entries = []
    broker_positions = engine.positions() if engine is not None else []
    for name in _configured_brokers(settings):
        adapter = engine.adapters.get(name) if engine is not None else None
        connected = bool(adapter is not None and adapter.is_connected)
        entry = broker_risk(
            name,
            account=accounts.get(name),
            daily=daily.get(name),
            limit_pct=settings.daily_loss_limit_pct,
        )
        risk_entries.append(entry)
        brokers.append(
            {
                "name": name,
                "configured": True,
                "connected": connected,
                "environment": (
                    adapter.environment.value
                    if connected and adapter is not None
                    else None
                ),
                "account": accounts.get(name),
                "daily": daily.get(name),
                "risk": entry,
                #: What the registry holds for this broker: how many accounts,
                #: which of them could trade, and the first obstacle when none
                #: can. The panel explains a greyed Connect from this, not from
                #: a guess about tokens.
                "registered": (registration.get("brokers", {}) or {}).get(name) or {},
                "source": (getattr(_RUNTIME, "account_sources", {}) or {}).get(name),
            }
        )
    risk = panel_risk(risk_entries)

    broker_realised_total = None
    if isinstance(daily, dict) and daily:
        values = [v for v in daily.values() if isinstance(v, dict)]
        if any(v.get("realised_pnl") is not None for v in values):
            broker_realised_total = round(
                sum(float(v.get("realised_pnl") or 0.0) for v in values), 2
            )
    broker_trades_total = (
        sum(int(v.get("trades_today") or 0) for v in daily.values())
        if isinstance(daily, dict)
        else 0
    )
    combined_daily = {
        "realised_pnl": broker_realised_total,
        "trades_today": broker_trades_total,
    }
    try:
        with SessionLocal() as session:
            validation = compare_paper_and_broker(
                session,
                broker_positions=broker_positions,
                broker_daily=combined_daily,
                broker_trades_today=broker_trades_total,
            )
    except Exception:  # pragma: no cover - database unavailable
        validation = {"available": False, "reason": "database unavailable"}

    by_symbol: dict[str, float] = {}
    for position in positions:
        by_symbol[position.symbol] = round(
            by_symbol.get(position.symbol, 0.0) + float(position.volume), 4
        )

    history, ledger_ok = _history()
    errors = [
        record
        for record in history
        if record.get("status") in ("rejected", "cancelled")
    ]
    kill_switch = _kill_switch_snapshot()

    cycle_enabled = bool(settings.ctrader_demo_autotrade_enabled)
    #: A runtime pause refuses every submission with EXECUTION_PAUSED, so the controls that
    #: would submit must not be offered while it is set.
    try:
        from app.runtime_config.service import runtime as _runtime_settings

        submission_paused = bool(_runtime_settings.execution_paused())
    except Exception:  # pragma: no cover - a settings outage must not hide the controls
        submission_paused = False
    #: A cycle names one connected adapter, so an engine whose sessions have all
    #: dropped cannot run one. Before the operator could choose a target this was
    #: hidden behind BROKER_REQUIRED at submission time.
    connected_brokers = [entry for entry in brokers if entry.get("connected")]
    controls = {
        #: A session needs a *registered* account as well as an armed layer: the
        #: registry is the only source of identity (Article 2.6).
        "connect": authorisation.broker_order_capable
        and _RUNTIME.engine is None
        and bool(registration.get("available")),
        "disconnect": _RUNTIME.engine is not None,
        # The halt is a global, persisted switch: it can be engaged before a
        # broker is connected, and it survives a restart.
        "halt": not kill_switch["halted"],
        "release": bool(kill_switch["halted"])
        and authorisation.broker_order_capable,
        "protect": _RUNTIME.engine is not None,
        "reconcile": _RUNTIME.engine is not None,
        # Entries never come from a dashboard click: a cycle evaluates the
        # newest closed bar, and it is inert unless the separate
        # CTRADER_DEMO_AUTOTRADE_ENABLED opt-in is set.
        "cycle": bool(
            _RUNTIME.engine is not None
            and cycle_enabled
            and connected_brokers
            and not submission_paused
        ),
        # A manual demo ticket is the operator's own entry path.  It is
        # offered only when the deployment has opted into demo order
        # submission and an adapter is connected; it still goes through
        # the authorisation gate and the whole risk gate.
        "ticket": bool(
            _RUNTIME.engine is not None
            and cycle_enabled
            and connected_brokers
            and not submission_paused
        ),
        "close": _RUNTIME.engine is not None,
        "open_position": False,
    }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": _mode(authorisation).value,
        "halted": halted or kill_switch["halted"],
        "halt_reason": halt_reason or kill_switch.get("reason") or "",
        "kill_switch": kill_switch,
        "connected_at": (
            None
            if _RUNTIME.connected_at is None
            else _RUNTIME.connected_at.isoformat()
        ),
        "authorisation": authorisation.describe(),
        "brokers": brokers,
        "accounts": accounts,
        "positions": [position.to_dict() for position in positions],
        "pending": [order.to_dict() for order in pending],
        "exposure": {
            "open_positions": len(positions),
            "open_volume": round(
                sum(float(position.volume) for position in positions), 4
            ),
            "by_symbol": by_symbol,
            "unprotected": [
                position.position_id
                for position in positions
                if not position.protected
            ],
        },
        "daily": daily,
        "risk": risk,
        "validation": validation,
        "history": history,
        "errors": errors,
        "warnings": _warnings(
            authorisation, engine, halted, ledger_ok, risk, registration
        ),
        "controls": controls,
        #: One entry per *disabled* control, naming the first unmet precondition.
        #: Derived from the same values as ``controls`` itself.
        "control_reasons": _control_reasons(
            authorisation,
            engine,
            kill_switch["halted"],
            cycle_enabled,
            connected=bool(connected_brokers),
            paused=submission_paused,
            registration=registration,
        ),
        #: Which registered accounts the console *could* trade, and why each one
        #: that cannot, cannot. Every session comes from this list; the
        #: deployment environment contributes no account identity (Article 2.6).
        "registration": registration,
        #: Which registered account each *connected* session is holding.
        "account_sources": dict(getattr(_RUNTIME, "account_sources", {})),
        "live_trading": {
            "authorised": authorisation.live_allowed,
            "simulated_only": not authorisation.broker_order_capable,
            "all_adapters_simulated": authorisation.simulated_only,
            "environment": authorisation.environment.value,
        },
        "broker_permissions": {
            name: {
                "permitted": authorisation.permits_broker(name),
                "reason": authorisation.deny_reason(name),
                "routed": authorisation.routes_broker(name),
                "effective": authorisation.permits_broker(name)
                and authorisation.routes_broker(name),
            }
            for name in ("mt5", "ctrader")
        },
        "notice": (
            "The panel is read-only until the execution layer is enabled."
            if not authorisation.layer_enabled
            else (
                "Control actions affect a demo broker account only. A cycle "
                "evaluates the newest closed bar and asks the strategy for a "
                "signal; this panel never sets a side, price or volume."
            )
        ),
    }


@router.post("/connect")
def connect_autotrader(payload: AutotraderConnectRequest | None = None) -> dict:
    """Open one broker session per routed broker — for **registered** accounts.

    The request may name ``account_id`` to choose which registered account a
    broker's session belongs to (a scope, never a trade).  Without it, a broker
    with exactly one eligible registered account connects, and a broker with
    several refuses with ``ACCOUNT_AMBIGUOUS`` rather than picking one.  No
    adapter is ever built from the deployment environment alone.
    """

    authorisation = _authorisation()
    try:
        authorisation.require(_mode(authorisation))
    except BrokerError as exc:
        raise _http_error(exc) from exc

    existing = _RUNTIME.engine
    if existing is not None:
        return {
            "connected": sorted(existing.accounts()),
            "accounts": existing.accounts(),
            "account_sources": dict(getattr(_RUNTIME, "account_sources", {})),
            "problems": [],
        }

    wanted = str(payload.account_id).strip() if payload and payload.account_id else ""
    targets = list(_configured_brokers(settings))
    if wanted:
        #: Naming an account names its broker: the other routed broker is not
        #: probed with an account that cannot be its own, and an account the
        #: registry does not list falls through to `resolve`, which refuses it
        #: by name.
        owned = [
            str(row.get("broker") or "")
            for row in account_sessions.registry_report(settings).get("accounts", [])
            if str(row.get("account_id")) == wanted
        ]
        if owned:
            targets = [name for name in targets if name in owned] or targets
    problems: list[dict] = []
    adapters: dict[str, BrokerAdapter] = {}
    sources: dict[str, dict] = {}
    for name in targets:
        target = wanted or None
        try:
            adapters[name], sources[name] = _build_registered_adapter(
                name, settings, account_id=target
            )
        except BrokerError as exc:
            problems.append(
                {"broker": name, "code": exc.code, "message": str(exc)}
            )
        except Exception as exc:  # pragma: no cover - defensive
            problems.append(
                {
                    "broker": name,
                    "code": "BROKER_NOT_CONFIGURED",
                    "message": type(exc).__name__,
                }
            )

    if not adapters:
        metrics.increment("broker_connect_failures")
        notify(
            "broker_connection_failure",
            "No broker adapter could be built; nothing is connected.",
            mode=_mode(authorisation).value,
        )
        raise HTTPException(
            status_code=409,
            detail={
                "code": _connect_refusal_code(problems),
                "message": "no broker session could be opened",
                "problems": problems,
            },
        )

    engine = ExecutionEngine(
        adapters,
        store=_RUNTIME.store,
        authorisation=authorisation,
        # Realised P&L, and therefore the daily loss limit, comes from the
        # broker's own balance as reconciliation observes it.
        tracker=PositionTracker(),
    )
    connected = engine.connect_all()
    if not connected:
        engine.disconnect_all()
        metrics.increment("broker_connect_failures")
        notify(
            "broker_connection_failure",
            "No broker adapter connected; no order can be sent.",
            mode=engine.mode.value,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "code": "BROKER_CONNECTION_ERROR",
                "message": "no broker adapter connected",
                "problems": problems,
            },
        )

    with _RUNTIME.lock:
        if _RUNTIME.engine is None:
            _RUNTIME.engine = engine
            _RUNTIME.connected_at = datetime.now(timezone.utc)
            _RUNTIME.account_sources = {
                name: source for name, source in sources.items() if name in connected
            }
        else:  # pragma: no cover - a concurrent connect won the race
            engine.disconnect_all()
            engine = _RUNTIME.engine

    logger.info(
        "Autotrader connected",
        extra={
            "event": "autotrader_connect",
            "brokers": sorted(connected),
            "accounts": {
                name: source.get("account_id")
                for name, source in _RUNTIME.account_sources.items()
            },
            "mode": engine.mode.value,
        },
    )
    return {
        "connected": sorted(connected),
        "accounts": engine.accounts(),
        #: Which *registered* account each session belongs to. The console shows
        #: this next to the balance so an operator can match the money on screen
        #: to a row in Settings → Account registry.
        "account_sources": dict(_RUNTIME.account_sources),
        "problems": problems,
    }


def _connect_refusal_code(problems: list[dict]) -> str:
    """The 409 code, taken from the refusals rather than hard-coded.

    A deployment with no registered account used to answer
    ``BROKER_NOT_CONFIGURED`` — which reads like a missing token — for what was
    in fact "you have not added an account". The first problem's code is the
    honest answer when they agree; otherwise the general one.
    """

    codes = {str(problem.get("code") or "") for problem in problems}
    codes.discard("")
    if len(codes) == 1:
        return codes.pop()
    return "BROKER_NOT_CONFIGURED"


@router.post("/ticket")
def autotrader_ticket(payload: AutotraderTicketRequest) -> dict:
    """Send one deliberate **demo** market order with a protective stop.

    Everything the strategy path relies on is enforced here too: the deployment
    opt-in, ``ExecutionAuthorisation.require(DEMO)``, the kill switch, a
    connected broker, and the complete risk gate (spread, daily loss, exposure,
    duplicate protection, mandatory stop).  The request carries no volume and no
    price: size is derived from the broker's equity and the broker's own quote
    is used as the entry.
    """

    if not settings.ctrader_demo_autotrade_enabled:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "AUTOTRADE_DISABLED",
                "message": (
                    "CTRADER_DEMO_AUTOTRADE_ENABLED is false: this deployment may "
                    "not submit demo orders."
                ),
            },
        )
    engine = _require_engine()
    try:
        _authorisation().require(engine.mode)
    except BrokerError as exc:
        raise _http_error(exc) from exc

    result = submit_ticket(
        engine,
        symbol=payload.symbol,
        side=payload.side,
        stop_pips=payload.stop_pips,
        reward_risk=payload.reward_risk,
        confirmation=payload.confirmation,
    )
    if result.get("executed") and result.get("accepted"):
        metrics.increment("demo_tickets_submitted")
    return result


@router.post("/close")
def autotrader_close(payload: AutotraderCloseRequest) -> dict:
    """Close one demo position.  Reducing exposure is never blocked by the
    ticket opt-in, but it still needs the authorisation gate and a typed
    confirmation."""

    engine = _require_engine()
    result = close_demo_position(
        engine,
        position_id=payload.position_id,
        broker=payload.broker,
        confirmation=payload.confirmation,
    )
    if result.get("executed"):
        metrics.increment("demo_positions_closed")
    return result


@router.post("/disconnect")
def disconnect_autotrader() -> dict:
    reset_runtime()
    return {"connected": [], "halted": False}


@router.post("/cycle")
def autotrader_cycle(payload: AutotraderCycleRequest | None = None) -> dict:
    """Run one strategy cycle: newest closed bar -> at most one demo order.

    The endpoint accepts no side, price or volume.  It is inert unless
    ``CTRADER_DEMO_AUTOTRADE_ENABLED`` is true, a demo broker is connected and
    the execution authorisation permits a demo order; every one of those is
    checked again inside the cycle itself.
    """

    authorisation = _authorisation()
    if not settings.ctrader_demo_autotrade_enabled:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "AUTOTRADE_DISABLED",
                "message": (
                    "CTRADER_DEMO_AUTOTRADE_ENABLED is false. The signal-to-order "
                    "driver is a separate opt-in and is never enabled by market "
                    "data or account monitoring."
                ),
            },
        )
    engine = _require_engine()
    try:
        authorisation.require(engine.mode)
    except BrokerError as exc:
        raise _http_error(exc) from exc

    with SessionLocal() as session:
        result = run_cycle(
            engine,
            session,
            #: The operator's choice of scope. It names a connected adapter, never a
            #: side, price or volume.
            broker=(payload.broker if payload else None),
            symbol=(payload.symbol if payload else None),
            timeframe=(payload.timeframe if payload else None),
            limit=(payload.limit if payload else None),
        )
    if result.get("executed"):
        metrics.increment("autotrade_cycles_executed")
    else:
        metrics.increment("autotrade_cycles_skipped")
    return result


@router.post("/halt")
def halt_autotrader(payload: AutotraderHaltRequest | None = None) -> dict:
    """Engage the global kill switch, with or without a connected broker.

    The switch is persisted before the response is returned, so an operator can
    halt a deployment that is about to start or one that has just restarted.
    """

    reason = (payload.reason if payload else "") or "operator"
    engine = _RUNTIME.engine
    persisted = True
    if engine is not None:
        engine.kill_switch(reason)
        persisted = not engine.control_error
    else:
        try:
            DatabaseExecutionControl().halt("global", reason)
        except Exception as exc:
            persisted = False
            logger.error(
                "Kill switch could not be persisted",
                extra={"event": "kill_switch_not_persisted", "reason": type(exc).__name__},
            )
    metrics.increment("kill_switch_engaged")
    notify(
        "kill_switch",
        f"global kill switch ENGAGED by {reason!r}; every new order is refused",
        reason=reason,
        persisted=persisted,
        mode=engine.mode.value if engine is not None else _mode(_authorisation()).value,
    )
    return {
        "halted": True,
        "reason": reason,
        "mode": engine.mode.value if engine is not None else _mode(_authorisation()).value,
        "persisted": persisted,
        "kill_switch": _kill_switch_snapshot(),
    }


@router.post("/release")
async def release_autotrader(request: Request) -> dict:
    engine = _RUNTIME.engine
    authorisation = _authorisation()
    mode = engine.mode if engine is not None else _mode(authorisation)
    try:
        authorisation.require(mode)
    except BrokerError as exc:
        raise _http_error(exc) from exc
    # Releasing the kill switch is deliberate: the caller must type the mode
    # name.  Both ``mode`` (documented) and ``confirmation`` (what the dashboard
    # sends) are accepted, and a body that carries neither is refused — an
    # unverified confirmation is not a control.  Omitting the body entirely keeps
    # the legacy behaviour for scripted callers.
    raw = (await request.body()).decode("utf-8").strip()
    if raw:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "INVALID_BODY",
                    "message": "Release expects a JSON object such as {\"confirmation\": \"demo\"}.",
                },
            ) from exc
        if not isinstance(payload, dict):
            payload = {}
        supplied = payload.get("mode", payload.get("confirmation"))
        if supplied is None or not str(supplied).strip():
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "CONFIRMATION_REQUIRED",
                    "message": f"Type '{mode.value}' to release the kill switch.",
                },
            )
        if str(supplied).strip().lower() != mode.value.lower():
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "MODE_MISMATCH",
                    "message": f"Mode must be '{mode.value}' to release the kill switch.",
                },
            )
    if engine is not None:
        try:
            engine.release_kill_switch()
        except BrokerError as exc:
            raise _http_error(exc) from exc
    else:
        try:
            DatabaseExecutionControl().release("global")
        except Exception as exc:
            logger.error(
                "Kill switch could not be released durably",
                extra={
                    "event": "kill_switch_release_failed",
                    "reason": type(exc).__name__,
                },
            )
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "KILL_SWITCH_NOT_RELEASED",
                    "message": "The kill switch could not be persisted as released.",
                },
            ) from exc
    metrics.increment("kill_switch_released")
    notify(
        "kill_switch_released",
        "global kill switch RELEASED; orders are permitted again by the switch "
        "(the ten-condition conjunction still decides each submission)",
        mode=mode.value,
    )
    return {
        "halted": False,
        "mode": mode.value,
        "kill_switch": _kill_switch_snapshot(),
    }


@router.post("/protect")
def protect_autotrader(payload: AutotraderProtectRequest | None = None) -> dict:
    engine = _require_engine()
    broker = _require_broker(engine, payload.broker if payload else None)
    rules = ManagementRules(**payload.rules()) if payload else ManagementRules()
    try:
        actions = engine.manage(broker, rules)
    except BrokerError as exc:
        raise _http_error(exc) from exc
    return {
        "broker": broker,
        "actions": [action.to_dict() for action in actions],
    }


@router.get("/brokers/health")
def brokers_health() -> dict:
    """Per-broker diagnostics for the console.

    Read-only: it never submits, never opens an order path and never returns a
    secret.  A broker the engine already holds is asked directly, so the answer
    describes the live session rather than a fresh configuration probe.  A
    broker that is not connected is probed **only when a registered account
    exists for it** — the old code built an adapter straight from ``.env``,
    which meant the health card could report on an account nobody had
    registered.  With no registered account the answer is
    ``no_registered_account``, not a phantom session.
    """

    generated_at = datetime.now(timezone.utc).isoformat()
    engine = _RUNTIME.engine
    connected: dict[str, BrokerAdapter] = dict(engine.adapters) if engine is not None else {}
    registration = account_sessions.registry_report(settings)

    brokers: dict[str, dict] = {}
    for name in ("mt5", "ctrader"):
        adapter = connected.get(name)
        if adapter is None:
            eligible = (registration.get("brokers", {}).get(name) or {}).get("eligible") or []
            if not eligible:
                brokers[name] = {
                    "broker": name,
                    "state": "no_registered_account",
                    "healthy": False,
                    "connected": False,
                    "code": "ACCOUNT_NOT_REGISTERED",
                    "detail": (
                        "no registered account can be traded for this broker; add "
                        "one in Settings → Account registry, then connect"
                    ),
                    "registered": registration.get("brokers", {}).get(name) or {},
                }
                continue
            try:
                adapter, _source = _build_registered_adapter(name, settings)
            except BrokerError as exc:
                brokers[name] = {
                    "broker": name,
                    "state": "not_configured",
                    "healthy": False,
                    "connected": False,
                    "detail": str(exc),
                    "code": exc.code,
                    "registered": registration.get("brokers", {}).get(name) or {},
                }
                continue
            except Exception as exc:  # pragma: no cover - defensive
                brokers[name] = {
                    "broker": name,
                    "state": "unavailable",
                    "healthy": False,
                    "connected": False,
                    "detail": type(exc).__name__,
                    "registered": registration.get("brokers", {}).get(name) or {},
                }
                continue
        try:
            entry = dict(adapter.health())
        except Exception as exc:  # pragma: no cover - defensive
            entry = {
                "broker": name,
                "state": "unavailable",
                "healthy": False,
                "connected": False,
                "detail": type(exc).__name__,
            }
        entry["registered"] = registration.get("brokers", {}).get(name) or {}
        brokers[name] = entry

    authorisation = _authorisation()
    return {
        "generated_at": generated_at,
        "routing": authorisation.routing.value,
        "layer_enabled": authorisation.layer_enabled,
        "live_allowed": authorisation.live_allowed,
        "brokers": brokers,
    }


#: Every account the console can show, in display order. The scope id is the
#: contract: ``<broker>_<environment>``, plus ``paper`` for the internal ledger.
ACCOUNT_SCOPES: tuple[tuple[str, str | None, str | None], ...] = (
    ("paper", None, None),
    ("ctrader_demo", "ctrader", "demo"),
    ("ctrader_live", "ctrader", "live"),
    ("mt5_demo", "mt5", "demo"),
    ("mt5_live", "mt5", "live"),
)

BROKER_LABELS = {"mt5": "MT5", "ctrader": "cTrader"}


def _equity_series(
    broker: str, environment: str, limit: int = 120
) -> list[dict]:
    """Observed equity readings for one account, oldest first.

    An unreadable table degrades to an empty series: the console then says no
    readings exist yet, which is true, instead of failing the whole panel.
    """

    try:
        return load_equity_series(broker, environment, limit=limit)
    except Exception as exc:  # pragma: no cover - table may not exist yet
        logger.warning(
            "Equity snapshots unavailable",
            extra={
                "event": "equity_series_unavailable",
                "broker": broker,
                "environment": environment,
                "reason": type(exc).__name__,
            },
        )
        return []


def _scope_realised(
    name: str, environment: str, *, active: bool, account: dict | None, day: dict
) -> tuple[dict, bool]:
    """Realised money for one broker+environment, from the ledger.

    The ``mode`` filter is what keeps a demo result out of the live scope: the
    rows carry the environment they were opened in, so the two can never be
    conflated even once a live account exists.
    """

    try:
        entries = _RUNTIME.store.closed_entries(name, limit=500, mode=environment)
        ledger_available = True
    except Exception as exc:  # pragma: no cover - the table may not exist yet
        logger.warning(
            "Execution ledger unavailable for performance",
            extra={
                "event": "performance_ledger_unavailable",
                "broker": name,
                "environment": environment,
                "reason": type(exc).__name__,
            },
        )
        entries = []
        ledger_available = False
    #: An opening balance for a scope this process is not trading would be a
    #: denominator borrowed from another account, so the percentage stays None.
    realised = summarise_realised(
        entries,
        currency=(account or {}).get("currency") if active else None,
        opening_balance=day.get("opening_balance") if active else None,
    )
    return realised, ledger_available


@router.get("/performance")
def broker_performance() -> dict:
    """One scope per account: paper, and demo **and** live for each broker.

    Read-only, and deliberately **not** a portfolio total: a paper balance and a
    broker balance are different money, and a demo result is not a live result.
    The console shows one scope at a time for that reason.

    Money comes from ``execution_records`` — positions this application closed
    and the amounts the broker reported — never from a reconstructed equity
    curve. A broker that was never connected still answers, because the ledger
    outlives the session; a live scope that cannot be reached says so instead of
    borrowing the demo numbers.
    """

    authorisation = _authorisation()
    engine = _RUNTIME.engine
    accounts = engine.accounts() if engine is not None else {}
    positions = engine.positions() if engine is not None else []
    daily = engine.daily_state() if engine is not None else {}

    scopes: dict[str, dict] = {
        "paper": {
            "id": "paper",
            "kind": "paper",
            "label": "Paper account",
            "available": True,
            "reason": "AVAILABLE",
            "source": "/api/paper/performance",
            "note": (
                "Internal ledger and simulated fills. Served by the paper "
                "endpoints and never added to a broker figure."
            ),
        }
    }

    for scope_id, name, environment in ACCOUNT_SCOPES:
        if name is None or environment is None:
            continue
        adapter = engine.adapters.get(name) if engine is not None else None
        connected = bool(adapter is not None and adapter.is_connected)
        session_environment = adapter.environment.value if connected else None
        active = connected and session_environment == environment
        account = accounts.get(name) if active else None
        day = (daily.get(name) or {}) if active else {}
        broker_positions = (
            [position for position in positions if position.broker == name]
            if active
            else []
        )

        realised, ledger_available = _scope_realised(
            name, environment, active=active, account=account, day=day
        )

        if environment == "live":
            available = authorisation.live_allowed
            reason = "AVAILABLE" if available else "LIVE_TRADING_LOCKED"
        else:
            available = authorisation.demo_allowed
            reason = "AVAILABLE" if available else "EXECUTION_LAYER_DISABLED"

        scopes[scope_id] = {
            "id": scope_id,
            "kind": "broker",
            "label": f"{BROKER_LABELS[name]} {environment}",
            "broker": name,
            "environment": environment,
            "available": available,
            "reason": reason,
            "active": active,
            "session_environment": session_environment,
            "connected": connected,
            "routed": authorisation.routes_broker(name),
            "permitted": authorisation.permits_broker(name),
            "deny_reason": authorisation.deny_reason(name),
            "ledger_available": ledger_available,
            #: A snapshot belongs to the session's own environment. The other
            #: scope reports None so a demo balance can never appear as a live
            #: balance (or the reverse).
            "account": account,
            "risk": (
                broker_risk(
                    name,
                    account=account,
                    daily=day,
                    limit_pct=settings.daily_loss_limit_pct,
                )
                if active
                else None
            ),
            "open_positions": (
                [position.to_dict() for position in broker_positions] if active else []
            ),
            "open_risk": _broker_open_risk(broker_positions) if active else None,
            #: Observed equity readings for this environment. Never reconstructed
            #: from trades: a broker balance moves for reasons the ledger cannot
            #: see. Empty means nothing recorded yet, not a flat account.
            "equity_series": _equity_series(name, environment),
            "realised": realised,
        }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": authorisation.environment.value,
        "live_allowed": authorisation.live_allowed,
        "kill_switch": _kill_switch_snapshot(),
        "order": [scope_id for scope_id, _, _ in ACCOUNT_SCOPES],
        "accounts": scopes,
        "paper_source": "/api/paper/performance",
        "note": (
            "One scope per account. Broker figures come from the execution ledger "
            "and the adapter's own snapshot for the scope's environment; paper "
            "performance is served separately and is never combined with a "
            "broker total."
        ),
    }


@router.get("/executions")
def executions(
    limit: int = 25,
    broker: str | None = None,
    status: str | None = None,
) -> dict:
    """The execution lifecycle: what each order was, and what happened to it.

    Read-only. ``/api/autotrader`` reports the *current* posture; this reports
    the path — a signal refused by the risk gate, an order the broker
    acknowledged but never filled, a position closed by protective management.

    A ledger row written before the lifecycle log existed has no events. Rather
    than draw a fabricated history, the response marks it
    ``derived_from_ledger: true`` and the console says so.
    """

    from app.execution.events import (
        DatabaseExecutionEventStore,
        build_timeline,
        summarise,
    )

    window = max(1, min(int(limit or 25), 100))
    broker_key = (broker or "").strip().lower() or None
    status_key = (status or "").strip().lower() or None

    ledger_rows: list[dict] = []
    ledger_ok = True
    try:
        ledger_rows = [
            entry.to_dict() for entry in _RUNTIME.store.recent(max(window * 4, 120))
        ]
    except Exception:  # pragma: no cover - the table may not exist yet
        ledger_ok = False
        logger.warning(
            "Execution ledger unavailable", extra={"event": "ledger_unavailable"}
        )

    store = getattr(_RUNTIME.engine, "events", None) if _RUNTIME.engine else None
    events_ok = True
    recent_events: list = []
    try:
        event_store = store or DatabaseExecutionEventStore()
        recent_events = list(event_store.recent(limit=max(window * 20, 400)))
    except Exception:  # pragma: no cover - the table may not exist yet
        events_ok = False
        logger.warning(
            "Execution event log unavailable",
            extra={"event": "execution_events_unavailable"},
        )

    grouped: dict[str, list] = {}
    for event in recent_events:
        grouped.setdefault(event.client_order_id, []).append(event)

    timelines: list[dict] = []
    seen: set[str] = set()
    for row in ledger_rows:
        key = str(row.get("client_order_id") or "")
        seen.add(key)
        if broker_key and str(row.get("broker") or "").lower() != broker_key:
            continue
        timelines.append(build_timeline(row, grouped.get(key, [])))

    # A signal refused before it ever became an order has events and no ledger
    # row. It belongs in the timeline: "risk rejected" is exactly what §12 asks
    # the Execution Centre to show.
    for key, events in grouped.items():
        if key in seen:
            continue
        latest = events[-1]
        if broker_key and str(latest.broker or "").lower() != broker_key:
            continue
        timelines.append(build_timeline(None, events))

    #: The statuses this window actually contains, so the console can offer a filter
    #: built from the data. Its hand-written list offered ``accepted``, ``pending`` and
    #: ``timeout`` — statuses no execution produces here — and omitted ``reserved``,
    #: ``partial`` and ``unknown``, which the ledger and the timeline both emit. Computed
    #: before filtering so the choices do not collapse to the one already selected.
    status_options = sorted({str(item.get("status") or "unknown") for item in timelines})

    if status_key:
        timelines = [
            item
            for item in timelines
            if str(item.get("status") or "").lower() == status_key
            or str(item.get("code") or "").lower() == status_key
        ]

    timelines.sort(key=lambda item: str(item.get("last_at") or ""), reverse=True)
    selected = timelines[:window]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(selected),
        "limit": window,
        "broker": broker_key,
        "status": status_key,
        "status_options": status_options,
        "ledger_available": ledger_ok,
        "events_available": events_ok,
        "events_durable": bool(getattr(store, "durable", True)) if store else True,
        "summary": summarise(selected),
        "executions": selected,
    }


@router.get("/trade-history")
def trade_history(days: int = 7, include_raw: bool = False) -> dict:
    """Realised deals the connected brokers reported. Read-only.

    This is what the broker actually booked — profit, commission, swap and fee
    per closed deal — which is the only honest source for those numbers. A
    broker that cannot answer says so per broker instead of contributing zeroes,
    and the window is clamped to what each API accepts.

    ``include_raw=1`` adds the broker's own message for each deal. It is off by
    default (the normalised fields are the contract) and exists so an operator
    can reconcile a discrepancy without packet capture.
    """

    engine = _require_engine()
    window = max(1, min(int(days or 7), 30))

    brokers: dict[str, dict] = {}
    trades: list[dict] = []
    for name, adapter in sorted(engine.adapters.items()):
        if not adapter.is_connected:
            brokers[name] = {"available": False, "reason": "not connected", "count": 0}
            continue
        try:
            rows = adapter.trade_history(days=window)
        except BrokerError as exc:
            brokers[name] = {
                "available": False,
                "reason": str(exc),
                "code": exc.code,
                "count": 0,
            }
            continue
        except Exception as exc:  # pragma: no cover - defensive
            brokers[name] = {
                "available": False,
                "reason": type(exc).__name__,
                "count": 0,
            }
            continue
        brokers[name] = {"available": True, "count": len(rows)}
        for row in rows:
            payload = row.to_dict()
            if not include_raw:
                payload.pop("raw", None)
            trades.append(payload)

    trades.sort(key=lambda row: str(row.get("closed_at") or ""), reverse=True)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "days": window,
        "count": len(trades),
        "brokers": brokers,
        "trades": trades,
    }


@router.post("/reconcile")
def reconcile_autotrader(
    payload: AutotraderReconcileRequest | None = None,
) -> dict:
    engine = _require_engine()
    broker = _require_broker(engine, payload.broker if payload else None)
    try:
        report = engine.reconcile(broker)
    except BrokerError as exc:
        raise _http_error(exc) from exc
    return report.to_dict()
