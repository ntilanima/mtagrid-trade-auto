"""Authentication: hashing, tokens, and the session lineage.

No broker, no network: these tests drive the real service against a real SQLite
schema, which is the same thing the application does.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from app.auth import (
    PasswordError,
    TokenError,
    decode_token,
    encode_token,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.service import AuthError, AuthService
from app.config import Settings, settings

PASSWORD = "a-long-enough-password"
SECRET = "k" * 48


@pytest.fixture()
def auth(monkeypatch) -> AuthService:
    """A service wired to the test schema with users enabled."""

    monkeypatch.setattr(settings, "auth_users_enabled", True)
    monkeypatch.setattr(settings, "auth_jwt_secret", SecretStr(SECRET))
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "auth_access_token_seconds", 900)
    monkeypatch.setattr(settings, "auth_refresh_token_days", 7)
    monkeypatch.setattr(settings, "auth_max_failed_logins", 3)
    monkeypatch.setattr(settings, "auth_lockout_minutes", 5)
    return AuthService(settings)


# --- passwords --------------------------------------------------------------
def test_a_password_hash_never_contains_the_password():
    stored = hash_password(PASSWORD)

    assert stored.startswith("scrypt$")
    assert PASSWORD not in stored
    assert stored.count("$") == 5


def test_verification_is_exact():
    stored = hash_password(PASSWORD)

    assert verify_password(PASSWORD, stored) is True
    assert verify_password(PASSWORD + "x", stored) is False
    assert verify_password("", stored) is False


def test_two_hashes_of_the_same_password_differ():
    """A per-hash salt, so a stolen table cannot be attacked once for all rows."""

    assert hash_password(PASSWORD) != hash_password(PASSWORD)


def test_a_malformed_hash_is_a_failure_not_a_crash():
    for bad in ("", "not-a-hash", "scrypt$x$y$z", "bcrypt$1$2$3$4$5"):
        assert verify_password(PASSWORD, bad) is False


def test_a_short_password_is_refused():
    with pytest.raises(PasswordError):
        hash_password("short")


def test_rehash_is_requested_when_the_parameters_are_weaker():
    weaker = hash_password(PASSWORD, n=2**12)

    assert needs_rehash(weaker) is True
    assert needs_rehash(hash_password(PASSWORD)) is False


# --- tokens -----------------------------------------------------------------
def test_a_token_round_trips():
    token = encode_token({"sub": "u1", "role": "viewer"}, SECRET, lifetime_seconds=60)

    payload = decode_token(token, SECRET)
    assert payload["sub"] == "u1"
    assert payload["exp"] > payload["iat"]


def test_a_tampered_payload_is_refused():
    token = encode_token({"sub": "u1", "role": "viewer"}, SECRET, lifetime_seconds=60)
    header, _body, signature = token.split(".")

    forged = encode_token({"sub": "u1", "role": "admin"}, SECRET, lifetime_seconds=60)
    _h, forged_body, _s = forged.split(".")
    with pytest.raises(TokenError):
        decode_token(f"{header}.{forged_body}.{signature}", SECRET)


def test_another_secret_is_refused():
    token = encode_token({"sub": "u1"}, SECRET, lifetime_seconds=60)

    with pytest.raises(TokenError):
        decode_token(token, "different-secret-value")


def test_an_expired_token_is_refused():
    token = encode_token({"sub": "u1"}, SECRET, lifetime_seconds=60, now=1000)

    with pytest.raises(TokenError) as excinfo:
        decode_token(token, SECRET, now=1000 + 3600)
    assert excinfo.value.code == "TOKEN_EXPIRED"


def test_algorithm_none_is_refused():
    """The classic JWT bypass: a header claiming no signature at all."""

    import base64
    import json

    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "none", "typ": "JWT"}).encode()
    ).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps({"sub": "u1", "exp": 9e9}).encode())
    body = body.rstrip(b"=").decode()

    with pytest.raises(TokenError):
        decode_token(f"{header}.{body}.", SECRET)


def test_a_token_without_expiry_is_refused():
    import base64
    import hashlib
    import hmac
    import json

    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).rstrip(b"=")
    body = base64.urlsafe_b64encode(json.dumps({"sub": "u1"}).encode()).rstrip(b"=")
    signing = header + b"." + body
    signature = base64.urlsafe_b64encode(
        hmac.new(SECRET.encode(), signing, hashlib.sha256).digest()
    ).rstrip(b"=")

    with pytest.raises(TokenError) as excinfo:
        decode_token(b".".join([header, body, signature]).decode(), SECRET)
    assert excinfo.value.code == "TOKEN_NO_EXPIRY"
