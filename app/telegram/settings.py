"""Operator-editable Telegram configuration, with the token encrypted at rest.

Why this is not part of the runtime settings document
-----------------------------------------------------
``app/runtime_config`` documents its own invariant: the editable settings
*document* contains no token, password or client secret. A Telegram bot token is
a credential, so it follows the broker-credential rules instead
(:mod:`app.credentials.cipher`): Fernet-encrypted before it is stored, never
returned by the API, and redacted in every audit row and log line. It lives under
its own ``app_settings`` key so it is not a runtime section at all.

What it controls
----------------
* the bot that sends monitoring notifications and one-time account codes;
* the numeric chat id those messages go to;
* whether a new account must confirm a Telegram code before it can sign in.

What it cannot do
-----------------
Nothing here places, closes or resizes an order, and nothing here can widen
execution authority. It configures a messaging channel only.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import SecretStr

from app.config import Settings, settings
from app.credentials.cipher import CredentialCipher, CredentialError, mask_value
from app.runtime_config.store import SettingsStore

__all__ = [
    "STORE_KEY",
    "TelegramConfigError",
    "TelegramSettings",
    "telegram_settings",
]

logger = logging.getLogger(__name__)

#: The ``app_settings`` key. It is deliberately not a runtime section name.
STORE_KEY = "telegram"
_TOKEN_PATTERN = re.compile(r"[0-9]{5,}:[A-Za-z0-9_-]{30,}\Z")
_CHAT_PATTERN = re.compile(r"-?[0-9]{1,20}\Z")
_EDITABLE = {"bot_token", "chat_id", "verification_token", "verification_enabled"}


class TelegramConfigError(RuntimeError):
    """A Telegram setting cannot be accepted. Carries a stable code."""

    def __init__(self, message: str, *, code: str = "TELEGRAM_CONFIG_INVALID") -> None:
        super().__init__(message)
        self.code = code


class TelegramSettings:
    """Load, validate, persist and apply the Telegram configuration."""

    def __init__(
        self,
        config: Settings | None = None,
        store: SettingsStore | None = None,
        *,
        bot_lookup: Callable[[str], dict] | None = None,
    ) -> None:
        self.config = config or settings
        self.store = store or SettingsStore()
        if bot_lookup is None:
            from app.telegram.client import get_me

            bot_lookup = get_me
        self.bot_lookup = bot_lookup
        #: Captured before anything applies, so clearing a stored value falls back
        #: to the deployment (``.env``) rather than to the last applied value.
        self._env = {
            "telegram_bot_token": self.config.telegram_bot_token.get_secret_value(),
            "telegram_chat_id": self.config.telegram_chat_id,
            "verification_bot_token": self.config.auth_telegram_bot_token.get_secret_value(),
            "verification_enabled": bool(self.config.auth_telegram_verification_enabled),
        }

    # --- storage ------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        return self.store.load_key(STORE_KEY)

    def _encrypt(self, token: str) -> str:
        try:
            cipher = CredentialCipher.from_settings(self.config)
        except CredentialError as exc:
            raise TelegramConfigError(
                "CREDENTIAL_ENCRYPTION_KEY is not configured, so a bot token "
                "cannot be stored",
                code="CREDENTIAL_KEY_MISSING",
            ) from exc
        return cipher.encrypt({"token": token})

    def _decrypt(self, stored: Any) -> str:
        text = str(stored or "")
        if not text:
            return ""
        try:
            return CredentialCipher.from_settings(self.config).decrypt(text).get(
                "token", ""
            )
        except CredentialError as exc:
            logger.warning(
                "Stored Telegram token could not be decrypted",
                extra={
                    "event": "telegram_token_decrypt_failed",
                    "reason": type(exc).__name__,
                },
            )
            return ""

    # --- apply --------------------------------------------------------
    def apply(self) -> dict[str, Any]:
        """Push stored values onto the live ``Settings`` object."""

        raw = self._load()
        if not raw:
            return self.effective()
        cfg = self.config
        if "bot_token" in raw:
            token = self._decrypt(raw.get("bot_token"))
            cfg.telegram_bot_token = SecretStr(token or self._env["telegram_bot_token"])
        if "chat_id" in raw:
            cfg.telegram_chat_id = str(raw.get("chat_id") or "")
        if "verification_token" in raw:
            token = self._decrypt(raw.get("verification_token"))
            cfg.auth_telegram_bot_token = SecretStr(
                token or self._env["verification_bot_token"]
            )
        if "verification_enabled" in raw:
            cfg.auth_telegram_verification_enabled = bool(
                raw.get("verification_enabled")
            )
        return self.effective()

    # --- read ---------------------------------------------------------
    def effective(self) -> dict[str, Any]:
        """The console view. Never contains a token or a fragment long enough to use."""

        raw = self._load()
        token = self.config.telegram_bot_token.get_secret_value()
        verification_token = self.config.verification_bot_token
        if str(raw.get("bot_token") or ""):
            token_source = "settings"
        elif self._env["telegram_bot_token"]:
            token_source = "environment"
        else:
            token_source = "none"
        if str(raw.get("verification_token") or ""):
            verification_source = "settings"
        elif self._env["verification_bot_token"]:
            verification_source = "environment"
        elif token:
            verification_source = "fallback"
        else:
            verification_source = "none"
        return {
            "configured": bool(token),
            "bot_token_masked": mask_value(token),
            "token_source": token_source,
            "bot_username": str(raw.get("bot_username") or ""),
            "chat_id": self.config.telegram_chat_id,
            "verification_enabled": bool(
                self.config.auth_telegram_verification_enabled
            ),
            "verification_bot_configured": bool(verification_token),
            "verification_bot_masked": mask_value(verification_token),
            "verification_token_source": verification_source,
            "verification_bot_username": str(raw.get("verification_bot_username") or ""),
            "updated_by": str(raw.get("updated_by") or ""),
            "updated_at": str(raw.get("updated_at") or ""),
            "note": (
                "The bot token is encrypted at rest and never returned. This channel "
                "sends notifications and account codes; it cannot trade."
            ),
        }

    # --- write --------------------------------------------------------
    def auth_bot_username(self) -> str:
        """The auth bot's @username, for a ``t.me`` deep link.

        Prefer the username captured when the token was saved; fall back to one
        ``getMe`` call when the token came from the deployment environment.
        """

        raw = self._load()
        name = str(raw.get("verification_bot_username") or "")
        if name:
            return name
        token = self.config.verification_bot_token
        if not token:
            return ""
        try:
            from app.telegram.client import get_me

            return str(get_me(token).get("username") or "")
        except Exception:  # a lookup failure is not a crash
            return ""
    def save(self, payload: dict[str, Any], *, actor: str = "operator") -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise TelegramConfigError("body must be an object")
        unknown = [key for key in payload if key not in _EDITABLE]
        if unknown:
            raise TelegramConfigError(
                f"not a Telegram setting: {', '.join(sorted(unknown))}",
                code="UNKNOWN_SETTING",
            )
        raw = self._load()
        old = dict(raw)
        now = datetime.now(UTC).isoformat()

        if "bot_token" in payload:
            token = str(payload.get("bot_token") or "").strip()
            if token:
                self._validate_token_shape(token)
                info = self.bot_lookup(token)  # validates against Telegram
                raw["bot_token"] = self._encrypt(token)
                raw["bot_username"] = str(info.get("username") or "")
                raw["token_set_at"] = now
            else:
                raw["bot_token"] = ""
                raw["bot_username"] = ""

        if "verification_token" in payload:
            token = str(payload.get("verification_token") or "").strip()
            if token:
                self._validate_token_shape(token)
                info = self.bot_lookup(token)
                raw["verification_token"] = self._encrypt(token)
                raw["verification_bot_username"] = str(info.get("username") or "")
            else:
                raw["verification_token"] = ""
                raw["verification_bot_username"] = ""

        if "chat_id" in payload:
            chat = str(payload.get("chat_id") or "").strip()
            if chat and not _CHAT_PATTERN.match(chat):
                raise TelegramConfigError(
                    "the chat id must be a numeric id, for example 123456789",
                    code="TELEGRAM_CHAT_INVALID",
                )
            raw["chat_id"] = chat

        if "verification_enabled" in payload:
            raw["verification_enabled"] = bool(payload.get("verification_enabled"))

        # Enabling the code gate with no bot that can send a code would advertise
        # a protection that cannot run. Refuse it rather than store a half-state.
        if bool(raw.get("verification_enabled")):
            available = (
                self._decrypt(raw.get("verification_token"))
                or self._decrypt(raw.get("bot_token"))
                or self._env["verification_bot_token"]
                or self._env["telegram_bot_token"]
            )
            if not available:
                raise TelegramConfigError(
                    "enabling account verification requires a bot token",
                    code="TELEGRAM_TOKEN_MISSING",
                )

        raw["updated_by"] = str(actor)[:64]
        raw["updated_at"] = now
        self.store.save_key(STORE_KEY, raw, actor=actor)
        self._audit(old, raw, actor)
        return self.apply()

    def reset(self, *, actor: str = "operator") -> dict[str, Any]:
        """Remove the stored overrides and fall back to the deployment values."""

        old = self._load()
        self.store.delete_key(STORE_KEY)
        self.config.telegram_bot_token = SecretStr(self._env["telegram_bot_token"])
        self.config.telegram_chat_id = self._env["telegram_chat_id"]
        self.config.auth_telegram_bot_token = SecretStr(
            self._env["verification_bot_token"]
        )
        self.config.auth_telegram_verification_enabled = self._env[
            "verification_enabled"
        ]
        try:
            self.store.record(
                setting=STORE_KEY,
                old_value=old,
                new_value={"reset": True},
                actor=str(actor)[:64],
                source="api",
                validation="ok",
                detail="telegram settings reset to deployment",
            )
        except Exception:  # auditing must never break the reset
            logger.warning(
                "Telegram reset audit failed",
                extra={"event": "telegram_audit_failed"},
            )
        return self.effective()

    # --- helpers ------------------------------------------------------
    @staticmethod
    def _validate_token_shape(token: str) -> None:
        if not _TOKEN_PATTERN.match(token):
            raise TelegramConfigError(
                "that is not a Telegram bot token (expected a value like 123456:ABC-DEF...)",
                code="TELEGRAM_TOKEN_INVALID",
            )

    def _audit(
        self, old: dict[str, Any], new: dict[str, Any], actor: str
    ) -> None:
        try:
            changed = {
                key: new.get(key)
                for key in new
                if old.get(key) != new.get(key)
            }
            self.store.record(
                setting=STORE_KEY,
                old_value={key: old.get(key) for key in changed},
                new_value=changed,
                actor=str(actor)[:64],
                source="api",
                validation="ok",
                detail="telegram settings updated",
            )
        except Exception:  # auditing is a courtesy, not a control
            logger.warning(
                "Telegram settings audit failed",
                extra={"event": "telegram_audit_failed"},
            )


#: Process-wide instance. ``apply()`` runs at boot so a stored token is live
#: before the first notification or verification attempt.
telegram_settings = TelegramSettings()
