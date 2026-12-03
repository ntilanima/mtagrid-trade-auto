"""MtaaGrid Auto application entrypoint."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy import text

from app.api import (
    routes_ai,
    routes_autotrader,
    routes_market,
    routes_paper,
    routes_research,
)
from app.api.middleware import SafetyMiddleware
from app.config import settings
from app.db.bootstrap import prepare_database
from app.db.database import SessionLocal, engine
from app.market_data.service import MarketDataService
from app.observability import configure_logging
from app.safety import validate_safety

logger = logging.getLogger(__name__)

DASHBOARD_PATH = Path(__file__).resolve().parent.parent / "dashboard" / "index.html"


def create_app() -> FastAPI:
    configure_logging(settings.log_level, settings.log_json)
    safety = validate_safety(settings)
    quarantined = prepare_database(engine)
    if quarantined:
        logger.warning("Legacy tables quarantined: %s", ", ".join(quarantined))
    logger.info(
        "Starting %s %s in %s mode (live trading disabled)",
        settings.app_name,
        settings.app_version,
        settings.trading_mode,
    )

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Forex research, backtesting and paper-trading platform. "
            "No live order execution exists."
        ),
        docs_url="/docs",
        redoc_url=None,
    )
    application.add_middleware(SafetyMiddleware)

    application.include_router(routes_market.router)
    application.include_router(routes_research.router)
    application.include_router(routes_paper.router)
    application.include_router(routes_ai.router)
    application.include_router(routes_autotrader.router)

    @application.get("/health", tags=["system"])
    def health(request: Request) -> dict:
        database_status = "ok"
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - infrastructure failure
            database_status = f"error: {exc}"

        db = SessionLocal()
        try:
            provider = MarketDataService(db, settings).health()
        finally:
            db.close()
        return {
            "status": "ok" if database_status == "ok" else "degraded",
            "app": settings.app_name,
            "version": settings.app_version,
            "mode": settings.trading_mode,
            "live_trading_enabled": False,
            "execution_enabled": False,
            "database": database_status,
            "provider": provider,
            "safety": safety,
        }

    @application.get("/api", tags=["system"])
    def api_index() -> dict:
        return {
            "app": settings.app_name,
            "docs": "/docs",
            "dashboard": "/",
            "health": "/health",
            "endpoints": [
                "/api/meta",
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
            ],
            "execution": "NONE (research/paper only)",
        }

    @application.get("/", response_class=HTMLResponse, include_in_schema=False)
    def dashboard() -> str:
        return DASHBOARD_PATH.read_text(encoding="utf-8")

    @application.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        """The dashboard has no icon file; answer instead of logging a 404."""

        return Response(status_code=204)

    @application.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):  # pragma: no cover
        logger.exception("Unhandled error on %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal error. Check server logs (secrets are redacted)."},
        )

    return application


app = create_app()
