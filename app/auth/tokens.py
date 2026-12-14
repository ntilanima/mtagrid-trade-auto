"""Compact HS256 JSON Web Tokens, stdlib only.

The project already refuses to add a dependency for every small need, and a JWT
for an internal API is three functions: encode, decode, and refuse anything that
is not exactly what we signed.

Deliberate refusals, because each is a known JWT failure mode:

* ``alg`` is never read from the token — HS256 is the only algorithm accepted, so
  ``alg: none`` and algorithm-confusion attacks have nothing to exploit.
* the signature is compared with :func:`hmac.compare_digest`.
* ``exp`` is mandatory; a token without an expiry is rejected.
* ``iat`` may not be more than :data:`CLOCK_SKEW_SECONDS` in the future.
* the payload is a bounded, flat map of short values (no nested objects to smuggle
  authority through).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Mapping
from typing import Any

__all__ = [
    "CLOCK_SKEW_SECONDS",
    "MAX_TOKEN_BYTES",
    "TokenError",
    "decode_token",
    "encode_token",
]

ALGORITHM = "HS256"
CLOCK_SKEW_SECONDS = 60
MAX_TOKEN_BYTES = 4096
_HEADER = {"alg": ALGORITHM, "typ": "JWT"}


class TokenError(ValueError):
    """The token is malformed, tampered with, or expired."""

    def __init__(self, message: str, *, code: str = "TOKEN_INVALID") -> None:
        super().__init__(message)
        self.code = code


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


def _sign(signing_input: bytes, secret: bytes) -> bytes:
    return hmac.new(secret, signing_input, hashlib.sha256).digest()


def encode_token(
    payload: Mapping[str, Any],
    secret: str,
    *,
    lifetime_seconds: int,
    now: int | None = None,
) -> str:
    """Return a signed token whose ``exp`` is ``now + lifetime_seconds``."""

    if not secret:
        raise TokenError("no signing secret is configured", code="TOKEN_NO_SECRET")
    issued = int(now if now is not None else time.time())
    body = {str(key): value for key, value in payload.items()}
    body["iat"] = issued
    body["exp"] = issued + int(lifetime_seconds)
    body.setdefault("jti", secrets.token_urlsafe(12))
    header_b64 = _b64(json.dumps(_HEADER, separators=(",", ":")).encode("utf-8"))
    body_b64 = _b64(json.dumps(body, separators=(",", ":"), default=str).encode("utf-8"))
    signing_input = f"{header_b64}.{body_b64}".encode("ascii")
    signature = _b64(_sign(signing_input, secret.encode("utf-8")))
    token = f"{header_b64}.{body_b64}.{signature}"
    if len(token) > MAX_TOKEN_BYTES:
        raise TokenError("the token would be too large")
    return token


def decode_token(
    token: str,
    secret: str,
    *,
    now: int | None = None,
    leeway_seconds: int = CLOCK_SKEW_SECONDS,
) -> dict[str, Any]:
    """Verify and return the payload, or raise :class:`TokenError`."""

    if not token or not secret:
        raise TokenError("a token and a signing secret are required")
    if len(token) > MAX_TOKEN_BYTES:
        raise TokenError("the token is too large")
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("the token is not a JWS compact serialisation")
    header_b64, body_b64, signature_b64 = parts
    try:
        header = json.loads(_unb64(header_b64))
        payload = json.loads(_unb64(body_b64))
        signature = _unb64(signature_b64)
    except (ValueError, json.JSONDecodeError) as exc:
        raise TokenError("the token is not decodable") from exc
    # The header's algorithm is checked against our fixed choice, never trusted.
    if not isinstance(header, dict) or header.get("alg") != ALGORITHM:
        raise TokenError("only HS256 tokens are accepted", code="TOKEN_ALGORITHM")
    expected = _sign(f"{header_b64}.{body_b64}".encode("ascii"), secret.encode("utf-8"))
    if not hmac.compare_digest(signature, expected):
        raise TokenError("the signature does not match")
    if not isinstance(payload, dict):
        raise TokenError("the payload is not an object")

    current = int(now if now is not None else time.time())
    expiry = payload.get("exp")
    if not isinstance(expiry, (int, float)):
        raise TokenError("the token has no expiry", code="TOKEN_NO_EXPIRY")
    if current > int(expiry) + int(leeway_seconds):
        raise TokenError("the token has expired", code="TOKEN_EXPIRED")
    issued = payload.get("iat")
    if isinstance(issued, (int, float)) and int(issued) > current + leeway_seconds:
        raise TokenError("the token was issued in the future", code="TOKEN_NOT_YET_VALID")
    return payload
