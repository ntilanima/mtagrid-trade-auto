"""Deployment readiness API and the operator drills' read-only surface.

`GET /api/deployment/readiness` is the same report `scripts/preflight.py` prints, so
a systemd ``ExecStartPre`` and a browser tab cannot disagree about whether the
deployment is fit to run.

**One control lives here, and only one**: ``POST /api/deployment/mt5-transport``
changes the deployment-wide MT5 bridge URL and token. It is admin-only, it writes
the environment file through the same atomic, backed-up writer the CLI uses, it
never changes a live-trading permission, and it answers ``restart_required: true``
because a process setting cannot change underneath itself. A readiness report that
could be talked into passing would be worthless; a transport change that lied
about taking effect would be worse.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.config import settings
from app.deployment import env_secrets, mt5_transport
from app.deployment.mt5_transport import SIMULATED_KEY, TOKEN_KEY, URL_KEY
from app.deployment.preflight import report
from app.runtime_config.store import SettingsStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/deployment", tags=["deployment"])


class TransportRequest(BaseModel):
    """What an admin is asking for. ``apply`` defaults to **false** (a check)."""

    url: str = ""
    token: str = Field(default="", repr=False)
    clear: bool = False
    apply: bool = False


def _user(request: Request) -> dict[str, Any]:
    return getattr(request.state, "user", None) or {}


def _require_admin(request: Request) -> str:
    """Changing where every MT5 session connects is an admin action.

    The API key counts as admin (it is machine authority by design). A user token
    must carry the ``admin`` role; ``operator`` may change settings but not the
    transport, because this decides the endpoint every order is sent to.
    """

    if not settings.auth_required:
        return "local-operator"
    user = _user(request)
    if str(user.get("role") or "") != "admin":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "ADMIN_REQUIRED",
                "message": "changing the MT5 transport requires the admin role",
            },
        )
    return str(user.get("id") or "admin")


def _audit(actor: str, *, plan: dict[str, Any], applied: bool) -> None:
    """Record the attempt — including a refused one — without the token."""

    try:
        SettingsStore().record(
            setting="deployment:mt5-transport",
            old_value=plan.get("previous"),
            new_value={**plan.get("next", {}), "changes": plan.get("changes", {})},
            actor=actor,
            source="deployment-api",
            validation="ok" if plan.get("ok") else "refused",
            detail=(
                "; ".join(plan.get("blockers") or [])
                or ("applied; restart required" if applied else "checked")
            ),
        )
    except Exception:  # noqa: BLE001 - an audit outage must not fake a success
        logger.warning(
            "MT5 transport change could not be audited",
            extra={"event": "mt5_transport_audit_failed"},
        )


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


@router.get("/mt5-transport")
def mt5_transport_posture(request: Request) -> dict[str, Any]:
    """What is *in effect*, what the file *would* apply, and whether they differ.

    The distinction is the point: this is a process setting, so "the file says X"
    and "the running process uses Y" can both be true. ``restart_pending`` is that
    gap, and it is the only honest way to describe a change that has been written
    but not loaded.

    No token is returned: only a 12-character fingerprint, which is enough for an
    operator to tell two secrets apart and useless to anyone who wants one.
    """

    path = mt5_transport.env_path_for(settings)
    writable, why = mt5_transport.check_writable(path)
    effective_url = (settings.mt5_bridge_url or "").strip()
    effective_token = settings.mt5_bridge_token.get_secret_value().strip()
    values = mt5_transport.read_values(path)
    file_url = values.get(mt5_transport.URL_KEY, effective_url).strip()
    file_token = values.get(mt5_transport.TOKEN_KEY, "").strip() or effective_token
    file_simulated = (
        values.get(mt5_transport.SIMULATED_KEY, str(settings.mt5_simulated))
        .strip()
        .lower()
        == "true"
    )
    restart_pending = (
        file_url != effective_url
        or mt5_transport.fingerprint(file_token)
        != mt5_transport.fingerprint(effective_token)
        or file_simulated != bool(settings.mt5_simulated)
    )
    return {
        "transport": "configured" if effective_url else "unconfigured",
        "effective": {
            "url": effective_url,
            "token_fingerprint": mt5_transport.fingerprint(effective_token),
            "simulated": bool(settings.mt5_simulated),
        },
        "file": {
            "url": file_url,
            "token_fingerprint": mt5_transport.fingerprint(file_token),
            "simulated": file_simulated,
        },
        "restart_pending": restart_pending,
        "applies_to": "deployment-wide: every MT5 session and every MT5 engine",
        "env_file": str(path),
        "writable": writable,
        "writable_detail": why,
        "url": effective_url,
        "token_fingerprint": mt5_transport.fingerprint(effective_token),
        "token_present": bool(effective_token),
        "simulated": bool(settings.mt5_simulated),
        "mt5_enabled": bool(settings.mt5_enabled),
        "changeable_here": bool(writable),
        "requires_role": "admin",
        "restart_required_after_change": True,
        "note": (
            "This is a process setting: a change is written to the environment "
            "file, the response says restart_required, and nothing takes effect "
            "until the process restarts. A read-only container cannot rewrite its "
            "own environment — use scripts/declare_live_transport.py on the host."
        ),
    }


@router.post("/mt5-transport")
def change_mt5_transport(payload: TransportRequest, request: Request) -> dict[str, Any]:
    """Check, or apply, a change to the deployment-wide MT5 transport.

    A **check** is the default: it validates, shows the exact redacted change and
    the backup that would be taken, and writes nothing. ``apply: true`` performs
    it. Either way the answer carries ``restart_required``.
    """

    actor = _require_admin(request)
    change = mt5_transport.TransportChange(
        url=payload.url, token=payload.token, clear=payload.clear
    )
    if not payload.apply:
        plan = mt5_transport.preview(change, settings=settings)
        _audit(actor, plan=plan, applied=False)
        return {**plan, "applied": False}

    try:
        plan = mt5_transport.apply(change, settings=settings)
    except mt5_transport.TransportRefused as exc:
        _audit(actor, plan=exc.plan, applied=False)
        raise HTTPException(
            status_code=409,
            detail={
                "code": exc.code,
                "message": str(exc),
                "blockers": exc.plan.get("blockers", []),
                "plan": exc.plan,
            },
        ) from exc
    _audit(actor, plan=plan, applied=True)
    logger.warning(
        "MT5 transport changed; restart required",
        extra={
            "event": "mt5_transport_changed",
            "actor": actor,
            "url": plan["next"]["url"],
            "token_fingerprint": plan["next"]["token_fingerprint"],
            "backup": plan.get("backup", ""),
        },
    )
    #: The admin's phone gets the same fact the log gets, without the token.
    try:
        from app.observability.notifications import notify_async

        notify_async(
            "mt5_transport_changed",
            f"MT5 bridge transport changed by {actor}; restart required",
            url=plan["next"]["url"],
            token_fingerprint=plan["next"]["token_fingerprint"],
            backup=plan.get("backup", ""),
        )
    except Exception:  # noqa: BLE001 - the write already happened
        pass
    return plan


class SecretsRequest(BaseModel):
    """One or more secrets to change. ``apply`` defaults to **false** (a check)."""

    changes: dict[str, str] = Field(default_factory=dict)
    apply: bool = False


@router.get("/secrets")
def deployment_secrets() -> dict[str, Any]:
    """The editable secret set: presence and fingerprint, never a value."""

    return env_secrets.posture(settings_obj=settings)


@router.post("/secrets")
def change_deployment_secrets(payload: SecretsRequest, request: Request) -> dict[str, Any]:
    """Check, or apply, an admin rotation of the deployment's infrastructure secrets.

    This is the one place a browser may write to the environment file, and it is
    deliberately narrow: the keys that decide whether live money can move are
    refused by name (``app/deployment/env_secrets.PROTECTED``), and so are the
    bootstrap roots that would let a session mint its own authority. A check is
    the default; ``apply: true`` writes, and either answer says
    ``restart_required`` because a process setting cannot change underneath itself.
    """

    actor = _require_admin(request)
    changes = [
        env_secrets.SecretChange(key=key, value=value)
        for key, value in (payload.changes or {}).items()
    ]
    if not payload.apply:
        plan = env_secrets.preview(changes, settings_obj=settings)
        _audit_secrets(actor, plan=plan, applied=False)
        return {**plan, "applied": False}

    try:
        plan = env_secrets.apply(changes, settings_obj=settings)
    except env_secrets.SecretRefused as exc:
        _audit_secrets(actor, plan=exc.plan, applied=False)
        raise HTTPException(
            status_code=409,
            detail={
                "code": exc.code,
                "message": str(exc),
                "blockers": exc.plan.get("blockers", []),
                "plan": exc.plan,
            },
        ) from exc
    _audit_secrets(actor, plan=plan, applied=True)
    #: Keys and fingerprints only. The value an admin just typed is not echoed
    #: back through the notification channel it may have just configured.
    logger.warning(
        "Deployment secrets changed; restart required",
        extra={
            "event": "deployment_secret_changed",
            "actor": actor,
            "keys": sorted(plan.get("changes", {})),
            "backup": plan.get("backup", ""),
        },
    )
    try:
        from app.observability.notifications import notify_async

        notify_async(
            "deployment_secret_changed",
            f"deployment secrets changed by {actor}: "
            f"{', '.join(sorted(plan.get('changes', {}))) or 'nothing changed'}"
            "; restart required",
            keys=",".join(sorted(plan.get("changes", {})))[:200],
            backup=plan.get("backup", ""),
        )
    except Exception:  # noqa: BLE001 - the write already happened
        pass
    return plan


def _audit_secrets(actor: str, *, plan: dict[str, Any], applied: bool) -> None:
    """Record the attempt — including a refused one — without a value."""

    try:
        SettingsStore().record(
            setting="deployment:secrets",
            old_value={
                key: row.get("previous_fingerprint")
                for key, row in (plan.get("changes") or {}).items()
            },
            new_value={
                key: row.get("next_fingerprint")
                for key, row in (plan.get("changes") or {}).items()
            },
            actor=actor,
            source="deployment-api",
            validation="ok" if plan.get("ok") else "refused",
            detail=(
                "; ".join(plan.get("blockers") or [])
                or ("applied; restart required" if applied else "checked")
            ),
        )
    except Exception:  # noqa: BLE001 - an audit outage must not fake a success
        logger.warning(
            "Deployment secret change could not be audited",
            extra={"event": "deployment_secret_audit_failed"},
        )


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
