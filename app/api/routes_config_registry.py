"""Scoped configuration API.

Reads return effective values **and** the layer that supplied each field, so an
operator can see why a value is what it is.  Writes are validated against the
resolved document, versioned, and reversible.

``global`` writes are delegated to ``/api/settings``: the runtime settings
service remains the single source of truth for deployment-wide configuration.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from app.config_registry import (
    ConfigurationError,
    ConfigurationValidationError,
    RevisionNotFound,
    ScopeNotFound,
    registry,
)
from app.runtime_config.schema import SECTION_LABELS, SECTION_MODELS, field_metadata

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/config", tags=["configuration"])


def _actor(request: Request) -> str:
    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


def _http(exc: ConfigurationError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": str(exc), "errors": exc.errors},
    )


@router.get("/sections")
def list_sections() -> dict:
    return {
        "sections": [
            {
                "key": key,
                "label": label,
                "fields": [row["name"] for row in field_metadata(key)],
            }
            for key, label in SECTION_LABELS.items()
        ],
        "scopes": ["global", "broker", "account", "engine", "strategy"],
        "precedence": "global -> broker -> account -> engine -> strategy",
        "note": (
            "The global layer is the runtime settings document; edit it on the "
            "General/Risk/Strategy tabs or via PUT /api/settings/{section}."
        ),
    }


@router.get("/accounts/{account_id}/effective")
def account_effective(account_id: str) -> dict:
    """Every section resolved for one account, with provenance."""

    try:
        return registry.resolve_account_all(account_id)
    except ConfigurationError as exc:
        raise _http(exc) from exc


@router.get("/{scope_type}/{scope_id}/{section}")
def read_scope_section(scope_type: str, scope_id: str, section: str) -> dict:
    try:
        return registry.resolve(scope_type, scope_id, section)
    except ConfigurationError as exc:
        raise _http(exc) from exc


@router.put("/{scope_type}/{scope_id}/{section}")
def write_scope_section(
    scope_type: str,
    scope_id: str,
    section: str,
    request: Request,
    payload: dict[str, Any] = Body(...),
) -> dict:
    try:
        result = registry.update(
            scope_type, scope_id, section, payload, actor=_actor(request)
        )
    except ConfigurationValidationError as exc:
        logger.info(
            "Scoped configuration rejected",
            extra={"event": "configuration_rejected", "section": section, "code": exc.code},
        )
        raise _http(exc) from exc
    except ConfigurationError as exc:
        raise _http(exc) from exc
    logger.info(
        "Scoped configuration written",
        extra={
            "event": "configuration_written",
            "scope": f"{scope_type}:{scope_id}",
            "section": section,
        },
    )
    return result


@router.post("/{scope_type}/{scope_id}/{section}/preview")
def preview_scope_section(
    scope_type: str,
    scope_id: str,
    section: str,
    payload: dict[str, Any] = Body(...),
) -> dict:
    try:
        return registry.preview(scope_type, scope_id, section, payload)
    except ConfigurationError as exc:
        raise _http(exc) from exc


@router.post("/{scope_type}/{scope_id}/{section}/reset")
def reset_scope_section(
    scope_type: str, scope_id: str, section: str, request: Request
) -> dict:
    try:
        return registry.reset(scope_type, scope_id, section, actor=_actor(request))
    except ConfigurationError as exc:
        raise _http(exc) from exc


@router.get("/{scope_type}/{scope_id}/{section}/revisions")
def list_revisions(
    scope_type: str,
    scope_id: str,
    section: str,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict:
    try:
        return registry.revisions(scope_type, scope_id, section, limit=limit)
    except ConfigurationError as exc:
        raise _http(exc) from exc


@router.post("/{scope_type}/{scope_id}/{section}/rollback/{revision_id}")
def rollback_revision(
    scope_type: str,
    scope_id: str,
    section: str,
    revision_id: int,
    request: Request,
) -> dict:
    try:
        result = registry.rollback(revision_id, actor=_actor(request))
    except RevisionNotFound as exc:
        raise _http(exc) from exc
    except ConfigurationError as exc:
        raise _http(exc) from exc
    if (
        result.get("scope", {}).get("type") != scope_type
        or result.get("section") != section
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "REVISION_SCOPE_MISMATCH",
                "message": "that revision belongs to a different scope or section",
            },
        )
    #: A rollback writes a new revision; it rewrites nothing. The admin hears it
    #: because a silent revert of a risk or routing value is exactly the change
    #: nobody expects to find by reading the audit log later.
    try:
        from app.observability.notifications import notify_async

        notify_async(
            "config_rollback",
            f"{section} rolled back to revision {revision_id} by {_actor(request)}",
            scope=f"{scope_type}:{scope_id}",
            section=section,
            revision=revision_id,
        )
    except Exception:  # noqa: BLE001 - observability must not fail the rollback
        pass
    return result
