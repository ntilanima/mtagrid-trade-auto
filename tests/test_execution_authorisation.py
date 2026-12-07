"""M1 — the executor verifies an authorisation it did not create.

Before M1 the risk decision and the order were the same event in the same object: no
artefact existed that a supervisor could issue and an executor could check. These tests
pin the twelve checks from the milestone, one refusal code at a time, plus the
properties that make the artefact worth having: the signature covers every bound field,
expiry is enforced with clock tolerance, and a token is single-use.

The suite also proves the *negative* direction that matters most: a token that matches
nothing is refused, and no input turns a refusal into a submission.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.execution.authorisation_token import (
    AuthorisationError,
    AuthorisationExpectation,
    AuthorisationRequest,
    ExecutionAuthorisationAuthority,
    ExecutionAuthorisationToken,
    InMemoryConsumptionRegistry,
    verify_authorisation,
)

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
ACCOUNT = "11111111-2222-3333-4444-555555555555"


def authority() -> ExecutionAuthorisationAuthority:
    """A deterministic issuer: the same key every run, no deployment secret needed."""

    key = Ed25519PrivateKey.from_private_bytes(b"\x07" * 32)
    return ExecutionAuthorisationAuthority(issued_by="SUPERVISOR", private_key=key)


def request(**overrides) -> AuthorisationRequest:
    values = dict(
        account_id=ACCOUNT,
        broker="ctrader",
        environment="demo",
        instrument="EURUSD",
        direction="BUY",
        volume=0.10,
        client_order_id="coid-abc123",
        stop_price=1.08320,
        target_price=1.09110,
        max_spread_pips=1.8,
        cycle_id="cycle-1",
        evidence={"proposal_id": "p-1", "risk_decision_id": "r-1"},
    )
    values.update(overrides)
    return AuthorisationRequest(**values)


def expectation(**overrides) -> AuthorisationExpectation:
    values = dict(
        account_id=ACCOUNT,
        broker="ctrader",
        environment="demo",
        instrument="EURUSD",
        direction="BUY",
        volume=0.10,
        client_order_id="coid-abc123",
        stop_price=1.08320,
        target_price=1.09110,
        max_spread_pips=1.8,
    )
    values.update(overrides)
    return AuthorisationExpectation(**values)


def token(**overrides) -> ExecutionAuthorisationToken:
    return authority().issue(request(**overrides), now=NOW)


def check(token_value, **overrides):
    return verify_authorisation(
        token_value,
        expectation(**overrides),
        public_key=authority().public_key,
        now=NOW + timedelta(seconds=1),
    )


# --- the happy path ---------------------------------------------------------
def test_a_matching_authorisation_is_accepted():
    verdict = check(token())

    assert verdict.ok is True, verdict.code
    assert verdict.code == "AUTHORISED"
    assert verdict.authz_id
    assert verdict.detail["cycle_id"] == "cycle-1"
    assert verdict.detail["issued_by"] == "SUPERVISOR"


def test_a_mapping_is_parsed_strictly_and_still_verifies():
    assert check(token().to_dict()).ok is True


# --- 0/1: presence and signature -------------------------------------------
def test_no_authorisation_at_all_is_refused():
    verdict = check(None)

    assert verdict.ok is False
    assert verdict.code == "AUTHORISATION_MALFORMED"


def test_an_unsigned_token_is_refused_before_anything_else():
    unsigned = token().to_dict()
    unsigned["signature"] = ""

    assert check(unsigned).code == "AUTHORISATION_UNSIGNED"


def test_a_signature_from_another_key_is_refused():
    other = ExecutionAuthorisationAuthority(
        private_key=Ed25519PrivateKey.from_private_bytes(b"\x09" * 32)
    )
    assert check(other.issue(request(), now=NOW)).code == "AUTHORISATION_BAD_SIGNATURE"


@pytest.mark.parametrize(
    "field,value",
    [
        ("account_id", "99999999-2222-3333-4444-555555555555"),
        ("broker", "mt5"),
        ("environment", "live"),
        ("instrument", "GBPUSD"),
        ("direction", "SELL"),
        ("volume", 1.00),
        ("stop_price", 1.08000),
        ("target_price", 1.10000),
        ("client_order_id", "coid-other"),
        ("expires_at", "2026-12-07T12:00:20+00:00"),
    ],
)
def test_altering_any_signed_field_breaks_the_signature(field, value):
    """Every bound field must be covered, or "verified" means nothing."""

    tampered = token().to_dict()
    tampered[field] = value

    verdict = check(tampered)

    assert verdict.ok is False
    assert verdict.code == "AUTHORISATION_BAD_SIGNATURE", verdict.code


def test_an_unknown_field_is_a_malformed_authorisation():
    payload = token().to_dict()
    payload["volume_override"] = 5.0

    assert check(payload).code == "AUTHORISATION_MALFORMED"


# --- 2: expiry --------------------------------------------------------------
def test_an_expired_authorisation_is_refused():
    expired = authority().issue(request(ttl_seconds=10), now=NOW)

    verdict = verify_authorisation(
        expired,
        expectation(),
        public_key=authority().public_key,
        now=NOW + timedelta(seconds=30),
    )

    assert verdict.code == "AUTHORISATION_EXPIRED"


def test_clock_skew_within_tolerance_is_not_a_refusal():
    fresh = authority().issue(request(ttl_seconds=10), now=NOW)

    verdict = verify_authorisation(
        fresh,
        expectation(),
        public_key=authority().public_key,
        now=NOW + timedelta(seconds=10.5),
    )

    assert verdict.ok is True, verdict.code


def test_a_token_from_the_future_is_refused():
    future = authority().issue(request(), now=NOW + timedelta(minutes=5))

    verdict = verify_authorisation(
        future, expectation(), public_key=authority().public_key, now=NOW
    )

    assert verdict.code == "AUTHORISATION_NOT_YET_VALID"


def test_a_long_lived_authorisation_cannot_be_issued():
    with pytest.raises(AuthorisationError) as caught:
        authority().issue(request(ttl_seconds=3600), now=NOW)

    assert caught.value.code == "AUTHORISATION_TTL_INVALID"



# --- 3: single use ----------------------------------------------------------
def test_an_authorisation_can_be_consumed_exactly_once():
    registry = InMemoryConsumptionRegistry()
    issued = token()

    first = verify_authorisation(
        issued,
        expectation(),
        public_key=authority().public_key,
        now=NOW + timedelta(seconds=1),
        registry=registry,
        consume=True,
    )
    second = verify_authorisation(
        issued,
        expectation(),
        public_key=authority().public_key,
        now=NOW + timedelta(seconds=2),
        registry=registry,
        consume=True,
    )

    assert first.ok is True
    assert second.ok is False
    assert second.code == "AUTHORISATION_ALREADY_CONSUMED"


def test_a_refused_authorisation_does_not_burn_the_token():
    """A mismatch must be re-submittable once corrected; only success consumes."""

    registry = InMemoryConsumptionRegistry()
    issued = token()

    refused = verify_authorisation(
        issued,
        expectation(volume=0.5),
        public_key=authority().public_key,
        now=NOW + timedelta(seconds=1),
        registry=registry,
        consume=True,
    )
    accepted = verify_authorisation(
        issued,
        expectation(),
        public_key=authority().public_key,
        now=NOW + timedelta(seconds=2),
        registry=registry,
        consume=True,
    )

    assert refused.code == "AUTHORISATION_WRONG_VOLUME"
    assert accepted.ok is True


# --- 4–10: the bound identities and parameters ------------------------------
@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"account_id": "someone-else"}, "AUTHORISATION_WRONG_ACCOUNT"),
        ({"broker": "mt5"}, "AUTHORISATION_WRONG_BROKER"),
        ({"environment": "live"}, "AUTHORISATION_WRONG_ENVIRONMENT"),
        ({"instrument": "GBPUSD"}, "AUTHORISATION_WRONG_INSTRUMENT"),
        ({"direction": "SELL"}, "AUTHORISATION_WRONG_DIRECTION"),
        ({"volume": 0.11}, "AUTHORISATION_WRONG_VOLUME"),
        ({"stop_price": 1.08300}, "AUTHORISATION_WRONG_STOP"),
        ({"target_price": 1.09200}, "AUTHORISATION_WRONG_TARGET"),
        ({"client_order_id": "coid-other"}, "AUTHORISATION_WRONG_CLIENT_ID"),
    ],
)
def test_each_binding_mismatch_has_its_own_code(overrides, expected):
    verdict = check(token(), **overrides)

    assert verdict.ok is False
    assert verdict.code == expected


def test_an_order_without_a_stop_cannot_match_an_authorisation_that_bound_one():
    """A missing stop is a mismatch, not a wildcard."""

    verdict = check(token(), stop_price=None, target_price=1.09110)

    assert verdict.code == "AUTHORISATION_WRONG_STOP"


# --- 11–12: the world changed between issue and submission -----------------
def test_a_kill_switch_engaged_after_issue_refuses_the_authorisation():
    verdict = check(token(), kill_switch_halted=True)

    assert verdict.code == "AUTHORISATION_KILL_SWITCH"


def test_a_withdrawn_permission_refuses_the_authorisation():
    assert check(token(), permitted=False).code == "AUTHORISATION_NOT_PERMITTED"


def test_an_unavailable_audit_trail_refuses_the_authorisation():
    verdict = verify_authorisation(
        token(),
        expectation(audit_available=False),
        public_key=authority().public_key,
        now=NOW + timedelta(seconds=1),
    )

    assert verdict.code == "AUTHORISATION_AUDIT_UNAVAILABLE"


# --- properties of the artefact itself -------------------------------------
def test_the_token_carries_the_evidence_references_not_the_decision():
    #: Issued now, so ``describe`` reports liveness against the real clock rather than
    #: against the fixed moment the other tests use.
    issued = authority().issue(request(), now=datetime.now(timezone.utc))
    described = issued.describe()

    assert described["expired"] is False
    assert described["evidence_keys"] == ["proposal_id", "risk_decision_id"]
    # A console-safe summary must not carry the signature.
    assert "signature" not in described



def test_two_authorisations_for_the_same_order_are_still_distinct():
    first, second = token(), token()

    assert first.authz_id != second.authz_id
    assert first.signature != second.signature
    assert check(first).ok is True and check(second).ok is True

