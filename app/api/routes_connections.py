"""Broker-connection API (endpoints, not credentials).

A connection records *which* broker and *which* environment a set of accounts
belongs to.  It never stores a secret: those live encrypted per account.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.accounts import AccountError, AccountService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/broker-connections", tags=["broker-connections"])


def _actor(request: Request) -> str:
    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


def _http(exc: AccountError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": str(exc), "errors": exc.errors},
    )


class ConnectionCreate(BaseModel):
    name: str
    broker: str
    environment: str
    server: str = ""
    gateway_url: str = ""
    settings: dict[str, Any] = Field(default_factory=dict)


@router.get("")
def list_connections() -> dict:
    service = AccountService()
    connections = service.list_connections()
    return {
        "count": len(connections),
        "connections": connections,
        "note": (
            "Endpoints only. Credentials are stored per account, encrypted, and "
            "are never returned by any endpoint."
        ),
    }


@router.post("", status_code=201)
def create_connection(payload: ConnectionCreate, request: Request) -> dict:
    service = AccountService()
    try:
        return service.create_connection(payload.model_dump(), actor=_actor(request))
    except AccountError as exc:
        raise _http(exc) from exc


@router.get("/{connection_id}")
def read_connection(connection_id: str) -> dict:
    service = AccountService()
    try:
        return service.get_connection(connection_id)
    except AccountError as exc:
        raise _http(exc) from exc


@router.delete("/{connection_id}")
def delete_connection(connection_id: str, request: Request) -> dict:
    service = AccountService()
    try:
        return service.delete_connection(connection_id, actor=_actor(request))
    except AccountError as exc:
        raise _http(exc) from exc
