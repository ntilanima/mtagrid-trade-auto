"""Intelligence & Operations API (four pages, one read model).

Read endpoints are cheap database queries plus the same health checks ``/ready`` uses.
The only writes are an incident acknowledgement and a recovery *request*; neither can
change trading state, release the kill switch or authorise live trading. Both are
recorded in the append-only ``notification_events`` log with the operator and result.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.operations import service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/operations", tags=["operations"])


def _actor(request: Request) -> str:
    user = getattr(request.state, "user", None) or {}
    return str(user.get("email") or user.get("id") or "local-operator")[:64]


class Acknowledgement(BaseModel):
    result: Literal["investigated", "contained", "resolved"] = "investigated"
    note: str = Field(default="", max_length=240)


class RecoveryRequest(BaseModel):
    action: Literal["health_recheck", "request_resume"]
    note: str = Field(default="", max_length=240)


@router.get("/intelligence")
def intelligence(
    db: Session = Depends(get_db),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict:
    return service.intelligence_snapshot(db, limit=limit)


@router.get("/pipeline")
def pipeline(
    db: Session = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    symbol: str | None = None,
    status: str | None = None,
    account_id: str | None = None,
    broker: str | None = None,
    environment: str | None = None,
    cycle: str | None = None,
) -> dict:
    return service.pipeline_snapshot(
        db,
        limit=limit,
        symbol=symbol,
        status=status,
        account_id=account_id,
        broker=broker,
        environment=environment,
        cycle=cycle,
    )


@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict:
    return service.health_snapshot(db)


@router.get("/incidents")
def incidents(
    db: Session = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    return service.incidents_snapshot(db, limit=limit)


@router.get("/incidents/{incident_id}")
def incident_detail(
    incident_id: str,
    db: Session = Depends(get_db),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    action: str | None = Query(default=None, max_length=32),
    actor: str | None = Query(default=None, max_length=64),
) -> dict:
    try:
        return service.incident_detail(
            db, incident_id, page=page, limit=limit, action=action, actor=actor
        )
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "INCIDENT_NOT_FOUND",
                "message": f"unknown incident {incident_id}",
            },
        ) from None
    except RuntimeError:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "INCIDENTS_NOT_MIGRATED",
                "message": "the incidents table is missing; run `alembic upgrade head`",
            },
        ) from None


@router.post("/incidents/{incident_id}/acknowledge")
def acknowledge(
    incident_id: str, payload: Acknowledgement, request: Request, db: Session = Depends(get_db)
) -> dict:
    try:
        return service.acknowledge_incident(
            db,
            incident_id,
            actor=_actor(request),
            result=payload.result,
            note=payload.note,
        )
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail={"code": "INCIDENT_NOT_FOUND", "message": f"unknown incident {incident_id}"},
        ) from None
    except RuntimeError:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "INCIDENTS_NOT_MIGRATED",
                "message": "the incidents table is missing; run `alembic upgrade head`",
            },
        ) from None


@router.post("/recovery-requests")
def recovery_request(
    payload: RecoveryRequest, request: Request, db: Session = Depends(get_db)
) -> dict:
    try:
        return service.record_recovery_request(
            db, payload.action, actor=_actor(request), note=payload.note
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "RECOVERY_ACTION_INVALID", "message": "unsupported recovery action"},
        ) from None
    except RuntimeError:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "INCIDENTS_NOT_MIGRATED",
                "message": "the incidents table is missing; run `alembic upgrade head`",
            },
        ) from None
