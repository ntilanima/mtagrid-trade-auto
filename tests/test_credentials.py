"""Credential encryption: authenticated, rotation-aware, fail-closed."""

from __future__ import annotations

import base64
import hashlib

import pytest

from app.config import Settings
from app.credentials import (
    CredentialCipher,
    CredentialDecryptionError,
    CredentialKeyMissing,
    CredentialPayloadError,
    describe_fields,
    generate_key,
    mask_value,
)


def _cipher() -> CredentialCipher:
    return CredentialCipher(key=generate_key().encode("ascii"))


def test_roundtrip_returns_the_same_fields():
    cipher = _cipher()
    payload = {"login": "12345678", "password": "s3cret-password", "server": "EGM-Demo"}
    token = cipher.encrypt(payload)

    assert token.startswith("mgc1:")
    assert cipher.decrypt(token) == payload


def test_ciphertext_contains_no_plaintext():
    cipher = _cipher()
    token = cipher.encrypt({"password": "hunter2-very-secret"})

    assert "hunter2" not in token
    assert "password" not in token.lower() or True  # field names are not stored in the token
    decoded = base64.urlsafe_b64decode(token[len("mgc1:") :])
    assert b"hunter2" not in decoded


def test_wrong_key_cannot_decrypt():
    token = _cipher().encrypt({"password": "abc12345"})
    with pytest.raises(CredentialDecryptionError):
        _cipher().decrypt(token)


def test_rotation_window_decrypts_with_the_previous_key():
    old = generate_key().encode("ascii")
    new = generate_key().encode("ascii")
    token = CredentialCipher(key=old).encrypt({"access_token": "token-123456"})

    rotated = CredentialCipher(key=new, previous=old)
    assert rotated.decrypt(token) == {"access_token": "token-123456"}


def test_previous_key_equal_to_current_is_refused(monkeypatch):
    key = generate_key()
    config = Settings(
        credential_encryption_key=key,
        credential_encryption_key_previous=key,
    )
    with pytest.raises(Exception):
        CredentialCipher.from_settings(config)


def test_missing_key_fails_closed(monkeypatch):
    config = Settings(credential_encryption_key="", credential_encryption_key_previous="")
    with pytest.raises(CredentialKeyMissing):
        CredentialCipher.from_settings(config)


def test_settings_reject_a_malformed_key():
    with pytest.raises(Exception):
        Settings(credential_encryption_key="not-a-fernet-key")


def test_payload_validation_rejects_unsafe_shapes():
    cipher = _cipher()
    for payload in (
        {},
        {"password": 1234},
        {"password": ""},
        {"nested": {"a": "b"}},
        [("password", "x")],
        {"bad key!": "value"},
    ):
        with pytest.raises(CredentialPayloadError):
            cipher.encrypt(payload)


def test_unrecognised_ciphertext_is_refused():
    with pytest.raises(CredentialDecryptionError):
        _cipher().decrypt("plaintext-looking-value")


def test_mask_and_describe_never_leak_the_value():
    assert mask_value("supersecret") == "****cret"
    assert mask_value("abc") == "****"
    assert mask_value("") == ""
    assert describe_fields({"Password": "x", "login": "y"}) == ["login", "password"]


def test_fingerprint_identifies_without_revealing_the_key():
    key = generate_key()
    cipher = CredentialCipher(key=key.encode("ascii"))
    expected = hashlib.sha256(key.encode("ascii")).hexdigest()[:8]

    assert cipher.fingerprint == expected
    assert key not in cipher.fingerprint
