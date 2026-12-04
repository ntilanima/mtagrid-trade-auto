"""Encrypted credential storage for trading accounts.

Broker passwords and OAuth tokens must not sit in a database column as text, and
they must never travel back out through the API.  This module is the only place
that turns a credential payload into something durable and back again.

Design rules
------------
* **Authenticated encryption.** Fernet (AES-CBC + HMAC-SHA256) from
  ``cryptography``.  No hand-rolled construction, no unauthenticated mode.
* **Key from the environment only.** ``CREDENTIAL_ENCRYPTION_KEY``; a previous
  key may be supplied for a rotation window.  The key never enters the database,
  a log line or an API response.
* **Fail closed.**  With no key configured, :meth:`CredentialCipher.from_settings`
  raises instead of falling back to a development key: a silently weak key is
  worse than a refused write.
* **Rotation aware.**  Decryption tries the current key, then the previous one,
  so rotating a key does not orphan existing accounts.
* **Small surface.**  A payload is a flat ``str -> str`` map with a size limit;
  nested objects, lists and non-string values are rejected.

The ciphertext is stored with a version prefix so a future format change can be
detected rather than guessed.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings, settings

__all__ = [
    "CREDENTIAL_FIELDS",
    "TOKEN_PREFIX",
    "CredentialCipher",
    "CredentialDecryptionError",
    "CredentialError",
    "CredentialKeyMissing",
    "CredentialPayloadError",
    "describe_fields",
    "generate_key",
    "mask_value",
]

logger = logging.getLogger(__name__)

#: Stored format marker.  Bump it (and teach :meth:`CredentialCipher.decrypt`
#: the old form) before changing the envelope.
TOKEN_PREFIX = "mgc1:"

#: Hard ceiling for one credential payload.  A broker credential set is a
#: handful of short strings; anything larger is a mistake or an attack.
MAX_PAYLOAD_BYTES = 8_192
MAX_FIELD_NAME = 64
MAX_FIELD_VALUE = 4_096

#: Fields accepted per broker.  A typo is rejected instead of stored, because a
#: silently ignored password looks exactly like a wrong one at connect time.
CREDENTIAL_FIELDS: dict[str, tuple[str, ...]] = {
    "ctrader": (
        "client_id",
        "client_secret",
        "access_token",
        "refresh_token",
        "account_id",
        # Token metadata, stored with the secret so a refresh is auditable and
        # an expired token is never used silently.
        "token_type",
        "expires_at",
    ),
    "mt5": (
        "login",
        "password",
        "server",
    ),
}


class CredentialError(RuntimeError):
    """Base class for credential failures.  Carries a stable machine code."""

    code = "CREDENTIAL_ERROR"


class CredentialKeyMissing(CredentialError):
    """No encryption key is configured, so nothing may be stored."""

    code = "CREDENTIAL_KEY_MISSING"


class CredentialDecryptionError(CredentialError):
    """The stored value cannot be read with the configured key(s)."""

    code = "CREDENTIAL_DECRYPT_FAILED"


class CredentialPayloadError(CredentialError):
    """The payload is not a flat, bounded map of short strings."""

    code = "CREDENTIAL_PAYLOAD_INVALID"


def generate_key() -> str:
    """A fresh URL-safe base64 32-byte key, suitable for the environment."""

    return Fernet.generate_key().decode("ascii")


def _decode_key(raw: str, *, name: str) -> bytes:
    """Validate and normalise one configured key."""

    text = (raw or "").strip()
    if not text:
        raise CredentialKeyMissing(
            "CREDENTIAL_ENCRYPTION_KEY is not set; account credentials cannot be "
            "stored or read. Generate one with "
            "`python -m app.credentials.cipher --generate`."
        )
    try:
        decoded = base64.urlsafe_b64decode(text.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise CredentialError(f"{name} is not a valid URL-safe base64 key") from exc
    if len(decoded) != 32:
        raise CredentialError(
            f"{name} must decode to 32 bytes (a Fernet key), got {len(decoded)}"
        )
    return text.encode("ascii")


def _validate_payload(payload: Mapping[str, Any]) -> dict[str, str]:
    if not isinstance(payload, Mapping):
        raise CredentialPayloadError("credentials must be an object of field/value strings")
    cleaned: dict[str, str] = {}
    total = 0
    for raw_key, raw_value in payload.items():
        key = str(raw_key).strip().lower()
        if not key or len(key) > MAX_FIELD_NAME:
            raise CredentialPayloadError(
                f"field names must be 1-{MAX_FIELD_NAME} characters"
            )
        if not key.replace("_", "").isalnum():
            raise CredentialPayloadError(
                f"field {key!r} may only contain letters, digits and underscores"
            )
        if not isinstance(raw_value, str):
            raise CredentialPayloadError(
                f"field {key!r} must be a string; numbers are quoted, secrets are never nested"
            )
        value = raw_value.strip()
        if not value:
            raise CredentialPayloadError(f"field {key!r} must not be empty")
        if len(value) > MAX_FIELD_VALUE:
            raise CredentialPayloadError(
                f"field {key!r} is longer than {MAX_FIELD_VALUE} characters"
            )
        total += len(key) + len(value)
        cleaned[key] = value
    if not cleaned:
        raise CredentialPayloadError("at least one credential field is required")
    if total > MAX_PAYLOAD_BYTES:
        raise CredentialPayloadError(
            f"credential payload is larger than {MAX_PAYLOAD_BYTES} bytes"
        )
    return cleaned


def mask_value(value: str) -> str:
    """``****abcd`` — never the value, only enough to recognise it."""

    text = (value or "").strip()
    if not text:
        return ""
    if len(text) <= 4:
        return "****"
    return f"****{text[-4:]}"


def describe_fields(payload: Mapping[str, Any]) -> list[str]:
    """Field *names* only — safe to store next to the ciphertext."""

    return sorted({str(key).strip().lower() for key in payload})


@dataclass(frozen=True)
class CredentialCipher:
    """Encrypt and decrypt one account's credential payload."""

    key: bytes
    previous: bytes | None = None

    # --- construction -------------------------------------------------
    @classmethod
    def from_settings(cls, config: Settings | None = None) -> "CredentialCipher":
        """Build the cipher from the deployment environment, or refuse."""

        cfg = config or settings
        key = _decode_key(
            cfg.credential_encryption_key.get_secret_value(),
            name="CREDENTIAL_ENCRYPTION_KEY",
        )
        previous_text = cfg.credential_encryption_key_previous.get_secret_value().strip()
        previous = (
            _decode_key(previous_text, name="CREDENTIAL_ENCRYPTION_KEY_PREVIOUS")
            if previous_text
            else None
        )
        if previous is not None and previous == key:
            raise CredentialError(
                "CREDENTIAL_ENCRYPTION_KEY_PREVIOUS must differ from the current key"
            )
        return cls(key=key, previous=previous)

    @classmethod
    def for_testing(cls) -> "CredentialCipher":
        """A throwaway cipher for tests, never for a deployment."""

        return cls(key=Fernet.generate_key())

    # --- diagnostics --------------------------------------------------
    @property
    def fingerprint(self) -> str:
        """Short, non-reversible label so an operator can match a key to a run.

        It is a SHA-256 prefix of a 32-byte random key: published to confirm
        *which* key is loaded, never to help recover one.
        """

        return hashlib.sha256(self.key).hexdigest()[:8]

    # --- crypto -------------------------------------------------------
    def encrypt(self, payload: Mapping[str, Any]) -> str:
        """Return ``mgc1:<token>`` for a validated payload."""

        cleaned = _validate_payload(payload)
        body = json.dumps(cleaned, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if len(body) > MAX_PAYLOAD_BYTES:
            raise CredentialPayloadError("credential payload is too large")
        token = Fernet(self.key).encrypt(body).decode("ascii")
        return f"{TOKEN_PREFIX}{token}"

    def decrypt(self, stored: str) -> dict[str, str]:
        """Read a stored value, trying the previous key during a rotation."""

        if not stored:
            raise CredentialDecryptionError("no stored credential value")
        if not stored.startswith(TOKEN_PREFIX):
            raise CredentialDecryptionError(
                "stored credential is not in a recognised format; it was not "
                "written by this build"
            )
        token = stored[len(TOKEN_PREFIX) :].encode("ascii", "ignore")
        keys = [self.key] + ([self.previous] if self.previous else [])
        last_error: Exception | None = None
        for key in keys:
            try:
                raw = Fernet(key).decrypt(token)
            except InvalidToken as exc:
                last_error = exc
                continue
            try:
                decoded = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:  # pragma: no cover
                raise CredentialDecryptionError("decrypted payload is not JSON") from exc
            if not isinstance(decoded, dict):  # pragma: no cover
                raise CredentialDecryptionError("decrypted payload is not an object")
            return {str(k): str(v) for k, v in decoded.items()}
        logger.warning(
            "Credential decryption failed for the configured key set",
            extra={
                "event": "credential_decrypt_failed",
                "key_fingerprint": self.fingerprint,
            },
        )
        raise CredentialDecryptionError(
            "the stored credential cannot be decrypted with the configured key(s); "
            "restore the previous key or re-enter the credentials"
        ) from last_error


def _main() -> int:  # pragma: no cover - operator utility
    """``python -m app.credentials.cipher --generate``."""

    import sys

    if "--generate" in sys.argv:
        print(generate_key())
        return 0
    if "--fingerprint" in sys.argv:
        try:
            print(CredentialCipher.from_settings().fingerprint)
        except CredentialError as exc:
            print(f"{exc.code}: {exc}")
            return 1
        return 0
    print(__doc__)
    print("Usage: python -m app.credentials.cipher [--generate|--fingerprint]")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
