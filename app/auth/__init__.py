"""Authentication for MtaaGrid Auto: users, devices, tokens.

The platform shipped for months with a single API key, which is fine for a laptop
and wrong for a phone: a mobile client must not hold deployment-level authority.
This package adds a second, narrower credential:

* a **user** (email, scrypt password hash, role),
* a **device** (registered once, revocable, so a lost phone is one row),
* a short-lived **access token** (HS256 JWT) and a rotating **refresh token**
  (opaque, stored only as a hash).

The API key remains valid and unchanged for server-to-server use. Nothing here
can enable live trading: authentication decides *who* is calling, never *what the
platform is allowed to do*.
"""

from __future__ import annotations

from app.auth.passwords import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    PasswordError,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.tokens import TokenError, decode_token, encode_token

__all__ = [
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "PasswordError",
    "TokenError",
    "decode_token",
    "encode_token",
    "hash_password",
    "needs_rehash",
    "verify_password",
]
