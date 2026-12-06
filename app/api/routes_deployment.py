"""Deployment readiness API and the operator drills' read-only surface.

`GET /api/deployment/readiness` is the same report `scripts/preflight.py` prints, so
a systemd ``ExecStartPre`` and a browser tab cannot disagree about whether the
deployment is fit to run.

Nothing here is a control: there is no endpoint that changes an environment
variable, starts a broker, or marks the deployment "approved". A readiness report
that could be talked into passing would be worthless.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter

from app.config import settings
from app.deployment.preflight import report

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/deployment", tags=["deployment"])


@router.get("/readiness")
def readiness() -> dict[str, Any]:
    """Preflight checks: database, migrations, auth, credentials, engines, brokers."""

    payload = report()
    payload["deployment"] = {
        "engine_runner": settings.engine_runner,
        "process_isolation": settings.engine_runner == "process",
        "live_trading_locked": not settings.live_trading_permitted,
        "live_blocking_reasons": settings.live_blocking_reasons,
    }
    return payload


@router.get("/info")
def deployment_info() -> dict[str, Any]:
    """Non-secret facts about this build, for an operator or a status page."""

    return {
        "app": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
        "trading_mode": settings.trading_mode,
        "engine_runner": settings.engine_runner,
        "live_trading_enabled": bool(settings.live_trading_enabled),
        "api_auth_enabled": settings.api_auth_enabled,
        "docs_available": settings.docs_available,
        "database": settings.database_url.split("://", 1)[0],
        "note": (
            "No secret, host, credential or balance appears here. This endpoint is "
            "safe to scrape for uptime and version drift."
        ),
    }
