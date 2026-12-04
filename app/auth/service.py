"""Users, devices and refresh-token lineages.

Three rules this service exists to enforce:

1. **A login is not an authority.** ``role`` decides who may change configuration
   or start an engine; nothing here can enable live trading, because those gates
   read the process environment.
2. **A refresh token is single-use.** Rotating stamps the old row, and presenting
   an already-rotated token revokes the whole lineage — that is what a stolen
   token looks like.
3. **A revoked device is revoked now.** Sessions carry their device, so revoking a
   phone invalidates its refresh tokens in the same transaction.

Only hashes are stored: scrypt for passwords, SHA-256 for refresh tokens.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.passwords import (
    PASSWORD_MIN_LENGTH,
    PasswordError,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.tokens import TokenError, decode_token, encode_token
from app.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import AuthSession, DeviceRegistration, User

logger = logging.getLogger(__name__)

__all__ = ["AuthError", "AuthService", "PLATFORMS", "ROLES"]

#: Least authority first.  ``viewer`` reads; ``operator`` changes configuration and
#: controls engines; ``admin`` also manages users and devices.
ROLES = ("viewer", "operator", "admin")
PLATFORMS = ("android", "ios", "web", "cli", "server")
WRITE_ROLES = ("operator", "admin")
ROLE_RANK = {name: rank for rank, name in enumerate(ROLES)}


class AuthError(RuntimeError):
    """An authentication failure, with a stable code for the client."""

    def __init__(self, message: str, *, code: str = "AUTH_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _hash_refresh(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normalise_email(value: str) -> str:
    return (value or "").strip().lower()


def as_aware(value: datetime | None) -> datetime | None:
    """Treat a naive datetime as UTC.

    SQLite returns naive values for ``DateTime(timezone=True)`` columns while
    PostgreSQL returns aware ones, so every stored timestamp is normalised before
    it is compared with ``now``. Without this the same code raises on SQLite and
    works on PostgreSQL — the worst kind of environment difference.
    """

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


class AuthService:
    """Everything about *who* is calling. Nothing about *what* is permitted."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        session_factory: sessionmaker[Session] | None = None,
    ) -> None:
        self.config = config or settings
        self._session_factory = session_factory or SessionLocal

    # --- plumbing ------------------------------------------------------
    def _session(self) -> Session:
        return self._session_factory()

    def _require_enabled(self) -> None:
        if not self.config.user_login_available:
            raise AuthError(
                "user login is not enabled on this deployment "
                "(AUTH_USERS_ENABLED and AUTH_JWT_SECRET)",
                code="AUTH_DISABLED",
            )

    @property
    def secret(self) -> str:
        return self.config.auth_jwt_secret.get_secret_value().strip()

    @staticmethod
    def _describe(user: User) -> dict[str, Any]:
        """What a caller may see about a user. Never the hash."""

        return {
            "id": user.id,
            "email": user.email,
            "display_name": user.display_name,
            "role": user.role,
            "owner_scope": user.owner_scope,
            "is_active": bool(user.is_active),
            "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
            "created_at": user.created_at.isoformat() if user.created_at else None,
        }

    # --- accounts ------------------------------------------------------
    def create_user(
        self,
        email: str,
        password: str,
        *,
        role: str = "operator",
        display_name: str = "",
        owner_scope: str | None = None,
    ) -> dict[str, Any]:
        """Create one user.  The password is validated before it is hashed."""

        address = normalise_email(email)
        if "@" not in address or len(address) < 5:
            raise AuthError("a valid email address is required", code="EMAIL_INVALID")
        if role not in ROLES:
            raise AuthError(f"role must be one of {ROLES}", code="ROLE_INVALID")
        try:
            digest = hash_password(password)
        except PasswordError as exc:
            raise AuthError(str(exc), code="PASSWORD_REJECTED") from exc

        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        with self._session() as session:
            existing = session.execute(
                select(User).where(User.owner_scope == scope, User.email == address)
            ).scalar_one_or_none()
            if existing is not None:
                raise AuthError("that email is already registered", code="EMAIL_TAKEN")
            user = User(
                id=str(uuid.uuid4()),
                owner_scope=scope,
                email=address,
                display_name=(display_name or "")[:80],
                role=role,
                password_hash=digest,
            )
            session.add(user)
            session.commit()
            logger.info(
                "user created",
                extra={"event": "user_created", "user": user.id, "role": role},
            )
            return self._describe(user)

    def set_password(self, user_id: str, password: str) -> dict[str, Any]:
        """Change a password and revoke every existing session for that user."""

        try:
            digest = hash_password(password)
        except PasswordError as exc:
            raise AuthError(str(exc), code="PASSWORD_REJECTED") from exc
        with self._session() as session:
            user = session.get(User, user_id)
            if user is None:
                raise AuthError("no such user", code="USER_NOT_FOUND")
            user.password_hash = digest
            user.failed_logins = 0
            user.locked_until = None
            revoked = self._revoke_all(session, user.id)
            session.commit()
            logger.info(
                "password changed; sessions revoked",
                extra={"event": "password_changed", "user": user.id, "revoked": revoked},
            )
            return self._describe(user)

    def set_active(self, user_id: str, active: bool) -> dict[str, Any]:
        with self._session() as session:
            user = session.get(User, user_id)
            if user is None:
                raise AuthError("no such user", code="USER_NOT_FOUND")
            user.is_active = bool(active)
            if not active:
                self._revoke_all(session, user.id)
            session.commit()
            return self._describe(user)

    def list_users(self) -> list[dict[str, Any]]:
        with self._session() as session:
            rows = session.execute(select(User).order_by(User.created_at)).scalars()
            return [self._describe(user) for user in rows]


    # --- devices -------------------------------------------------------
    def register_device(
        self,
        user_id: str,
        *,
        fingerprint: str,
        name: str = "",
        platform: str = "web",
    ) -> dict[str, Any]:
        """Register (or refresh) one device.  Idempotent per fingerprint."""

        label = (fingerprint or "").strip()
        if not label:
            raise AuthError("a device fingerprint is required", code="DEVICE_INVALID")
        if platform not in PLATFORMS:
            raise AuthError(f"platform must be one of {PLATFORMS}", code="DEVICE_INVALID")
        with self._session() as session:
            user = session.get(User, user_id)
            if user is None:
                raise AuthError("no such user", code="USER_NOT_FOUND")
            device = self._touch_device(
                session,
                user,
                {"fingerprint": label, "name": name, "platform": platform},
            )
            session.commit()
            return self._describe_device(device)

    def list_devices(self, user_id: str) -> list[dict[str, Any]]:
        with self._session() as session:
            rows = session.execute(
                select(DeviceRegistration)
                .where(DeviceRegistration.user_id == user_id)
                .order_by(DeviceRegistration.created_at)
            ).scalars()
            return [self._describe_device(row) for row in rows]

    def revoke_device(self, device_id: str) -> dict[str, Any]:
        """Revoke one device *and* every refresh session that belongs to it."""

        with self._session() as session:
            device = session.get(DeviceRegistration, device_id)
            if device is None:
                raise AuthError("no such device", code="DEVICE_NOT_FOUND")
            now = _utcnow()
            device.is_revoked = True
            device.revoked_at = now
            sessions = session.execute(
                select(AuthSession).where(
                    AuthSession.device_id == device_id,
                    AuthSession.revoked_at.is_(None),
                )
            ).scalars()
            count = 0
            for row in sessions:
                row.revoked_at = now
                count += 1
            session.commit()
            logger.info(
                "device revoked",
                extra={
                    "event": "device_revoked",
                    "device": device_id,
                    "user": device.user_id,
                    "sessions": count,
                },
            )
            return {**self._describe_device(device), "sessions_revoked": count}

    @staticmethod
    def _describe_device(device: DeviceRegistration) -> dict[str, Any]:
        return {
            "id": device.id,
            "name": device.name,
            "platform": device.platform,
            "is_revoked": bool(device.is_revoked),
            "last_seen_at": device.last_seen_at.isoformat() if device.last_seen_at else None,
            "created_at": device.created_at.isoformat() if device.created_at else None,
        }

    def _touch_device(
        self, session: Session, user: User, device: Mapping[str, Any] | None
    ) -> DeviceRegistration | None:
        if not device:
            return None
        fingerprint = str(device.get("fingerprint") or "").strip()
        if not fingerprint:
            return None
        platform = str(device.get("platform") or "web").strip().lower()
        if platform not in PLATFORMS:
            platform = "web"
        row = session.execute(
            select(DeviceRegistration).where(
                DeviceRegistration.user_id == user.id,
                DeviceRegistration.fingerprint == fingerprint,
            )
        ).scalar_one_or_none()
        now = _utcnow()
        if row is None:
            row = DeviceRegistration(
                id=str(uuid.uuid4()),
                user_id=user.id,
                name=str(device.get("name") or "")[:80],
                platform=platform,
                fingerprint=fingerprint,
            )
            session.add(row)
            # Flush now: the session row references this device, and without a
            # relationship() SQLAlchemy cannot infer that ordering itself.
            session.flush()
        if row.is_revoked:
            # A revoked fingerprint stays revoked: re-registering a stolen device
            # must not silently restore it.
            raise AuthError("this device has been revoked", code="DEVICE_REVOKED")
        row.last_seen_at = now
        if device.get("name"):
            row.name = str(device["name"])[:80]
        return row


    # --- login ---------------------------------------------------------
    def login(
        self,
        email: str,
        password: str,
        *,
        device: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Verify a password and open a session lineage.

        A wrong password and an unknown email fail identically and cost the same
        scrypt work, so the response cannot be used to enumerate accounts.
        """

        self._require_enabled()
        address = normalise_email(email)
        with self._session() as session:
            user = session.execute(
                select(User).where(
                    User.owner_scope == (self.config.owner_scope or "default"),
                    User.email == address,
                )
            ).scalar_one_or_none()

            if user is None:
                # Burn the same time as a real verification.
                hash_password("x" * PASSWORD_MIN_LENGTH)
                raise AuthError("invalid credentials", code="CREDENTIALS_INVALID")

            now = _utcnow()
            locked_until = as_aware(user.locked_until)
            if locked_until is not None and locked_until > now:
                raise AuthError(
                    "this account is temporarily locked after repeated failures",
                    code="ACCOUNT_LOCKED",
                )
            if not user.is_active:
                raise AuthError("this account is disabled", code="ACCOUNT_DISABLED")
            if not verify_password(password, user.password_hash):
                user.failed_logins = int(user.failed_logins or 0) + 1
                if user.failed_logins >= int(self.config.auth_max_failed_logins):
                    user.locked_until = now + timedelta(
                        minutes=int(self.config.auth_lockout_minutes)
                    )
                    user.failed_logins = 0
                    logger.warning(
                        "account locked after repeated failures",
                        extra={"event": "auth_locked", "user": user.id},
                    )
                session.commit()
                raise AuthError("invalid credentials", code="CREDENTIALS_INVALID")

            if needs_rehash(user.password_hash):
                try:
                    user.password_hash = hash_password(password)
                except PasswordError:  # pragma: no cover - stored hash implies length
                    pass
            user.failed_logins = 0
            user.locked_until = None
            user.last_login_at = now

            registration = self._touch_device(session, user, device)
            issued = self._issue(session, user, registration, origin="login")
            session.commit()
            logger.info(
                "login succeeded",
                extra={
                    "event": "auth_login",
                    "user": user.id,
                    "device": registration.id if registration else None,
                    "role": user.role,
                },
            )
            return issued


    # --- refresh -------------------------------------------------------
    def refresh(self, refresh_token: str) -> dict[str, Any]:
        """Exchange a refresh token for a new pair, rotating the lineage."""

        self._require_enabled()
        if not refresh_token:
            raise AuthError("a refresh token is required", code="REFRESH_REQUIRED")
        digest = _hash_refresh(refresh_token)
        with self._session() as session:
            row = session.execute(
                select(AuthSession).where(AuthSession.refresh_hash == digest)
            ).scalar_one_or_none()
            if row is None:
                raise AuthError(
                    "the refresh token is not recognised", code="REFRESH_INVALID"
                )
            now = _utcnow()
            if row.revoked_at is not None:
                raise AuthError("this session was revoked", code="SESSION_REVOKED")
            if row.rotated_at is not None:
                # Replay of an already-rotated token: treat the lineage as stolen.
                self._revoke_all(session, row.user_id)
                session.commit()
                logger.warning(
                    "refresh replay detected; sessions revoked",
                    extra={"event": "refresh_replay", "user": row.user_id},
                )
                raise AuthError(
                    "this refresh token has already been used; every session for "
                    "the account has been revoked",
                    code="REFRESH_REPLAYED",
                )
            if as_aware(row.expires_at) <= now:
                raise AuthError("the refresh token has expired", code="REFRESH_EXPIRED")

            user = session.get(User, row.user_id)
            if user is None or not user.is_active:
                raise AuthError("this account is disabled", code="ACCOUNT_DISABLED")
            registration = None
            if row.device_id:
                registration = session.get(DeviceRegistration, row.device_id)
                if registration is not None and registration.is_revoked:
                    raise AuthError("this device was revoked", code="DEVICE_REVOKED")

            row.rotated_at = now
            issued = self._issue(session, user, registration, origin="refresh")
            session.commit()
            return issued

    # --- logout and revocation ----------------------------------------
    def logout(self, refresh_token: str) -> dict[str, Any]:
        """Revoke one lineage.  Idempotent: an unknown token is not an error."""

        digest = _hash_refresh(refresh_token or "")
        with self._session() as session:
            row = session.execute(
                select(AuthSession).where(AuthSession.refresh_hash == digest)
            ).scalar_one_or_none()
            if row is not None and row.revoked_at is None:
                row.revoked_at = _utcnow()
                session.commit()
        return {"revoked": True}

    def revoke_user_sessions(self, user_id: str) -> int:
        with self._session() as session:
            count = self._revoke_all(session, user_id)
            session.commit()
            return count


    # --- internals -----------------------------------------------------
    def _issue(
        self,
        session: Session,
        user: User,
        device: DeviceRegistration | None,
        *,
        origin: str,
    ) -> dict[str, Any]:
        """Mint an access token and a fresh refresh token in one transaction."""

        refresh = secrets.token_urlsafe(48)
        now = _utcnow()
        row = AuthSession(
            id=str(uuid.uuid4()),
            user_id=user.id,
            device_id=device.id if device is not None else None,
            refresh_hash=_hash_refresh(refresh),
            expires_at=now + timedelta(days=int(self.config.auth_refresh_token_days)),
            origin=origin,
        )
        session.add(row)
        access = self.access_token(user, device_id=row.device_id, session_id=row.id)
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "bearer",
            "expires_in": int(self.config.auth_access_token_seconds),
            "refresh_expires_in": int(self.config.auth_refresh_token_days) * 86400,
            "session_id": row.id,
            "user": self._describe(user),
        }

    def access_token(
        self,
        user: User,
        *,
        device_id: str | None = None,
        session_id: str | None = None,
    ) -> str:
        """A short-lived token.  It carries identity and role, never authority."""

        payload: dict[str, Any] = {
            "sub": user.id,
            "role": user.role,
            "scope": user.owner_scope,
            "typ": "access",
        }
        if device_id:
            payload["dev"] = device_id
        if session_id:
            payload["sid"] = session_id
        return encode_token(
            payload,
            self.secret,
            lifetime_seconds=int(self.config.auth_access_token_seconds),
        )

    def verify_access_token(self, token: str) -> dict[str, Any]:
        """Decode a token and confirm its user, role, session and device are live."""

        try:
            payload = decode_token(token, self.secret)
        except TokenError as exc:
            raise AuthError(str(exc), code=exc.code) from exc
        if payload.get("typ") != "access":
            raise AuthError("this is not an access token", code="TOKEN_WRONG_TYPE")
        user_id = str(payload.get("sub") or "")
        if not user_id:
            raise AuthError("the token has no subject", code="TOKEN_NO_SUBJECT")
        with self._session() as session:
            user = session.get(User, user_id)
            if user is None or not user.is_active:
                raise AuthError("this account is disabled", code="ACCOUNT_DISABLED")
            if user.role != payload.get("role"):
                # A demotion must take effect immediately, not at token expiry.
                raise AuthError(
                    "the token's role is out of date; sign in again",
                    code="TOKEN_STALE",
                )
            sid = payload.get("sid")
            if sid:
                row = session.get(AuthSession, str(sid))
                if row is None or row.revoked_at is not None:
                    raise AuthError("this session was revoked", code="SESSION_REVOKED")
            if payload.get("dev"):
                device = session.get(DeviceRegistration, str(payload["dev"]))
                if device is None or device.is_revoked:
                    raise AuthError("this device was revoked", code="DEVICE_REVOKED")
            described = self._describe(user)
        described["device_id"] = payload.get("dev")
        described["session_id"] = payload.get("sid")
        return described

    def _revoke_all(self, session: Session, user_id: str) -> int:
        rows = session.execute(
            select(AuthSession).where(
                AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)
            )
        ).scalars()
        now = _utcnow()
        count = 0
        for row in rows:
            row.revoked_at = now
            count += 1
        return count
