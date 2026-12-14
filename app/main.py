"""MtaaGrid Auto application entrypoint."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api import (
    routes_accounts,
    routes_ai,
    routes_auth,
    routes_autonomous,
    routes_autotrader,
    routes_command_centre,
    routes_config_registry,
    routes_connections,
    routes_ctrader,
    routes_ctrader_oauth,
    routes_deployment,
    routes_engines,
    routes_live,
    routes_live_ws,
    routes_market,
    routes_mt5,
    routes_operations,
    routes_operations_ws,
    routes_paper,
    routes_quotes,
    routes_research,
    routes_risk,
    routes_settings,
    routes_strategies,
    routes_system,
    routes_telegram,
)
from app.api.middleware import SafetyMiddleware
from app.autonomous.service import autonomous_service
from app.config import settings
from app.db.bootstrap import prepare_database
from app.db.database import engine
from app.market_data.service import MarketDataService
from app.observability import configure_logging, metrics
from app.observability.notifications import notify
from app.safety import validate_safety
from app.security import install_security_middleware

logger = logging.getLogger(__name__)

DASHBOARD_PATH = Path(__file__).resolve().parent.parent / "dashboard" / "index.html"
#: Built operator console (Vite). Served at /app; the legacy dashboard stays at /
#: so a deployment without a Node build still has a working UI.
CONSOLE_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


def create_app() -> FastAPI:
    configure_logging(settings.log_level, settings.log_json)
    safety = validate_safety(settings)
    quarantined = prepare_database(engine)
    #: A stored strategy key the registry does not know cannot build a strategy;
    #: the known placeholder is rewritten here, on every boot, idempotently.
    from app.db.bootstrap import normalise_strategy_keys

    for table in normalise_strategy_keys(engine):
        logger.warning("Normalised legacy strategy keys in %s", table)
    if quarantined:
        logger.warning("Legacy tables quarantined: %s", ", ".join(quarantined))

    #: Paper ledgers become proper accounts **in place**: an existing sandbox with
    #: history is adopted into the registry rather than duplicated or emptied, and
    #: every ledger gets its INITIAL_CAPITAL evidence once.  Idempotent.
    try:
        from app.db.database import SessionLocal
        from app.paper.wallet import migrate_paper_ledgers

        with SessionLocal() as session:
            migration = migrate_paper_ledgers(session, settings)
        if migration["initial_capital_written"] or migration["adopted_account_ids"]:
            logger.warning(
                "Paper ledgers prepared: %s opening entries, adopted %s",
                migration["initial_capital_written"],
                ", ".join(migration["adopted_account_ids"]) or "none",
            )
    except Exception as exc:  # noqa: BLE001 - a migration failure must not stop boot
        logger.error(
            "Paper ledger migration failed: %s",
            exc,
            extra={"event": "paper_ledger_migration_failed"},
        )

    # Load persisted runtime settings and push them onto the live configuration.
    # A failure here falls back to the deployment values rather than stopping the
    # app: an unreadable settings row must not take trading controls offline.
    try:
        from app.runtime_config.service import runtime

        document = runtime.load()
        logger.info(
            "Runtime settings loaded (version %s)",
            document.version,
            extra={"event": "settings_loaded", "count": document.version},
        )
    except Exception as exc:  # pragma: no cover - schema not ready on first boot
        logger.error(
            "Runtime settings could not be loaded; deployment defaults are in force",
            extra={"event": "settings_load_failed", "reason": type(exc).__name__},
        )
    # A Telegram token stored from the console must be live before the first
    # notification or account verification. A failure here falls back to the
    # deployment values rather than stopping the app.
    try:
        from app.telegram.settings import telegram_settings

        telegram_settings.apply()
        logger.info(
            "Telegram settings applied",
            extra={"event": "telegram_settings_applied"},
        )
    except Exception as exc:  # pragma: no cover - schema not ready on first boot
        logger.error(
            "Telegram settings could not be applied; deployment values are in force",
            extra={"event": "telegram_settings_failed", "reason": type(exc).__name__},
        )
    #: SEC-4 / M0: report the posture that is actually in force. This line used to
    #: say "(live trading disabled)" unconditionally, which was false on a
    #: deployment that carried LIVE_TRADING_ENABLED=true — the log contradicted the
    #: configuration and an operator reading only the log would have believed the
    #: safer of the two statements.
    from app.execution.authorisation import ExecutionAuthorisation

    posture = ExecutionAuthorisation.from_settings(settings)
    logger.info(
        "Starting %s %s in %s mode; live=%s, execution_environment=%s, "
        "live_order_possible=%s",
        settings.app_name,
        settings.app_version,
        settings.trading_mode,
        "AUTHORISED" if posture.live_allowed else "not authorised",
        posture.environment.value,
        posture.live_execution_allowed,
        extra={
            "event": "startup",
            "mode": settings.trading_mode,
            "live_allowed": posture.live_allowed,
            "live_execution_allowed": posture.live_execution_allowed,
            "execution_environment": posture.environment.value,
        },
    )
    if posture.live_allowed and not posture.trading_mode_allows_live:
        # Boot validation refuses this combination; if a caller ever bypasses it,
        # the contradiction must still be loud rather than a single quiet word.
        logger.error(
            "Live is authorised but TRADING_MODE is %r: live orders will be refused",
            settings.trading_mode,
            extra={
                "event": "trading_mode_live_contradiction",
                "mode": settings.trading_mode,
            },
        )

    if not settings.auth_required:
        logger.warning(
            "API authentication is disabled; this is only acceptable on a local "
            "development workstation",
            extra={"event": "auth_disabled", "reason": settings.app_env},
        )

    @asynccontextmanager
    async def lifespan(_application: FastAPI):
        notify(
            "bot_started",
            "MtaaGrid Auto started.",
            mode=settings.trading_mode,
            environment=settings.app_env,
            live_trading="disabled",
        )
        metrics.increment("startups")
        #: M2/P1-2: the hash-linked trail is durable, so a restart can recompute it.
        #: A broken chain is loud but not fatal: trading policy belongs to the executor,
        #: which refuses new entries while the trail is unavailable.
        try:
            from app.observability.chain import audit_chain

            verification = audit_chain.verify()
            if verification.ok:
                logger.info(
                    "Audit chain verified after restart",
                    extra={
                        "event": "audit_chain_verified",
                        "length": verification.length,
                    },
                )
            else:
                logger.error(
                    "Audit chain failed verification after restart",
                    extra={
                        "event": "audit_chain_broken",
                        "broken_seq": verification.broken_seq,
                        "reason": verification.reason,
                    },
                )
        except Exception as exc:  # noqa: BLE001 - a missing table is reported, not fatal
            logger.error(
                "Audit chain could not be verified after restart",
                extra={
                    "event": "audit_chain_verify_failed",
                    "reason": type(exc).__name__,
                },
            )
        # The autotrade loop is off unless explicitly enabled, and it re-checks
        # readiness every tick: enabling it never bypasses the kill switch, the
        # opt-in or the risk gate.
        # M4: recover engines left running by a previous process.  They are
        # marked stopped -- a restart never silently re-arms trading.
        from app.engines.supervisor import supervisor as engine_supervisor
        from app.execution.scheduler import scheduler as autotrade_scheduler

        #: The autonomous service owns the decision to re-arm an enabled account
        #: after recovery.  Bind it to this process's supervisor.
        autonomous_service.bind_supervisor(engine_supervisor)

        recovered = engine_supervisor.service.recover()
        if recovered:
            logger.warning(
                "Engines left running by a previous process were closed: %s",
                ", ".join(recovered),
                extra={"event": "engines_recovered", "count": len(recovered)},
            )
        #: The session is process-local. When automation is enabled, a restart
        #: must not leave the loop idle until someone presses Connect.
        from app.execution.autoconnect import connect_registered_accounts

        autoconnect = connect_registered_accounts(settings)
        if autoconnect["attempted"] and not autoconnect["connected"]:
            logger.warning(
                "Automation is enabled but no broker session could be opened at "
                "startup; the scheduler will report NOT_READY until one is",
                extra={
                    "event": "autotrade_autoconnect_unavailable",
                    "problems": len(autoconnect["problems"]),
                },
            )
        await autotrade_scheduler.start()
        await autonomous_service.start()
        try:
            yield
        finally:
            await autonomous_service.stop()
            engine_supervisor.shutdown()
            await autotrade_scheduler.stop()
            notify(
                "bot_stopped",
                "MtaaGrid Auto is shutting down.",
                mode=settings.trading_mode,
            )
            metrics.increment("shutdowns")
            logger.info("Stopping %s", settings.app_name, extra={"event": "shutdown"})

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Forex research, backtesting and paper-trading platform. "
            "No live order execution exists."
        ),
        docs_url="/docs" if settings.docs_available else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_available else None,
        lifespan=lifespan,
    )
    # Order matters: the security stack is installed first so the safety
    # middleware runs inside it (every request is authenticated, rate limited
    # and correlated before it reaches the safety check).
    install_security_middleware(application, settings)
    application.add_middleware(SafetyMiddleware)

    # Read-only static assets: the dashboard and the vendored chart library.
    # Mounted before the routers so /static never shadows an API path.
    application.mount(
        "/static", StaticFiles(directory=DASHBOARD_PATH.parent), name="static"
    )

    # The React operator console, when it has been built.  A missing build is
    # not an error: "/" then serves the legacy dashboard and /app explains how
    # to build the console.
    console_ready = (CONSOLE_DIST / "index.html").is_file()
    if console_ready:
        logger.info(
            "Operator console available at /app/ (legacy dashboard at /dashboard)",
            extra={"event": "console_available", "path": "/app"},
        )
    else:
        logger.warning(
            "Operator console bundle not found; / serves the legacy dashboard. "
            "Build it with: cd frontend && npm ci && npm run build",
            extra={"event": "console_not_built"},
        )
    if console_ready:
        application.mount(
            "/app", StaticFiles(directory=CONSOLE_DIST, html=True), name="console"
        )
    else:

        @application.get("/app", response_class=HTMLResponse, include_in_schema=False)
        def console_not_built() -> str:
            return (
                "<html><body style='font-family:system-ui;background:#090A0F;color:#e5e7eb;"
                "padding:40px;max-width:640px;margin:auto'>"
                "<h1 style='font-size:18px'>Operator console not built</h1>"
                "<p>Run <code style='background:#161a24;padding:2px 6px;border-radius:4px'>"
                "cd frontend &amp;&amp; npm ci &amp;&amp; npm run build</code> and restart the API."
                "</p><p>The legacy dashboard is still available at <a style='color:#a78bfa' "
                "href='/'>/</a>.</p>"
                "<p style='color:#9ca3af;font-size:13px'>Nothing on this page can enable live "
                "trading; the server enforces every restriction.</p></body></html>"
            )

    application.include_router(routes_system.router)
    application.include_router(routes_settings.router)
    application.include_router(routes_telegram.router)
    application.include_router(routes_accounts.router)
    application.include_router(routes_auth.router)
    application.include_router(routes_connections.router)
    application.include_router(routes_config_registry.router)
    application.include_router(routes_market.router)
    application.include_router(routes_quotes.router)
    application.include_router(routes_research.router)
    application.include_router(routes_strategies.router)
    application.include_router(routes_paper.router)
    application.include_router(routes_ai.router)
    application.include_router(routes_autotrader.router)
    application.include_router(routes_autonomous.router)
    application.include_router(routes_ctrader.router)
    application.include_router(routes_ctrader_oauth.router)
    application.include_router(routes_engines.router)
    application.include_router(routes_risk.router)
    application.include_router(routes_command_centre.router)
    application.include_router(routes_operations.router)
    application.include_router(routes_operations_ws.router)
    application.include_router(routes_live.router)
    application.include_router(routes_live_ws.router)
    application.include_router(routes_mt5.router)
    application.include_router(routes_deployment.router)

    @application.get("/livez", tags=["system"])
    def liveness() -> dict:
        """Liveness probe: the process is running and can answer."""

        return {"status": "ok", "time": datetime.now(UTC).isoformat()}

    @application.get("/healthz", tags=["system"], include_in_schema=False)
    def liveness_alias() -> dict:
        """Alias used by container orchestrators; same body as /livez."""

        return {"status": "ok", "time": datetime.now(UTC).isoformat()}

    @application.get("/health", tags=["system"])
    def health(request: Request) -> dict:
        database_status = "ok"
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - infrastructure failure
            database_status = f"error: {type(exc).__name__}"

        db = SessionLocal()
        try:
            try:
                provider = MarketDataService(db, settings).health()
            except Exception as exc:  # noqa: BLE001 - report, never 500 the probe
                # A real-provider refusal (missing approval/credentials/transport)
                # is reported here rather than crashing the health probe.  There is
                # no synthetic fallback any more, so this is the honest signal.
                provider = {
                    "healthy": False,
                    "simulated": False,
                    "verified": False,
                    "configured_provider": settings.market_data_provider,
                    "detail": (
                        "market data provider unavailable: "
                        f"{type(exc).__name__}: {str(exc)[:200]}"
                    ),
                }
        finally:
            db.close()
        return {
            "status": "ok" if database_status == "ok" else "degraded",
            "app": settings.app_name,
            "version": settings.app_version,
            "mode": settings.trading_mode,
            "environment": settings.app_env,
            #: Report what the deployment actually holds. These were literals, so
            #: a live deployment's probe contradicted /api/status and the log.
            "live_trading_enabled": bool(safety["live_trading_enabled"]),
            "execution_enabled": bool(safety["execution_enabled"]),
            "database": database_status,
            "provider": provider,
            "safety": safety,
            "auth_required": settings.auth_required,
            "metrics": metrics.snapshot()["counters"],
            "checked_at": datetime.now(UTC).isoformat(),
        }

    @application.get("/api", tags=["system"])
    def api_index() -> dict:
        return {
            "app": settings.app_name,
            "docs": "/docs" if settings.docs_available else None,
            "console": "/app",
            "dashboard": "/dashboard",
            "legacy_root": True,
            "health": "/health",
            "ready": "/ready",
            "status": "/api/status",
            "metrics": "/metrics",
            "endpoints": [
                "/api/meta",
                "/api/status",
                "/api/settings",
                "/api/candles",
                "/api/market-data/sync",
                "/api/market-data/quality",
                "/api/analysis/indicators",
                "/api/analysis/scan",
                "/api/signals",
                "/api/backtests",
                "/api/backtests/sweep",
                "/api/backtests/walk-forward",
                "/api/paper/account",
                "/api/paper/tick",
                "/api/reports/performance",
                "/api/ai/explain",
                "/api/autotrader",
                "/api/accounts",
                "/api/accounts/options",
                "/api/accounts/engines",
                "/api/broker-connections",
                "/api/config/sections",
                "/api/config/{scope_type}/{scope_id}/{section}",
            ],
            "execution": (
                "AVAILABLE (gated)"
                if safety["order_placement_available"]
                else "NONE (research/paper only)"
            ),
            "auth_required": settings.auth_required,
        }

    @application.get("/", include_in_schema=False)
    def root() -> Response:
        """The front door: the operator console when built, else the dashboard."""

        if console_ready:
            # 307 keeps the method and lets /app/ own its own relative assets.
            return RedirectResponse(url="/app/", status_code=307)
        return HTMLResponse(DASHBOARD_PATH.read_text(encoding="utf-8"))

    @application.get("/console", include_in_schema=False)
    def console_alias() -> Response:
        """Friendly alias: /console -> the operator console (or /app's build note)."""

        return RedirectResponse(url="/app/", status_code=307)

    @application.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
    def legacy_dashboard() -> str:
        """The original single-file dashboard, always available."""

        return DASHBOARD_PATH.read_text(encoding="utf-8")

    @application.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        """The dashboard has no icon file; answer instead of logging a 404."""

        return Response(status_code=204)

    @application.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):  # pragma: no cover
        logger.exception(
            "Unhandled error on %s",
            request.url.path,
            extra={"event": "system_exception", "path": request.url.path},
        )
        notify(
            "system_exception",
            "An unhandled error occurred; details are in the server log.",
            path=request.url.path,
        )
        metrics.increment("unhandled_errors")
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Internal error. Check server logs (secrets are redacted).",
                "code": "INTERNAL_ERROR",
            },
        )

    return application


app = create_app()
