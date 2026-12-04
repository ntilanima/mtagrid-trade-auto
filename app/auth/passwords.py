"""Password hashing with stdlib ``hashlib.scrypt``.

No new dependency enters the tree for this: ``scrypt`` is memory-hard, available
in CPython's standard library, and its parameters are stored *with* each hash so a
future increase can be applied on next login without a migration.

Format::

    scrypt$<n>$<r>$<p>$<base64 salt>$<base64 derived key>

The stored string never contains the password, and verification is constant-time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

__all__ = [
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "PasswordError",
    "hash_password",
    "needs_rehash",
    "verify_password",
]

#: Cost parameters.  n=2**14 with r=8 is ~16 MiB per hash: slow enough to matter
#: for an attacker, fast enough that a login is not noticeable.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 256


class PasswordError(ValueError):
    """The password cannot be accepted at all (too short, too long, empty)."""


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def _validate(password: str) -> str:
    if not isinstance(password, str):
        raise PasswordError("the password must be a string")
    if len(password) < PASSWORD_MIN_LENGTH:
        raise PasswordError(
            f"the password must be at least {PASSWORD_MIN_LENGTH} characters"
        )
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordError(
            f"the password must be at most {PASSWORD_MAX_LENGTH} characters"
        )
    return password


def hash_password(
    password: str,
    *,
    n: int = SCRYPT_N,
    r: int = SCRYPT_R,
    p: int = SCRYPT_P,
    salt: bytes | None = None,
) -> str:
    """Hash ``password`` and return the self-describing string to store."""

    _validate(password)
    salt = salt if salt is not None else secrets.token_bytes(SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=SCRYPT_DKLEN
    )
    return f"scrypt${n}${r}${p}${_b64(salt)}${_b64(derived)}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verification.  A malformed record is a failure, not a crash."""

    if not password or not stored:
        return False
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$", 5)
        if scheme != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(_unb64(hash_b64)),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(derived, _unb64(hash_b64))


def needs_rehash(stored: str) -> bool:
    """True when the record used weaker parameters than the current defaults."""

    try:
        scheme, n, r, p, _salt, _hash = stored.split("$", 5)
    except (ValueError, AttributeError):
        return True
    if scheme != "scrypt":
        return True
    return (int(n), int(r), int(p)) != (SCRYPT_N, SCRYPT_R, SCRYPT_P)
