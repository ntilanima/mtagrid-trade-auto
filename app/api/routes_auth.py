"""Authentication routes: login, refresh, devices and user administration.

``/login`` and ``/refresh`` are the only public paths, and only because a client
cannot present a token before it has one. Everything else requires the API key or
a user token, and user administration requires the ``admin`` role.

Nothing here can change what the platform is allowed to do. A token carries
identity and role; the trading gates read the process environment.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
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


class RegisterRequest(BaseModel):
    """A person creating their own account on a deployment that allows it."""

    email: str = Field(min_length=5, max_length=190)
    password: str = Field(min_length=12, max_length=256)
    display_name: str = Field(default="", max_length=80)
    #: Required at sign-up. The number Telegram shares must match it.
    phone: str = Field(min_length=6, max_length=32)
    telegram_chat_id: str = Field(default="", max_length=64)


class VerifyTelegramRequest(BaseModel):
    email: str = Field(min_length=5, max_length=190)
    code: str = Field(min_length=4, max_length=12)


class ResendVerificationRequest(BaseModel):
    email: str = Field(min_length=5, max_length=190)


class LoginVerifyRequest(BaseModel):
    """The second step of a login: the code Telegram delivered."""

    email: str = Field(min_length=3, max_length=190)
    code: str = Field(min_length=4, max_length=12)
    device_name: str | None = Field(default=None, max_length=80)
    device_fingerprint: str | None = Field(default=None, max_length=120)
    device_platform: str | None = Field(default=None, max_length=16)


class LinkStartRequest(BaseModel):
    """Re-authenticate with the password before starting a Telegram link."""

    email: str = Field(min_length=3, max_length=190)
    password: str = Field(min_length=1, max_length=256)


class ForgotPasswordRequest(BaseModel):
    email: str = Field(min_length=5, max_length=190)


class ResetPasswordRequest(BaseModel):
    email: str = Field(min_length=5, max_length=190)
    code: str = Field(min_length=4, max_length=12)
    password: str = Field(min_length=12, max_length=256)


class RecoverEmailRequest(BaseModel):
    phone: str = Field(min_length=6, max_length=32)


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
    # --- self-registration + Telegram verification -----------------------
    "REGISTRATION_DISABLED": 403,
    "ACCOUNT_UNVERIFIED": 403,
    "VERIFICATION_REQUIRED": 400,
    "VERIFICATION_INVALID": 400,
    "VERIFICATION_EXPIRED": 410,
    "VERIFICATION_NOT_REQUESTED": 400,
    "VERIFICATION_LOCKED": 429,
    "RESEND_TOO_SOON": 429,
    "TELEGRAM_REQUIRED": 400,
    "TELEGRAM_INVALID": 400,
    "TELEGRAM_NOT_CONFIGURED": 503,
    # --- Telegram login + linking ---------------------------------------
    "TELEGRAM_NOT_LINKED": 403,
    "LINK_REQUIRED": 400,
    "LINK_INVALID": 400,
    "LINK_EXPIRED": 410,
    "PHONE_REQUIRED": 400,
    "PHONE_INVALID": 400,
    "PHONE_MISMATCH": 409,
    "RECOVERY_UNAVAILABLE": 503,
}


def _http(exc: AuthError) -> HTTPException:
    return HTTPException(
        status_code=_STATUS.get(exc.code, 401),
        detail={"code": exc.code, "message": str(exc)},
    )


def _service() -> AuthService:
    return AuthService()


def _device(payload: Any) -> dict[str, Any] | None:
    """The device label from a login-shaped body, or ``None``."""

    fingerprint = getattr(payload, "device_fingerprint", None)
    if not fingerprint:
        return None
    return {
        "fingerprint": fingerprint,
        "name": getattr(payload, "device_name", "") or "",
        "platform": getattr(payload, "device_platform", None) or "web",
    }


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
    """Exchange email + password for an access token and a refresh token.

    When Telegram login is required, the response is instead a challenge
    (``{"challenge": "telegram", ...}``); finish with ``/login/verify``.
    """

    try:
        return _service().login(
            payload.email, payload.password, device=_device(payload)
        )
    except AuthError as exc:
        #: A refused sign-in is a security event an admin wants on their phone:
        #: a run of them is the only warning a password-spray gives. The email is
        #: included because it is the target being guessed; the password is not,
        #: because it is the thing being guessed.
        try:
            from app.observability.notifications import notify_async

            notify_async(
                "auth_account_locked"
                if "LOCK" in str(getattr(exc, "code", "") or "").upper()
                else "auth_login_failed",
                f"sign-in refused for {payload.email}: {getattr(exc, 'code', 'AUTH_FAILED')}",
                email=payload.email,
                code=getattr(exc, "code", ""),
                device=(payload.device_name or payload.device_fingerprint or "")[:80],
            )
        except Exception:  # noqa: BLE001 - never change the answer because of this
            pass
        raise _http(exc) from exc


@router.post("/login/verify")
def login_verify(payload: LoginVerifyRequest) -> dict:
    """Exchange the Telegram login code for an access token and refresh token."""

    try:
        return _service().verify_login(
            payload.email, payload.code, device=_device(payload)
        )
    except AuthError as exc:
        raise _http(exc) from exc


@router.post("/telegram/link/start")
def telegram_link_start(payload: LinkStartRequest) -> dict:
    """Return a single-use deep link that binds a Telegram chat to the account."""

    try:
        return _service().start_link(payload.email, payload.password)
    except AuthError as exc:
        raise _http(exc) from exc


@router.get("/telegram/link/status")
def telegram_link_status(token: str = Query(min_length=8, max_length=128)) -> dict:
    """Poll Telegram for the ``/start`` that completes a link."""

    try:
        return _service().poll_link(token)
    except AuthError as exc:
        raise _http(exc) from exc


@router.post("/password/forgot")
def password_forgot(payload: ForgotPasswordRequest) -> dict:
    """Send a reset code to the linked Telegram chat (uniform response)."""

    try:
        return _service().request_password_reset(payload.email)
    except AuthError as exc:
        raise _http(exc) from exc


@router.post("/password/reset")
def password_reset(payload: ResetPasswordRequest) -> dict:
    """Consume the reset code, replace the password and revoke every session."""

    try:
        return _service().reset_password(
            payload.email, payload.code, payload.password
        )
    except AuthError as exc:
        raise _http(exc) from exc


@router.post("/email/recover")
def email_recover(payload: RecoverEmailRequest) -> dict:
    """Send the registered email to the Telegram chat linked to that number."""

    try:
        return _service().recover_email(payload.phone)
    except AuthError as exc:
        raise _http(exc) from exc


@router.post("/register", status_code=201)
def register(payload: RegisterRequest) -> dict:
    """Create an account. Off unless the deployment allows self-registration.

    The account receives the least role by default and, when Telegram
    verification is on, cannot sign in until the code is entered. Creating an
    account never grants authority: live trading stays a deployment decision.
    """

    try:
        return _service().register(
            payload.email,
            payload.password,
            display_name=payload.display_name,
            telegram_chat_id=payload.telegram_chat_id,
            phone=payload.phone,
        )
    except AuthError as exc:
        raise _http(exc) from exc


@router.post("/verify-telegram")
def verify_telegram(payload: VerifyTelegramRequest) -> dict:
    """Consume the one-time Telegram code and mark this account verified."""

    try:
        return _service().verify_telegram(payload.email, payload.code)
    except AuthError as exc:
        raise _http(exc) from exc


@router.post("/verification/resend")
def resend_verification(payload: ResendVerificationRequest) -> dict:
    """Send a fresh code, throttled. The response never reveals an address."""

    try:
        return _service().resend_verification(payload.email)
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
        "registration_available": bool(settings.registration_available),
        "telegram_verification_required": bool(
            settings.telegram_verification_required
        ),
        "telegram_login_required": bool(settings.telegram_login_required),
        "password_reset_available": bool(settings.password_reset_available),
        "roles": list(ROLES),
        "note": (
            "A user token carries identity and a role; it cannot enable live "
            "trading, which is read from the process environment. Telegram "
            "verification proves who a person is, not what they may do."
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
    """Revoke one device.  Its refresh sessions die with it, immediately.

    A person may revoke their own device only: the owner is passed to the
    service, which refuses a device that belongs to somebody else.  The API key
    is machine authority and keeps its admin reach.
    """

    user = _current(request)
    owner = None if user.get("id") == "api-key" else user.get("id")
    try:
        return _service().revoke_device(device_id, user_id=owner)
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
