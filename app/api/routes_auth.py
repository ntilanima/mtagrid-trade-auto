"""Authentication routes: login, refresh, devices and user administration.

``/login`` and ``/refresh`` are the only public paths, and only because a client
cannot present a token before it has one. Everything else requires the API key or
a user token, and user administration requires the ``admin`` role.

Nothing here can change what the platform is allowed to do. A token carries
identity and role; the trading gates read the process environment.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth.service import ROLES, AuthError, AuthService
from app.config import settings

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=190)
    password: str = Field(min_length=1, max_length=256)
    device_name: str | None = Field(default=None, max_length=80)
    device_fingerprint: str | None = Field(default=None, max_length=120)
    device_platform: str | None = Field(default=None, max_length=16)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=10, max_length=512)


class DeviceRequest(BaseModel):
    fingerprint: str = Field(min_length=4, max_length=120)
    name: str = Field(default="", max_length=80)
    platform: str = Field(default="web", max_length=16)


class UserRequest(BaseModel):
    email: str = Field(min_length=5, max_length=190)
    password: str = Field(min_length=12, max_length=256)
    role: str = Field(default="operator")
    display_name: str = Field(default="", max_length=80)


#: HTTP status per failure code.  A wrong password is 401, a disabled account is
#: 403, a replay is 401 because the client must sign in again.
_STATUS = {
    "AUTH_DISABLED": 503,
    "CREDENTIALS_INVALID": 401,
    "ACCOUNT_DISABLED": 403,
    "ACCOUNT_LOCKED": 429,
    "REFRESH_INVALID": 401,
    "REFRESH_EXPIRED": 401,
    "REFRESH_REQUIRED": 400,
    "REFRESH_REPLAYED": 401,
    "SESSION_REVOKED": 401,
    "DEVICE_REVOKED": 403,
    "DEVICE_INVALID": 400,
    "DEVICE_NOT_FOUND": 404,
    "USER_NOT_FOUND": 404,
    "EMAIL_TAKEN": 409,
    "EMAIL_INVALID": 400,
    "ROLE_INVALID": 400,
    "PASSWORD_REJECTED": 400,
    "TOKEN_STALE": 401,
    "TOKEN_WRONG_TYPE": 401,
}


def _http(exc: AuthError) -> HTTPException:
    return HTTPException(
        status_code=_STATUS.get(exc.code, 401),
        detail={"code": exc.code, "message": str(exc)},
    )


def _service() -> AuthService:
    return AuthService()


def _current(request: Request) -> dict[str, Any]:
    """The caller, as the middleware resolved them."""

    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "AUTH_REQUIRED",
                "message": "sign in to use this endpoint",
            },
        )
    return user


def _require_admin(request: Request) -> dict[str, Any]:
    user = _current(request)
    if user.get("role") != "admin":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "ROLE_REQUIRED",
                "message": "this endpoint requires the admin role",
            },
        )


@router.post("/login")
def login(payload: LoginRequest) -> dict:
    """Exchange email + password for an access token and a refresh token."""

    device = None
    if payload.device_fingerprint:
        device = {
            "fingerprint": payload.device_fingerprint,
            "name": payload.device_name or "",
            "platform": payload.device_platform or "web",
        }
    try:
        return _service().login(payload.email, payload.password, device=device)
    except AuthError as exc:
        raise _http(exc) from exc


@router.get("/status")
def auth_status() -> dict[str, Any]:
    """What a client may present. Public, and deliberately uninformative.

    The console cannot draw the right sign-in surface from a 401: a deployment
    with user accounts must be offered a password form, and one without must be
    offered an API key. So it is told — three booleans about the deployment, and
    nothing about any person, any address or any lockout.
    """

    return {
        "api_key_required": bool(settings.auth_required),
        "users_enabled": bool(settings.auth_users_enabled),
        "user_login_available": bool(settings.user_login_available),
        "roles": list(ROLES),
        "note": (
            "A user token carries identity and a role; it cannot enable live "
            "trading, which is read from the process environment."
        ),
    }


@router.post("/refresh")
def refresh(payload: RefreshRequest) -> dict:
    """Rotate the refresh token. A replayed token kills the whole lineage."""

    try:
        return _service().refresh(payload.refresh_token)
    except AuthError as exc:
        raise _http(exc) from exc


@router.post("/logout")
def logout(payload: RefreshRequest) -> dict:
    return _service().logout(payload.refresh_token)


@router.get("/me")
def me(request: Request) -> dict:
    return {"user": _current(request)}


@router.get("/devices")
def list_devices(request: Request) -> dict:
    user = _current(request)
    devices = _service().list_devices(user["id"])
    return {"devices": devices, "count": len(devices)}


@router.post("/devices")
def register_device(request: Request, payload: DeviceRequest) -> dict:
    user = _current(request)
    try:
        return _service().register_device(
            user["id"],
            fingerprint=payload.fingerprint,
            name=payload.name,
            platform=payload.platform,
        )
    except AuthError as exc:
        raise _http(exc) from exc


@router.delete("/devices/{device_id}")
def revoke_device(request: Request, device_id: str) -> dict:
    """Revoke one device.  Its refresh sessions die with it, immediately."""

    _current(request)
    try:
        return _service().revoke_device(device_id)
    except AuthError as exc:
        raise _http(exc) from exc


@router.get("/users")
def list_users(request: Request) -> dict:
    _require_admin(request)
    users = _service().list_users()
    return {"users": users, "count": len(users)}


@router.post("/users")
def create_user(request: Request, payload: UserRequest) -> dict:
    _require_admin(request)
    if payload.role not in ROLES:
        raise HTTPException(
            status_code=400,
            detail={"code": "ROLE_INVALID", "message": f"role must be one of {ROLES}"},
        )
    try:
        return _service().create_user(
            payload.email,
            payload.password,
            role=payload.role,
            display_name=payload.display_name,
        )
    except AuthError as exc:
        raise _http(exc) from exc

    return user
