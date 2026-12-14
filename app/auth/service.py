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
import hmac
import logging
import re
import secrets
import threading
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.passwords import (
    PASSWORD_MIN_LENGTH,
    PasswordError,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.telegram import TelegramCodeSender
from app.auth.tokens import TokenError, decode_token, encode_token
from app.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import AuthSession, AuthVerification, DeviceRegistration, User
from app.telegram.client import TelegramAPIError, get_updates
from app.telegram.settings import telegram_settings

logger = logging.getLogger(__name__)

__all__ = ["AuthError", "AuthService", "PLATFORMS", "ROLES"]

#: Least authority first.  ``viewer`` reads; ``operator`` changes configuration and
#: controls engines; ``admin`` also manages users and devices.
ROLES = ("viewer", "operator", "admin")
PLATFORMS = ("android", "ios", "web", "cli", "server")
WRITE_ROLES = ("operator", "admin")
ROLE_RANK = {name: rank for rank, name in enumerate(ROLES)}

#: Purpose recorded on a verification row. Kept as a named constant so a typo
#: cannot silently create a second, unmatched purpose.
VERIFICATION_PURPOSE = "registration"
LOGIN_PURPOSE = "login"
LINK_PURPOSE = "link"
PASSWORD_RESET_PURPOSE = "password_reset"
_CHAT_ID_PATTERN = re.compile(r"-?[0-9]{1,20}\Z")

#: Telegram refuses concurrent long polls, and several browsers may poll the link
#: endpoint at once. One short call at a time.
_UPDATES_LOCK = threading.Lock()


class AuthError(RuntimeError):
    """An authentication failure, with a stable code for the client."""

    def __init__(self, message: str, *, code: str = "AUTH_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _hash_refresh(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _hash_code(code: str) -> str:
    """The stored form of a verification code. The code itself is never kept."""

    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _new_verification_code() -> str:
    """A six-digit code with no modulo bias, leading zeros preserved."""

    return f"{secrets.randbelow(1_000_000):06d}"


def _looks_like_chat_id(value: str) -> bool:
    """A Telegram chat id is a numeric id, optionally negative for a group.

    A username is deliberately refused: the Bot API can only message a private
    chat by numeric id, so accepting ``@name`` would promise a delivery the
    platform cannot make.
    """

    return bool(_CHAT_ID_PATTERN.match((value or "").strip()))


def _normalise_phone(value: str) -> str:
    """Digits only, 7–15 of them. The country code is required.

    A local number without a country code cannot be compared with the
    international number Telegram returns, so it is refused rather than guessed.
    """

    digits = re.sub(r"\D", "", value or "")
    if not 7 <= len(digits) <= 15:
        raise AuthError(
            "enter a phone number with its country code, for example +254712345678",
            code="PHONE_INVALID",
        )
    return digits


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
        return value.replace(tzinfo=UTC)
    return value


class AuthService:
    """Everything about *who* is calling. Nothing about *what* is permitted."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        session_factory: sessionmaker[Session] | None = None,
        code_sender: TelegramCodeSender | None = None,
    ) -> None:
        self.config = config or settings
        self._session_factory = session_factory or SessionLocal
        #: Injected in tests so no code ever leaves the process. A sender that is
        #: not configured simply reports failure; nothing here throws because of it.
        self._sender = code_sender or TelegramCodeSender(self.config)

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
    def _mask_chat(chat_id: str) -> str:
        """A chat id is a delivery address, not a secret, but it is still masked."""

        text = (chat_id or "").strip()
        if not text:
            return ""
        return ("****" + text[-4:]) if len(text) > 4 else "****"

    @classmethod
    def _describe(cls, user: User) -> dict[str, Any]:
        """What a caller may see about a user. Never the hash."""

        return {
            "id": user.id,
            "email": user.email,
            "display_name": user.display_name,
            "role": user.role,
            "owner_scope": user.owner_scope,
            "is_active": bool(user.is_active),
            "is_verified": bool(user.is_verified),
            "verified_at": user.verified_at.isoformat() if user.verified_at else None,
            "telegram_linked": bool(user.telegram_chat_id),
            "telegram_chat_id": cls._mask_chat(user.telegram_chat_id),
            "telegram_phone_masked": cls._mask_chat(user.telegram_phone),
            "phone_masked": cls._mask_chat(user.phone),
            "phone_verified": bool(user.phone and user.phone == user.telegram_phone),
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
        is_verified: bool = True,
    ) -> dict[str, Any]:
        """Create one user.  The password is validated before it is hashed.

        An operator-created account is verified by default: someone with shell
        access vetted it. Self-registration is the path that must prove identity,
        and it writes ``is_verified=False`` explicitly (see :meth:`register`).
        """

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
                is_verified=bool(is_verified),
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

    def set_role(self, user_id: str, role: str) -> dict[str, Any]:
        """Change a user's role, and make it take effect on the next request.

        A role decides **who may change configuration and start engines**; it is
        not an authority over money and can never arm live trading (Article 1 —
        the conjunction lives in the process environment, not in a user row). A
        self-registered person joins as ``viewer`` and cannot write anything
        until someone with shell access promotes them, which is what this method
        is for; without it the only paths were delete-and-recreate.

        Every session is revoked: an access token carries the role it was issued
        with, so a stale token would otherwise be refused mid-request rather than
        signed out cleanly.
        """

        if role not in ROLES:
            raise AuthError(f"role must be one of {ROLES}", code="ROLE_INVALID")
        with self._session() as session:
            user = session.get(User, user_id)
            if user is None:
                raise AuthError("no such user", code="USER_NOT_FOUND")
            previous = user.role
            if previous == role:
                return self._describe(user)
            user.role = role
            revoked = self._revoke_all(session, user.id)
            session.commit()
            logger.info(
                "role changed; sessions revoked",
                extra={
                    "event": "user_role_changed",
                    "user": user.id,
                    "from": previous,
                    "to": role,
                    "revoked": revoked,
                },
            )
            return self._describe(user)

    def list_users(self) -> list[dict[str, Any]]:
        with self._session() as session:
            rows = session.execute(select(User).order_by(User.created_at)).scalars()
            return [self._describe(user) for user in rows]


    # --- self-registration and Telegram verification -------------------
    def _require_registration(self) -> None:
        if not self.config.registration_available:
            raise AuthError(
                "self-registration is not enabled on this deployment",
                code="REGISTRATION_DISABLED",
            )
        if self.config.telegram_verification_required and not self._sender.configured:
            raise AuthError(
                "Telegram verification is enabled but no bot token is configured",
                code="TELEGRAM_NOT_CONFIGURED",
            )

    def _require_recovery(self) -> None:
        if not self.config.password_reset_available:
            raise AuthError(
                "account recovery is not available on this deployment; ask an "
                "operator to reset the password",
                code="RECOVERY_UNAVAILABLE",
            )

    def register(
        self,
        email: str,
        password: str,
        *,
        display_name: str = "",
        telegram_chat_id: str = "",
        phone: str = "",
    ) -> dict[str, Any]:
        """Create a self-registered account, sending a Telegram code if required.

        A self-registered account gets the configured role (``viewer`` by
        default) and, when verification is on, cannot sign in until the code is
        entered. Nothing here can widen what the platform may do: live trading is
        still read from the process environment.
        """

        self._require_registration()
        address = normalise_email(email)
        if "@" not in address or len(address) < 5:
            raise AuthError("a valid email address is required", code="EMAIL_INVALID")
        role = self.config.auth_registration_role
        if role not in ROLES:
            role = "viewer"
        chat = (telegram_chat_id or "").strip()
        need_verification = self.config.telegram_verification_required
        #: With no chat id, the account is linked from the console: a single-use
        #: deep link is returned and the frontend polls until the person presses
        #: Start on the auth bot. Typing a numeric id still works (a CLI or an
        #: older client), but it is no longer required.
        use_link = need_verification and not chat
        phone_raw = (phone or "").strip()
        if use_link and not phone_raw:
            raise AuthError(
                "a phone number is required to create an account",
                code="PHONE_REQUIRED",
            )
        user_phone = _normalise_phone(phone_raw) if phone_raw else ""
        bot_username = self._auth_bot_username() if use_link else ""
        if chat and not _looks_like_chat_id(chat):
            raise AuthError(
                "the Telegram chat id must be a numeric id, for example 123456789",
                code="TELEGRAM_INVALID",
            )
        try:
            digest = hash_password(password)
        except PasswordError as exc:
            raise AuthError(str(exc), code="PASSWORD_REJECTED") from exc

        scope = (self.config.owner_scope or "default").strip().lower()
        code = ""
        link_token = ""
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
                telegram_chat_id=chat,
                phone=user_phone,
                is_verified=not need_verification,
                verified_at=_utcnow() if not need_verification else None,
            )
            session.add(user)
            # Flush so the verification row can reference this user id.
            session.flush()
            if need_verification and chat:
                code = self._issue_code(session, user)
            elif need_verification:
                link_token = self._issue_link_token(session, user)
            session.commit()
            described = self._describe(user)

        delivered = False
        if need_verification and chat:
            # Deliver after the commit: the code row must survive a Telegram
            # outage so the person can request it again rather than start over.
            delivered = self._deliver(chat, code)
        link = None
        if use_link and link_token:
            link = {
                "token": link_token,
                "deep_link": f"https://t.me/{bot_username}?start={link_token}",
                "bot_username": bot_username,
                "expires_in": int(self.config.telegram_link_token_ttl_seconds),
            }
        logger.info(
            "user registered",
            extra={
                "event": "user_registered",
                "user": described["id"],
                "role": role,
                "verification_required": need_verification,
                "delivered": delivered,
            },
        )
        return {
            "user": described,
            "verification": {
                "required": need_verification,
                "channel": "telegram" if need_verification else "none",
                "delivered": delivered,
                "expires_in": (
                    int(self.config.auth_verification_code_ttl_seconds)
                    if need_verification
                    else 0
                ),
                "retry_after": (
                    int(self.config.auth_verification_resend_seconds)
                    if need_verification
                    else 0
                ),
            },
            "link": link,
        }

    def verify_telegram(self, email: str, code: str) -> dict[str, Any]:
        """Consume a Telegram code and mark the account verified.

        A wrong code and an unknown address fail identically, and every failure
        costs the same hash work, so this cannot be used to enumerate accounts.
        Attempts and expiry are enforced here, server-side.
        """

        self._require_enabled()
        address = normalise_email(email)
        supplied = (code or "").strip()
        if not supplied:
            raise AuthError(
                "a verification code is required", code="VERIFICATION_REQUIRED"
            )
        with self._session() as session:
            user = session.execute(
                select(User).where(
                    User.owner_scope == (self.config.owner_scope or "default"),
                    User.email == address,
                )
            ).scalar_one_or_none()
            if user is None:
                _hash_code(supplied)  # burn the same time as a real comparison
                raise AuthError(
                    "that verification code is not valid", code="VERIFICATION_INVALID"
                )
            if user.is_verified is True:
                return {
                    "verified": True,
                    "already_verified": True,
                    "user": self._describe(user),
                }
            self._consume_code(session, user, VERIFICATION_PURPOSE, supplied)
            now = _utcnow()
            user.is_verified = True
            user.verified_at = now
            user.failed_logins = 0
            user.locked_until = None
            session.commit()
            described = self._describe(user)
        logger.info(
            "telegram verification succeeded",
            extra={"event": "auth_verified", "user": described["id"]},
        )
        return {"verified": True, "already_verified": False, "user": described}

    def resend_verification(self, email: str) -> dict[str, Any]:
        """Send a fresh code, throttled per account.

        The response is deliberately uniform for an unknown address or an already
        verified one, so it cannot be used to learn which addresses exist.
        """

        self._require_registration()
        address = normalise_email(email)
        now = _utcnow()
        chat = ""
        code = ""
        with self._session() as session:
            user = session.execute(
                select(User).where(
                    User.owner_scope == (self.config.owner_scope or "default"),
                    User.email == address,
                )
            ).scalar_one_or_none()
            if user is None or user.is_verified is True or not user.telegram_chat_id:
                return {
                    "requested": True,
                    "delivered": False,
                    "retry_after": int(self.config.auth_verification_resend_seconds),
                }
            last = (
                session.execute(
                    select(AuthVerification)
                    .where(
                        AuthVerification.user_id == user.id,
                        AuthVerification.channel == "telegram",
                        AuthVerification.purpose == VERIFICATION_PURPOSE,
                    )
                    .order_by(AuthVerification.created_at.desc())
                )
                .scalars()
                .first()
            )
            wait = int(self.config.auth_verification_resend_seconds)
            created = as_aware(last.created_at) if last is not None else None
            if created is not None:
                elapsed = (now - created).total_seconds()
                if elapsed < wait:
                    raise AuthError(
                        f"a new code can be requested in {int(wait - elapsed)} seconds",
                        code="RESEND_TOO_SOON",
                    )
            code = self._issue_code(session, user)
            chat = user.telegram_chat_id
            session.commit()
        delivered = self._deliver(chat, code)
        return {
            "requested": True,
            "delivered": delivered,
            "expires_in": int(self.config.auth_verification_code_ttl_seconds),
            "retry_after": int(self.config.auth_verification_resend_seconds),
        }

    # --- password / email recovery -------------------------------------
    def request_password_reset(self, email: str) -> dict[str, Any]:
        """Send a reset code to the linked Telegram chat.

        The response is deliberately uniform: it says nothing about whether the
        address exists, is active or is linked.
        """

        self._require_enabled()
        self._require_recovery()
        address = normalise_email(email)
        generic = {
            "requested": True,
            "expires_in": int(self.config.auth_verification_code_ttl_seconds),
            "retry_after": int(self.config.auth_verification_resend_seconds),
        }
        with self._session() as session:
            user = session.execute(
                select(User).where(
                    User.owner_scope == (self.config.owner_scope or "default"),
                    User.email == address,
                )
            ).scalar_one_or_none()
            if user is None or not user.is_active or not user.telegram_chat_id:
                return generic
            now = _utcnow()
            last = (
                session.execute(
                    select(AuthVerification)
                    .where(
                        AuthVerification.user_id == user.id,
                        AuthVerification.purpose == PASSWORD_RESET_PURPOSE,
                    )
                    .order_by(AuthVerification.created_at.desc())
                )
                .scalars()
                .first()
            )
            created = as_aware(last.created_at) if last is not None else None
            if created is not None and (now - created).total_seconds() < int(
                self.config.auth_verification_resend_seconds
            ):
                return generic
            code = self._issue_code(session, user, purpose=PASSWORD_RESET_PURPOSE)
            chat = user.telegram_chat_id
            user_id = user.id
            session.commit()
        self._deliver(chat, code, purpose=PASSWORD_RESET_PURPOSE)
        logger.info(
            "password reset code requested",
            extra={"event": "password_reset_requested", "user": user_id},
        )
        return generic

    def reset_password(self, email: str, code: str, password: str) -> dict[str, Any]:
        """Consume a reset code, replace the password and revoke every session."""

        self._require_enabled()
        self._require_recovery()
        address = normalise_email(email)
        supplied = (code or "").strip()
        if not supplied:
            raise AuthError("a reset code is required", code="VERIFICATION_REQUIRED")
        try:
            digest = hash_password(password)
        except PasswordError as exc:
            raise AuthError(str(exc), code="PASSWORD_REJECTED") from exc
        with self._session() as session:
            user = session.execute(
                select(User).where(
                    User.owner_scope == (self.config.owner_scope or "default"),
                    User.email == address,
                )
            ).scalar_one_or_none()
            if user is None:
                _hash_code(supplied)
                raise AuthError(
                    "that reset code is not valid", code="VERIFICATION_INVALID"
                )
            if not user.is_active:
                raise AuthError("this account is disabled", code="ACCOUNT_DISABLED")
            self._consume_code(session, user, PASSWORD_RESET_PURPOSE, supplied)
            user.password_hash = digest
            user.failed_logins = 0
            user.locked_until = None
            revoked = self._revoke_all(session, user.id)
            email_value = user.email
            user_id = user.id
            session.commit()
        logger.info(
            "password reset",
            extra={"event": "password_reset", "user": user_id, "revoked": revoked},
        )
        return {"reset": True, "email": email_value, "sessions_revoked": revoked}

    def recover_email(self, phone: str) -> dict[str, Any]:
        """Send the registered email to the Telegram chat linked to that number.

        The number identifies the account; the chat is the factor that proves the
        person. The response is uniform, so it cannot be used to test whether a
        number is registered.
        """

        self._require_enabled()
        self._require_recovery()
        digits = _normalise_phone(phone)
        generic = {"requested": True}
        with self._session() as session:
            user = (
                session.execute(
                    select(User)
                    .where(
                        User.owner_scope == (self.config.owner_scope or "default"),
                        or_(User.phone == digits, User.telegram_phone == digits),
                    )
                    .order_by(User.created_at)
                )
                .scalars()
                .first()
            )
            if user is None or not user.is_active or not user.telegram_chat_id:
                return generic
            email_value = user.email
            chat = user.telegram_chat_id
            user_id = user.id
        try:
            self._sender.send_notice(
                chat,
                f"[MtaaGrid Auto] The email for this account is {email_value}.",
            )
        except Exception:  # delivery is best effort
            logger.warning(
                "email recovery notice failed",
                extra={"event": "email_recovery_failed", "user": user_id},
            )
        logger.info(
            "email recovery requested",
            extra={"event": "email_recovery_requested", "user": user_id},
        )
        return generic

    # --- Telegram linking (no manual chat id) --------------------------
    def start_link(self, email: str, password: str) -> dict[str, Any]:
        """Begin linking a Telegram chat to an existing account.

        The password is re-checked (the first factor); the deep link carries a
        single-use token that only the holder of the chat can accept.
        """

        self._require_enabled()
        username = self._auth_bot_username()
        address = normalise_email(email)
        with self._session() as session:
            user = session.execute(
                select(User).where(
                    User.owner_scope == (self.config.owner_scope or "default"),
                    User.email == address,
                )
            ).scalar_one_or_none()
            if user is None:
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
                session.commit()
                raise AuthError("invalid credentials", code="CREDENTIALS_INVALID")
            user.failed_logins = 0
            user.locked_until = None
            token = self._issue_link_token(session, user)
            session.commit()
        logger.info(
            "telegram link started",
            extra={"event": "telegram_link_started", "user": address},
        )
        return {
            "token": token,
            "deep_link": f"https://t.me/{username}?start={token}",
            "bot_username": username,
            "expires_in": int(self.config.telegram_link_token_ttl_seconds),
        }

    def poll_link(self, token: str) -> dict[str, Any]:
        """Advance a link: detect Start, then the shared phone number.

        Stage 1 matches ``/start <token>`` and asks for the phone with a
        reply-keyboard button. Stage 2 matches the ``contact`` update Telegram
        sends when the person taps it, binds the chat **and** the phone, then
        sends the next code.
        """

        self._require_enabled()
        supplied = (token or "").strip()
        if not supplied:
            raise AuthError("a link token is required", code="LINK_REQUIRED")
        digest = _hash_code(supplied)
        with self._session() as session:
            row = session.execute(
                select(AuthVerification).where(
                    AuthVerification.code_hash == digest,
                    AuthVerification.channel == "telegram",
                    AuthVerification.purpose == LINK_PURPOSE,
                )
            ).scalar_one_or_none()
            if row is None or row.consumed_at is not None:
                raise AuthError(
                    "this link is no longer valid; start again", code="LINK_INVALID"
                )
            expires_at = as_aware(row.expires_at)
            if expires_at <= _utcnow():
                raise AuthError(
                    "this link has expired; start again", code="LINK_EXPIRED"
                )
            user = session.get(User, row.user_id)
            if user is None or not user.is_active:
                raise AuthError("this account is disabled", code="ACCOUNT_DISABLED")
            remaining = max(0, int((expires_at - _utcnow()).total_seconds()))

            chat_id = str(row.destination or "").strip()
            if not chat_id:
                found_chat, username = self._find_start_chat(supplied)
                if not found_chat:
                    return {
                        "linked": False,
                        "stage": "start",
                        "expires_in": remaining,
                    }
                row.destination = found_chat
                row.attempts = 1
                user.telegram_username = username[:64]
                session.commit()
                prompted = self._sender.send_contact_request(found_chat)
                logger.info(
                    "telegram link awaiting phone",
                    extra={"event": "telegram_link_await_phone", "user": user.id},
                )
                return {
                    "linked": False,
                    "stage": "phone",
                    "prompted": prompted,
                    "expires_in": remaining,
                }

            phone = self._find_contact(chat_id)
            if not phone:
                if int(row.attempts or 0) < 2:
                    row.attempts = int(row.attempts or 0) + 1
                    session.commit()
                    self._sender.send_contact_request(chat_id)
                return {"linked": False, "stage": "phone", "expires_in": remaining}

            shared = _normalise_phone(phone)
            corrected = False
            if user.phone and user.phone != shared:
                if user.is_verified is False:
                    # The sign-up value was a claim; Telegram is the verifier, so
                    # correct it rather than leave an unusable account behind.
                    corrected = True
                else:
                    raise AuthError(
                        "the phone number shared in Telegram does not match the one "
                        "on this account",
                        code="PHONE_MISMATCH",
                    )
            row.consumed_at = _utcnow()
            user.telegram_chat_id = chat_id
            user.telegram_phone = shared[:32]
            if not user.phone or corrected:
                user.phone = shared
            # An unverified account still needs its registration code; a verified
            # one is signing in, so the code it needs is a login code.
            purpose = (
                VERIFICATION_PURPOSE if user.is_verified is False else LOGIN_PURPOSE
            )
            code = self._issue_code(session, user, purpose=purpose)
            session.commit()
            described = self._describe(user)
        delivered = self._deliver(chat_id, code, purpose=purpose)
        logger.info(
            "telegram linked",
            extra={"event": "telegram_linked", "user": described["id"]},
        )
        return {
            "linked": True,
            "stage": "linked",
            "chat_id_masked": self._mask_chat(chat_id),
            "phone_masked": self._mask_chat(shared),
            "phone_corrected": corrected,
            "verification_sent": purpose == VERIFICATION_PURPOSE,
            "login_code_sent": purpose == LOGIN_PURPOSE,
            "delivered": delivered,
            "expires_in": int(self.config.auth_verification_code_ttl_seconds),
            "user": described,
        }

    def _find_start_chat(self, token: str) -> tuple[str, str]:
        for update in self._fetch_updates():
            message = update.get("message") or update.get("edited_message") or {}
            found, chat_id, username = self._start_token(message)
            if found and chat_id and hmac.compare_digest(found, token):
                return chat_id, username
        return "", ""

    def _find_contact(self, chat_id: str) -> str:
        """Return the phone the chat shared, or empty.

        Only the sharer's own number counts: Telegram marks a self-share with
        ``contact.user_id == message.from.id``. A forwarded contact card is
        ignored, so someone cannot link a number that is not theirs.
        """

        for update in self._fetch_updates():
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            contact = message.get("contact") or {}
            sender = message.get("from") or {}
            phone = str(contact.get("phone_number") or "").strip()
            if not phone:
                continue
            if str(chat.get("id") or "") != str(chat_id):
                continue
            owner = contact.get("user_id")
            sharer = sender.get("id")
            if owner is not None and sharer is not None and str(owner) != str(sharer):
                continue
            return phone
        return ""

    def verify_login(
        self,
        email: str,
        code: str,
        *,
        device: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Consume a login code and issue the token pair."""

        self._require_enabled()
        address = normalise_email(email)
        supplied = (code or "").strip()
        if not supplied:
            raise AuthError("a login code is required", code="VERIFICATION_REQUIRED")
        with self._session() as session:
            user = session.execute(
                select(User).where(
                    User.owner_scope == (self.config.owner_scope or "default"),
                    User.email == address,
                )
            ).scalar_one_or_none()
            if user is None:
                _hash_code(supplied)
                raise AuthError(
                    "that login code is not valid", code="VERIFICATION_INVALID"
                )
            now = _utcnow()
            locked_until = as_aware(user.locked_until)
            if locked_until is not None and locked_until > now:
                raise AuthError(
                    "this account is temporarily locked after repeated failures",
                    code="ACCOUNT_LOCKED",
                )
            if not user.is_active:
                raise AuthError("this account is disabled", code="ACCOUNT_DISABLED")
            self._consume_code(session, user, LOGIN_PURPOSE, supplied)
            user.failed_logins = 0
            user.locked_until = None
            user.last_login_at = now
            registration = self._touch_device(session, user, device)
            issued = self._issue(session, user, registration, origin="login")
            session.commit()
            logger.info(
                "login verified by telegram",
                extra={
                    "event": "auth_login",
                    "user": user.id,
                    "device": registration.id if registration else None,
                    "role": user.role,
                },
            )
            return issued

    def _issue_code(
        self,
        session: Session,
        user: User,
        *,
        purpose: str = VERIFICATION_PURPOSE,
    ) -> str:
        """Store a fresh code hash and invalidate any earlier unconsumed code."""

        now = _utcnow()
        previous = session.execute(
            select(AuthVerification).where(
                AuthVerification.user_id == user.id,
                AuthVerification.channel == "telegram",
                AuthVerification.purpose == purpose,
                AuthVerification.consumed_at.is_(None),
            )
        ).scalars()
        for row in previous:
            row.consumed_at = now
        code = _new_verification_code()
        session.add(
            AuthVerification(
                id=str(uuid.uuid4()),
                user_id=user.id,
                purpose=purpose,
                channel="telegram",
                destination=user.telegram_chat_id,
                code_hash=_hash_code(code),
                expires_at=now
                + timedelta(
                    seconds=int(self.config.auth_verification_code_ttl_seconds)
                ),
            )
        )
        return code

    def _deliver(
        self, chat_id: str, code: str, *, purpose: str = VERIFICATION_PURPOSE
    ) -> bool:
        """Send one code. A failure is reported, never raised into the request."""

        try:
            return bool(self._sender.send_code(chat_id, code, purpose=purpose))
        except Exception as exc:  # noqa: BLE001 - delivery is best effort
            logger.warning(
                "Verification code could not be sent",
                extra={
                    "event": "auth_verification_failed",
                    "reason": type(exc).__name__,
                },
            )
            return False

    def _issue_link_token(self, session: Session, user: User) -> str:
        """Store a single-use deep-link token that binds a Telegram chat."""

        now = _utcnow()
        previous = session.execute(
            select(AuthVerification).where(
                AuthVerification.user_id == user.id,
                AuthVerification.channel == "telegram",
                AuthVerification.purpose == LINK_PURPOSE,
                AuthVerification.consumed_at.is_(None),
            )
        ).scalars()
        for row in previous:
            row.consumed_at = now
        token = secrets.token_urlsafe(24)
        session.add(
            AuthVerification(
                id=str(uuid.uuid4()),
                user_id=user.id,
                purpose=LINK_PURPOSE,
                channel="telegram",
                destination="",
                code_hash=_hash_code(token),
                expires_at=now
                + timedelta(
                    seconds=int(self.config.telegram_link_token_ttl_seconds)
                ),
            )
        )
        return token

    def _consume_code(
        self, session: Session, user: User, purpose: str, supplied: str
    ) -> AuthVerification:
        """Find and validate the newest unconsumed code for one purpose."""

        now = _utcnow()
        row = (
            session.execute(
                select(AuthVerification)
                .where(
                    AuthVerification.user_id == user.id,
                    AuthVerification.channel == "telegram",
                    AuthVerification.purpose == purpose,
                    AuthVerification.consumed_at.is_(None),
                )
                .order_by(AuthVerification.created_at.desc())
            )
            .scalars()
            .first()
        )
        if row is None:
            raise AuthError(
                "no code was requested for this account",
                code="VERIFICATION_NOT_REQUESTED",
            )
        if int(row.attempts or 0) >= int(self.config.auth_verification_max_attempts):
            raise AuthError(
                "too many incorrect codes; request a new one",
                code="VERIFICATION_LOCKED",
            )
        if as_aware(row.expires_at) <= now:
            raise AuthError(
                "that code has expired; request a new one",
                code="VERIFICATION_EXPIRED",
            )
        if not hmac.compare_digest(row.code_hash, _hash_code(supplied)):
            row.attempts = int(row.attempts or 0) + 1
            session.commit()
            raise AuthError("that code is not valid", code="VERIFICATION_INVALID")
        row.consumed_at = now
        return row

    def _auth_bot_username(self) -> str:
        name = telegram_settings.auth_bot_username()
        if not name:
            raise AuthError(
                "the Telegram auth bot is not configured",
                code="TELEGRAM_NOT_CONFIGURED",
            )
        return name

    def _fetch_updates(self) -> list[dict]:
        token = self.config.verification_bot_token
        if not token:
            raise AuthError(
                "the Telegram auth bot is not configured",
                code="TELEGRAM_NOT_CONFIGURED",
            )
        try:
            with _UPDATES_LOCK:
                return get_updates(token, limit=100, timeout=5.0)
        except TelegramAPIError as exc:
            raise AuthError(str(exc), code=exc.code) from exc

    @staticmethod
    def _start_token(message: dict) -> tuple[str, str, str]:
        """``(token, chat_id, username)`` from a ``/start <token>`` message."""

        body = message or {}
        text = str(body.get("text") or "").strip()
        parts = text.split()
        chat = body.get("chat") or {}
        sender = body.get("from") or {}
        token = (
            parts[-1]
            if len(parts) >= 2 and parts[0].lower().startswith("/start")
            else ""
        )
        return (
            token,
            str(chat.get("id") or ""),
            str(sender.get("username") or chat.get("username") or ""),
        )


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

    def revoke_device(
        self, device_id: str, *, user_id: str | None = None
    ) -> dict[str, Any]:
        """Revoke one device *and* every refresh session that belongs to it.

        ``user_id`` is the caller's own identity.  When it is given, a device
        that belongs to another user is reported as absent: the answer must not
        tell an attacker that the id exists.  ``None`` is machine authority (the
        deployment API key) and keeps its admin reach.
        """

        with self._session() as session:
            query = select(DeviceRegistration).where(
                DeviceRegistration.id == device_id
            )
            if user_id is not None:
                query = query.where(DeviceRegistration.user_id == user_id)
            device = session.execute(query).scalars().first()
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

            # Identity is proven only after the password: an unverified account
            # must not reveal that fact to someone who does not hold the password.
            # The *flag* is read, not "flag and a token exists": removing the bot
            # token must lock unverified accounts out, never wave them through.
            if (
                self.config.auth_telegram_verification_enabled
                and user.is_verified is False
            ):
                raise AuthError(
                    "this account is not verified yet; enter the code sent to "
                    "Telegram, or request a new one",
                    code="ACCOUNT_UNVERIFIED",
                )

            # The flag is read, not "flag and a token exists": removing the bot
            # token must fail closed (no tokens issued), never wave a login
            # through without its second factor.
            if self.config.auth_telegram_login_required:
                if not user.telegram_chat_id:
                    raise AuthError(
                        "this account has no Telegram linked; link it to sign in",
                        code="TELEGRAM_NOT_LINKED",
                    )
                user.failed_logins = 0
                user.locked_until = None
                code = self._issue_code(session, user, purpose=LOGIN_PURPOSE)
                session.commit()
                delivered = self._deliver(
                    user.telegram_chat_id, code, purpose=LOGIN_PURPOSE
                )
                logger.info(
                    "login challenge issued",
                    extra={"event": "auth_login_challenge", "user": user.id},
                )
                return {
                    "challenge": "telegram",
                    "email": user.email,
                    "delivered": delivered,
                    "expires_in": int(
                        self.config.auth_verification_code_ttl_seconds
                    ),
                    "retry_after": int(
                        self.config.auth_verification_resend_seconds
                    ),
                    "user": {
                        "id": user.id,
                        "email": user.email,
                        "role": user.role,
                    },
                }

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
