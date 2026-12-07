"""Runtime settings API.

Everything here is additive: the deployment (``.env``) remains the ceiling and
the execution gates are not in this schema at all. Writes are authenticated by
the global middleware, rate-limited like every other write, validated twice
(pydantic + cross-section rules) and audited before the response is returned.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from app.broker.errors import BrokerError
from app.config import settings
from app.execution.authorisation import ExecutionAuthorisation
from app.runtime_config.schema import SECTION_LABELS, SECTION_MODELS
from app.runtime_config.service import SettingsValidationError, runtime

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _actor(request: Request) -> str:
    """Who is acting. The deployment has one shared key, so this is coarse."""

    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


def _locked_posture() -> dict[str, Any]:
    """Deployment controls that the console may read but never write."""

    authorisation = ExecutionAuthorisation.from_settings(settings)
    return {
        "trading_mode": settings.trading_mode,
        "live_trading_enabled": bool(settings.live_trading_enabled),
        #: The AM-1 conjunction and the reasons it is not satisfied. Reported so
        #: the console can say *which* condition is missing instead of "locked".
        "live_trading_permitted": bool(settings.live_trading_permitted),
        "live_blocking_reasons": settings.live_blocking_reasons,
        "execution_enabled": False,
        "execution_layer_enabled": bool(settings.execution_layer_enabled),
        "execution_environment": settings.execution_environment,
        "live_acknowledgement_ok": authorisation.acknowledgement_ok,
        "live_allowed": authorisation.live_allowed,
        #: M0: the label is a control now. ``live_allowed`` says whether the
        #: deployment is authorised for real money; ``live_execution_allowed`` says
        #: whether an order could actually be sent right now (it also needs
        #: TRADING_MODE=live). A console must show the second, not the first.
        "trading_mode_allows_live": authorisation.trading_mode_allows_live,
        "live_execution_allowed": authorisation.live_execution_allowed,
        "paper_live_conflict_reasons": settings.paper_live_conflict_reasons,

        "mt5_simulated": bool(settings.mt5_simulated),
        "ctrader_execution_enabled": bool(settings.ctrader_execution_enabled),
        "ctrader_execution_simulated": bool(settings.ctrader_execution_simulated),
        "hybrid_dual_execution": bool(settings.hybrid_dual_execution),
        "broker_routing": settings.broker_routing,
        "hybrid_primary": settings.hybrid_primary,
        "api_auth_enabled": bool(settings.api_auth_enabled),
        "app_env": settings.app_env,
        "note": (
            "These values come from the deployment environment. They are displayed "
            "for verification and cannot be changed from the browser."
        ),
    }


def _broker_status() -> dict[str, Any]:
    """Credential presence and masking — never a secret value."""

    ctrader_configured = settings.ctrader_credentials_present
    account = settings.ctrader_account_id or ""
    return {
        "mt5": {
            "label": "MetaTrader 5",
            "simulated": bool(settings.mt5_simulated),
            "bridge_configured": bool(settings.mt5_bridge_url),
            "credentials_present": settings.mt5_credentials_present,
            "server_configured": bool(settings.mt5_server),
            "login_masked": _mask(settings.mt5_login),
            "environment": "demo" if settings.execution_environment == "demo" else "live",
            "credential_source": "deployment environment",
            "execution_enabled": bool(settings.execution_layer_enabled),
            "orders_permitted": ExecutionAuthorisation.from_settings(settings).permits_broker("mt5"),
            "note": (
                "On Ubuntu the native MetaTrader5 package cannot run. Keep MT5_SIMULATED=true, "
                "or point MT5_BRIDGE_URL at an external Windows/Wine bridge."
            ),
        },
        "ctrader": {
            "label": "cTrader Open API",
            "credentials_present": ctrader_configured,
            "client_id_present": bool(settings.ctrader_client_id),
            "refresh_token_present": bool(settings.ctrader_refresh_token.get_secret_value()),
            "account_masked": _mask(account),
            "environment": "demo" if settings.ctrader_is_demo else "live",
            "api_approved": bool(settings.ctrader_api_approved),
            "transport_enabled": bool(settings.ctrader_transport_enabled),
            "execution_enabled": bool(settings.ctrader_execution_enabled),
            "execution_simulated": bool(settings.ctrader_execution_simulated),
            "token_expires_at": (
                settings.ctrader_token_expires_at.isoformat()
                if settings.ctrader_token_expires_at
                else None
            ),
            "symbols_mapped": len(settings.ctrader_symbol_map),
            "orders_permitted": ExecutionAuthorisation.from_settings(settings).permits_broker("ctrader"),
            "credential_source": "deployment environment",
            "note": (
                "Tokens are held in the server environment and are never returned by the API. "
                "Rotate them in .env and restart; a market-data connection is not execution authorisation."
            ),
        },
    }


def _mask(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) <= 4:
        return "****"
    return f"****{text[-4:]}"


@router.get("")
def read_settings() -> dict[str, Any]:
    """The whole settings document, its metadata and the locked posture."""

    view = runtime.effective_view()
    return {
        **view,
        "locked": _locked_posture(),
        "brokers": _broker_status(),
    }


@router.get("/effective")
def effective_values() -> dict[str, Any]:
    """Values only, keyed by section (no metadata)."""

    return {"version": runtime.document().version, "values": runtime.snapshot()}


@router.put("/{section}")
def update_section(
    section: str,
    request: Request,
    payload: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    if section not in SECTION_MODELS:
        raise HTTPException(
            status_code=404,
            detail={"code": "UNKNOWN_SECTION", "message": f"unknown section {section!r}"},
        )
    try:
        result = runtime.update_section(
            section, payload, actor=_actor(request), source="api"
        )
    except SettingsValidationError as exc:
        runtime.store.record(
            setting=section,
            old_value=None,
            new_value=payload,
            actor=_actor(request),
            source="api",
            validation="rejected",
            detail=str(exc)[:200],
        )
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc), "errors": exc.errors},
        ) from exc
    logger.info(
        "Runtime settings updated",
        extra={"event": "settings_updated", "path": section},
    )
    return {
        **result,
        "version": runtime.document().version,
        "pending": {
            "restart": sorted(runtime.pending_restart),
            "reconnect": sorted(runtime.pending_reconnect),
        },
    }


@router.post("/{section}/reset")
def reset_section(section: str, request: Request) -> dict[str, Any]:
    if section not in SECTION_MODELS:
        raise HTTPException(
            status_code=404,
            detail={"code": "UNKNOWN_SECTION", "message": f"unknown section {section!r}"},
        )
    result = runtime.reset_section(section, actor=_actor(request), source="api")
    logger.info(
        "Runtime settings reset",
        extra={"event": "settings_reset", "path": section},
    )
    return {
        **result,
        "pending": {
            "restart": sorted(runtime.pending_restart),
            "reconnect": sorted(runtime.pending_reconnect),
        },
    }


@router.get("/audit")
def list_audit(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    """Append-only change history, already redacted."""

    return {"count": runtime.store.audit_count(), "entries": runtime.store.recent_audit(limit)}


@router.post("/notifications/test")
def test_notification(request: Request) -> dict[str, Any]:
    """Send one monitoring message. It cannot place, close or resize anything."""

    from app.observability.notifications import get_notifier

    notifier = get_notifier()
    delivered = notifier.send(
        "notification_test",
        "Settings test message: notifications are configured correctly.",
        source="settings-console",
    )
    return {
        "enabled": notifier.enabled,
        "delivered": bool(delivered),
        "channel": notifier.status()["channel"],
        "actor": _actor(request),
        "note": (
            "No trading action was taken. A disabled channel is a valid state; "
            "configure TELEGRAM_BOT_TOKEN/CHAT_ID in the deployment to enable it."
        ),
        "sent": notifier.sent,
        "failures": notifier.failures,
        "suppressed": notifier.suppressed,
    }


@router.post("/brokers/{broker}/test")
def test_broker(broker: str, request: Request) -> dict[str, Any]:
    """Connect, read the account, disconnect. **No order is ever sent.**"""

    name = broker.strip().lower()
    if name not in ("mt5", "ctrader"):
        raise HTTPException(
            status_code=404,
            detail={"code": "UNKNOWN_BROKER", "message": f"unknown broker {broker!r}"},
        )

    try:
        #: A connection test is still a session, and a session belongs to a
        #: registered account (Article 2.6): the environment does not supply the
        #: account this test authenticates as.
        from app.execution import account_sessions

        session = account_sessions.resolve(name, config=settings)
        adapter = account_sessions.build_adapter(session, config=settings)
        identity = session.describe()
    except BrokerError as exc:
        return {
            "broker": name,
            "connected": False,
            "code": exc.code,
            "message": str(exc),
            "actor": _actor(request),
            "orders_sent": 0,
        }

    try:
        account = adapter.connect()
    except BrokerError as exc:
        return {
            "broker": name,
            "connected": False,
            "code": exc.code,
            "message": str(exc),
            "actor": _actor(request),
            "orders_sent": 0,
        }
    finally:
        try:
            adapter.disconnect()
        except Exception:  # pragma: no cover - teardown is best effort
            logger.warning(
                "Broker test disconnect failed",
                extra={"event": "broker_test_disconnect_failed", "broker": name},
            )

    public = account.to_public_dict()
    logger.info(
        "Broker connection tested",
        extra={"event": "broker_tested", "broker": name, "mode": public.get("environment")},
    )
    return {
        "broker": name,
        "connected": True,
        "environment": public.get("environment"),
        "is_demo": public.get("is_demo"),
        "account": public.get("account"),
        "currency": public.get("currency"),
        "balance": public.get("balance"),
        "equity": public.get("equity"),
        #: Which registered account this test authenticated as, so the answer can
        #: be matched to a row in the Account registry.
        "registered_account": identity,
        "simulated": bool(
            settings.mt5_simulated if name == "mt5" else settings.ctrader_execution_simulated
        ),
        "orders_permitted": ExecutionAuthorisation.from_settings(settings).permits_broker(name),
        "orders_sent": 0,
        "actor": _actor(request),
        "note": (
            "A successful connection is not execution authorisation, and no order was sent."
        ),
    }


@router.get("/sections")
def list_sections() -> dict[str, Any]:
    """Section keys and labels, for clients that only need the index."""

    return {"sections": [{"key": key, "label": label} for key, label in SECTION_LABELS.items()]}
