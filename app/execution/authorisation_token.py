"""Short-lived, single-use, signed execution authorisation (M1).

Why this module exists
----------------------
Before M1, "the risk gate approved this" and "an order was sent" were the same
event inside the same object. There was no artefact a supervisor could issue and an
executor could *verify*: whoever held the engine could submit anything the gate
accepted. That is the audit's P0-4, and it is why a multi-agent design could not be
built safely on top of the existing code.

This module is the missing seam. The orchestration layer is the only issuer; the
executor is a verifier that refuses on any mismatch. The authorisation binds:

``authz_id · cycle_id · account_id · broker · environment · instrument · direction ·
volume · stop_price · target_price · max_spread_pips · client_order_id · issued_by ·
issued_at · expires_at · evidence · signature``

Design decisions worth stating
-----------------------------
* **Ed25519, not HMAC.** A MAC proves that the holder of a shared key produced the
  bytes — which is what we are trying to stop being sufficient. The issuer signs with
  a private key; the verifier holds only the public key. Both derive from a deployment
  secret, so no new key management is required, but the code separation is real and an
  out-of-process executor can verify with the public half alone.
* **Fail closed on every ambiguity.** An unparsable token, an unknown field, clock
  skew, a missing signature — each is a refusal with a stable code, never a pass.
* **Single use is not stored here.** Durability already exists: the execution ledger
  reserves ``(broker, client_order_id)`` under a unique constraint *before* the broker
  is contacted (`app/execution/state.py`). This module binds the authorisation to that
  ``client_order_id``, so consuming the token and reserving the order are one atomic
  step in a table that already guards duplicates.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Protocol

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.broker.errors import BrokerError
from app.config import Settings, settings

__all__ = [
    "AUTHORISATION_DEFAULT_TTL_SECONDS",
    "AuthorisationError",
    "AuthorisationExpectation",
    "AuthorisationRequest",
    "AuthorisationVerdict",
    "ExecutionAuthorisationAuthority",
    "ExecutionAuthorisationToken",
    "InMemoryConsumptionRegistry",
    "verify_authorisation",
]

logger = logging.getLogger(__name__)

#: A trading cycle is seconds long. Thirty seconds is long enough for a submission
#: and short enough that a leaked token is not a standing permission.
AUTHORISATION_DEFAULT_TTL_SECONDS = 30

#: Clock tolerance for ``issued_at``/``expires_at``. Machines drift; a token must not
#: be refused for being 400 ms "early" by the machine that signed it.
CLOCK_SKEW_SECONDS = 2.0

_VOLUME_TOLERANCE = 1e-6
_PRICE_TOLERANCE = 1e-9

#: A deployment with no secret at all (a test, the simulated terminal) still needs
#: *one* key per process: a fresh key per call would mean the issuer and the verifier
#: could never agree, and every order would be refused with a bad signature. This cache
#: is process-scoped by design, and ``_derive_key`` warns when it is used.
_EPHEMERAL_KEY: Ed25519PrivateKey | None = None
_EPHEMERAL_WARNED = False



class AuthorisationError(BrokerError):
    """A malformed, unsigned or otherwise unusable authorisation."""

    code = "AUTHORISATION_INVALID"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _canonical(payload: Mapping[str, Any]) -> bytes:
    """Deterministic bytes for signing: sorted keys, compact, floats normalised.

    ``json.dumps(sort_keys=True)`` is not enough on its own — two spellings of the
    same float (``0.1`` vs ``0.10000000000000001``) would sign differently and an
    honest token would be refused. Floats are quantised before serialisation.
    """

    def normalise(value: Any) -> Any:
        if isinstance(value, float):
            # 1e-9 is finer than any pip and stable across platforms.
            return round(value, 9)
        if isinstance(value, Mapping):
            return {str(key): normalise(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [normalise(item) for item in value]
        return value

    return json.dumps(
        normalise(payload), sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")


def _derive_key(config: Settings | None = None) -> Ed25519PrivateKey:
    """The deployment's authorisation key, derived from a secret already held.

    ``EXECUTION_AUTHZ_KEY`` wins when set, so a deployment can pin a stable key;
    otherwise the key derives from the credential-encryption secret, then the JWT
    secret. A deployment with none of them gets an ephemeral per-process key: it can
    still issue and verify (a test, the simulated terminal), and the warning says so
    rather than pretending persistence.
    """

    cfg = config or settings
    material = ""
    for attribute in (
        "execution_authz_key",
        "credential_encryption_key",
        "auth_jwt_secret",
    ):
        value = getattr(cfg, attribute, None)
        text = value.get_secret_value() if hasattr(value, "get_secret_value") else value
        if str(text or "").strip():
            material = str(text).strip()
            break

    if not material:  # pragma: no cover - only a secret-less dev/test process
        global _EPHEMERAL_KEY, _EPHEMERAL_WARNED
        if _EPHEMERAL_KEY is None:
            _EPHEMERAL_KEY = Ed25519PrivateKey.generate()
        if not _EPHEMERAL_WARNED:
            _EPHEMERAL_WARNED = True
            logger.warning(
                "No deployment secret is available for execution authorisations; one "
                "ephemeral in-process key is in use, so tokens verify inside this "
                "process only and will not survive a restart",
                extra={"event": "authz_key_ephemeral"},
            )
        return _EPHEMERAL_KEY


    seed = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"mtaagrid-execution-authz-v1",
        info=b"ed25519-signing-key",
    ).derive(material.encode("utf-8"))
    return Ed25519PrivateKey.from_private_bytes(seed)


@dataclass(frozen=True)
class AuthorisationRequest:
    """What the orchestration layer asks to authorise.

    Every field is a *decision input*: the issuer does not verify these, it binds
    them. Verification happens in :func:`verify_authorisation`, against what the
    executor is about to do.
    """

    account_id: str
    broker: str
    environment: str
    instrument: str
    direction: str
    volume: float
    client_order_id: str
    stop_price: float | None = None
    target_price: float | None = None
    max_spread_pips: float | None = None
    cycle_id: str = ""
    evidence: Mapping[str, Any] = field(default_factory=dict)
    ttl_seconds: float = AUTHORISATION_DEFAULT_TTL_SECONDS


@dataclass(frozen=True)
class AuthorisationExpectation:
    """What the executor is about to do, for comparison with the token."""

    account_id: str
    broker: str
    environment: str
    instrument: str
    direction: str
    volume: float
    client_order_id: str
    stop_price: float | None = None
    target_price: float | None = None
    max_spread_pips: float | None = None
    #: Re-checked here so a token cannot outlive a halt or a permission change.
    kill_switch_halted: bool = False
    permitted: bool = True
    audit_available: bool = True


@dataclass(frozen=True)
class AuthorisationVerdict:
    ok: bool
    code: str = "AUTHORISED"
    message: str = ""
    authz_id: str = ""
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "code": self.code,
            "message": self.message,
            "authz_id": self.authz_id,
            "detail": dict(self.detail or {}),
        }


class ConsumptionRegistry(Protocol):
    """Single-use bookkeeping for tokens that never reach the order ledger."""

    def consume(self, authz_id: str, client_order_id: str) -> bool: ...

    def consumed(self, authz_id: str) -> bool: ...


class InMemoryConsumptionRegistry:
    """Process-local single use — tests and the simulated terminal only.

    A real deployment gets durability from ``execution_records``' unique
    ``(broker, client_order_id)`` constraint; this class exists so the token layer can
    be exercised without a database, and this docstring says which is which.
    """

    def __init__(self) -> None:
        self._seen: dict[str, str] = {}

    def consume(self, authz_id: str, client_order_id: str) -> bool:
        key = (authz_id or "").strip()
        if not key or key in self._seen:
            return False
        self._seen[key] = client_order_id
        return True

    def consumed(self, authz_id: str) -> bool:
        return (authz_id or "").strip() in self._seen



#: Fields that travel inside the signature. Anything not in this tuple is not bound,
#: so the tuple is the contract: adding a field without adding it here would leave it
#: unverified, which is a silent hole.
_SIGNED_FIELDS = (
    "authz_id",
    "cycle_id",
    "account_id",
    "broker",
    "environment",
    "instrument",
    "direction",
    "volume",
    "stop_price",
    "target_price",
    "max_spread_pips",
    "client_order_id",
    "issued_by",
    "issued_at",
    "expires_at",
    "evidence",
)


@dataclass(frozen=True)
class ExecutionAuthorisationToken:
    """One authorisation. Immutable, serialisable, verifiable."""

    authz_id: str
    cycle_id: str
    account_id: str
    broker: str
    environment: str
    instrument: str
    direction: str
    volume: float
    client_order_id: str
    issued_by: str
    issued_at: datetime
    expires_at: datetime
    stop_price: float | None = None
    target_price: float | None = None
    max_spread_pips: float | None = None
    evidence: Mapping[str, Any] = field(default_factory=dict)
    signature: str = ""

    # --- serialisation ---------------------------------------------------
    def payload(self) -> dict:
        """The signed payload. ``signature`` is deliberately absent."""

        return {
            "authz_id": self.authz_id,
            "cycle_id": self.cycle_id,
            "account_id": self.account_id,
            "broker": self.broker,
            "environment": self.environment,
            "instrument": self.instrument,
            "direction": self.direction,
            "volume": float(self.volume),
            "stop_price": None if self.stop_price is None else float(self.stop_price),
            "target_price": (
                None if self.target_price is None else float(self.target_price)
            ),
            "max_spread_pips": (
                None if self.max_spread_pips is None else float(self.max_spread_pips)
            ),
            "client_order_id": self.client_order_id,
            "issued_by": self.issued_by,
            "issued_at": self.issued_at.astimezone(timezone.utc).isoformat(),
            "expires_at": self.expires_at.astimezone(timezone.utc).isoformat(),
            "evidence": dict(self.evidence or {}),
        }

    def signed_bytes(self) -> bytes:
        return _canonical(self.payload())

    def to_dict(self) -> dict:
        body = self.payload()
        body["signature"] = self.signature
        return body

    def describe(self) -> dict:
        """Console-safe summary: no signature, no evidence bodies."""

        now = _utcnow()
        return {
            "authz_id": self.authz_id,
            "cycle_id": self.cycle_id,
            "account_id": self.account_id,
            "broker": self.broker,
            "environment": self.environment,
            "instrument": self.instrument,
            "direction": self.direction,
            "volume": self.volume,
            "issued_by": self.issued_by,
            "issued_at": self.issued_at.astimezone(timezone.utc).isoformat(),
            "expires_at": self.expires_at.astimezone(timezone.utc).isoformat(),
            "expired": now >= self.expires_at,
            "evidence_keys": sorted((self.evidence or {}).keys()),
        }


    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ExecutionAuthorisationToken":
        """Parse a token, refusing anything unknown or malformed.

        Strictness is the point: a permissive parser leaves an unverified field.
        """

        if not isinstance(raw, Mapping):
            raise AuthorisationError(
                "the authorisation is not an object", code="AUTHORISATION_MALFORMED"
            )
        unknown = set(raw) - (set(_SIGNED_FIELDS) | {"signature"})
        if unknown:
            raise AuthorisationError(
                "the authorisation carries unknown field(s): " + ", ".join(sorted(unknown)),
                code="AUTHORISATION_MALFORMED",
            )
        required = (
            "authz_id",
            "account_id",
            "broker",
            "environment",
            "instrument",
            "direction",
            "volume",
            "client_order_id",
            "issued_by",
            "issued_at",
            "expires_at",
        )
        missing = [name for name in required if raw.get(name) in (None, "")]
        if missing:
            raise AuthorisationError(
                "the authorisation is missing: " + ", ".join(sorted(missing)),
                code="AUTHORISATION_MALFORMED",
            )

        def _moment(name: str) -> datetime:
            value = raw.get(name)
            if isinstance(value, datetime):
                return value.astimezone(timezone.utc)
            try:
                parsed = datetime.fromisoformat(str(value))
            except ValueError as exc:
                raise AuthorisationError(
                    f"{name} is not an ISO-8601 timestamp",
                    code="AUTHORISATION_MALFORMED",
                ) from exc
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)

        def _optional_float(name: str) -> float | None:
            value = raw.get(name)
            if value is None:
                return None
            try:
                return float(value)
            except (TypeError, ValueError) as exc:
                raise AuthorisationError(
                    f"{name} is not a number", code="AUTHORISATION_MALFORMED"
                ) from exc

        try:
            volume = float(raw["volume"])
        except (TypeError, ValueError) as exc:
            raise AuthorisationError(
                "volume is not a number", code="AUTHORISATION_MALFORMED"
            ) from exc

        evidence = raw.get("evidence") or {}
        if not isinstance(evidence, Mapping):
            raise AuthorisationError(
                "evidence is not an object", code="AUTHORISATION_MALFORMED"
            )

        return cls(
            authz_id=str(raw["authz_id"]),
            cycle_id=str(raw.get("cycle_id") or ""),
            account_id=str(raw["account_id"]),
            broker=str(raw["broker"]).strip().lower(),
            environment=str(raw["environment"]).strip().lower(),
            instrument=str(raw["instrument"]).strip().upper(),
            direction=str(raw["direction"]).strip().upper(),
            volume=volume,
            client_order_id=str(raw["client_order_id"]),
            issued_by=str(raw["issued_by"]),
            issued_at=_moment("issued_at"),
            expires_at=_moment("expires_at"),
            stop_price=_optional_float("stop_price"),
            target_price=_optional_float("target_price"),
            max_spread_pips=_optional_float("max_spread_pips"),
            evidence=dict(evidence),
            signature=str(raw.get("signature") or ""),
        )



class ExecutionAuthorisationAuthority:
    """The **only** issuer of authorisations (the SUPERVISOR's role, from M7).

    Constructing one is a privileged act and deliberately explicit: the executor never
    builds one, so "issue" and "verify" cannot collapse back into one call site.
    """

    def __init__(
        self,
        config: Settings | None = None,
        *,
        issued_by: str = "SUPERVISOR",
        private_key: Ed25519PrivateKey | None = None,
    ) -> None:
        self.config = config or settings
        self.issued_by = (issued_by or "SUPERVISOR").strip().upper()
        self._key = private_key or _derive_key(self.config)
        self._public = self._key.public_key()

    @property
    def public_key_hex(self) -> str:
        return self._public.public_bytes_raw().hex()

    @property
    def public_key(self) -> Any:
        """The half a **verifier** holds. Nothing in the verify path needs the private key."""

        return self._public


    def issue(
        self,
        request: AuthorisationRequest,
        *,
        now: datetime | None = None,
    ) -> ExecutionAuthorisationToken:
        """Bind one decision into a token. Verifies nothing; that is the executor's job."""

        moment = (now or _utcnow()).astimezone(timezone.utc)
        ttl = float(request.ttl_seconds or AUTHORISATION_DEFAULT_TTL_SECONDS)
        if ttl <= 0 or ttl > 300:
            raise AuthorisationError(
                "an authorisation must expire within five minutes",
                code="AUTHORISATION_TTL_INVALID",
            )
        token = ExecutionAuthorisationToken(
            authz_id=f"authz_{_new_id()}",
            cycle_id=(request.cycle_id or "").strip() or f"cycle_{_new_id()}",
            account_id=str(request.account_id).strip(),
            broker=str(request.broker).strip().lower(),
            environment=str(request.environment).strip().lower(),
            instrument=str(request.instrument).strip().upper(),
            direction=str(request.direction).strip().upper(),
            volume=float(request.volume),
            client_order_id=str(request.client_order_id).strip(),
            issued_by=self.issued_by,
            issued_at=moment,
            expires_at=moment + timedelta(seconds=ttl),
            stop_price=request.stop_price,
            target_price=request.target_price,
            max_spread_pips=request.max_spread_pips,
            evidence=dict(request.evidence or {}),
        )
        return replace(token, signature=self._key.sign(token.signed_bytes()).hex())

    def verify(
        self,
        token: ExecutionAuthorisationToken,
        expectation: AuthorisationExpectation,
        *,
        now: datetime | None = None,
        registry: ConsumptionRegistry | None = None,
        consume: bool = False,
    ) -> AuthorisationVerdict:
        """Verify with the issuer's own public half (in-process orchestration)."""

        return _verify(
            token,
            expectation,
            public_key=self._public,
            now=now,
            registry=registry,
            consume=consume,
        )


def _new_id() -> str:
    import uuid

    return uuid.uuid4().hex


#: Every refusal the verifier can produce. Stable codes: an operator and a test both
#: read them, and a new failure mode must extend this tuple rather than invent a
#: string at the call site.
REFUSAL_CODES = (
    "AUTHORISATION_MALFORMED",
    "AUTHORISATION_UNSIGNED",
    "AUTHORISATION_BAD_SIGNATURE",
    "AUTHORISATION_EXPIRED",
    "AUTHORISATION_NOT_YET_VALID",
    "AUTHORISATION_WRONG_ACCOUNT",
    "AUTHORISATION_WRONG_BROKER",
    "AUTHORISATION_WRONG_ENVIRONMENT",
    "AUTHORISATION_WRONG_INSTRUMENT",
    "AUTHORISATION_WRONG_DIRECTION",
    "AUTHORISATION_WRONG_VOLUME",
    "AUTHORISATION_WRONG_STOP",
    "AUTHORISATION_WRONG_TARGET",
    "AUTHORISATION_WRONG_CLIENT_ID",
    "AUTHORISATION_ALREADY_CONSUMED",
    "AUTHORISATION_KILL_SWITCH",
    "AUTHORISATION_NOT_PERMITTED",
    "AUTHORISATION_AUDIT_UNAVAILABLE",
)



def _refuse(
    code: str,
    message: str,
    token: ExecutionAuthorisationToken | None = None,
) -> AuthorisationVerdict:
    return AuthorisationVerdict(
        ok=False,
        code=code,
        message=message,
        authz_id="" if token is None else token.authz_id,
    )


def _verify(
    token: ExecutionAuthorisationToken | None,
    expectation: AuthorisationExpectation,
    *,
    public_key: Any,
    now: datetime | None = None,
    registry: ConsumptionRegistry | None = None,
    consume: bool = False,
) -> AuthorisationVerdict:
    """The twelve checks, ordered so the most useful failure is named first.

    1 signature · 2 expiry · 3 single use · 4 account · 5 broker · 6 environment ·
    7 instrument · 8 direction · 9 volume · 10 stop/target · 11 kill switch ·
    12 permission. Every branch can only refuse: no input turns a mismatch into an
    approval.
    """

    # 0 — there must be a token at all.
    if token is None:
        return _refuse(
            "AUTHORISATION_MALFORMED",
            "no execution authorisation was presented; the executor refuses an "
            "unauthorised instruction",
        )
    if not (token.signature or "").strip():
        return _refuse(
            "AUTHORISATION_UNSIGNED", "the authorisation carries no signature", token
        )

    # 1 — signature over the canonical payload.
    try:
        public_key.verify(bytes.fromhex(token.signature), token.signed_bytes())
    except (ValueError, TypeError):
        return _refuse(
            "AUTHORISATION_MALFORMED", "the signature is not valid hex", token
        )
    except Exception:  # noqa: BLE001 - InvalidSignature and anything else is a refusal
        return _refuse(
            "AUTHORISATION_BAD_SIGNATURE",
            "the authorisation was not signed by this deployment's issuer, or its "
            "payload has been altered",
            token,
        )

    # 2 — expiry, with a small tolerance for clock drift.
    moment = (now or _utcnow()).astimezone(timezone.utc)
    if moment > token.expires_at + timedelta(seconds=CLOCK_SKEW_SECONDS):
        return _refuse(
            "AUTHORISATION_EXPIRED",
            f"the authorisation expired at {token.expires_at.isoformat()}",
            token,
        )
    if moment + timedelta(seconds=CLOCK_SKEW_SECONDS) < token.issued_at:
        return _refuse(
            "AUTHORISATION_NOT_YET_VALID",
            f"the authorisation is not valid until {token.issued_at.isoformat()}",
            token,
        )

    # 3 — single use, before the payload comparisons so a replay is reported as a
    # replay rather than as a mismatch of whatever else differs.
    if registry is not None and registry.consumed(token.authz_id):
        return _refuse(
            "AUTHORISATION_ALREADY_CONSUMED",
            "this authorisation has already been used; an authorisation is single-use",
            token,
        )

    # 4–6 — whose order, at which broker, in which environment.
    if token.account_id != str(expectation.account_id):
        return _refuse(
            "AUTHORISATION_WRONG_ACCOUNT",
            f"the authorisation is for account {token.account_id!r}, the executor is "
            f"about to trade {expectation.account_id!r}",
            token,
        )
    if token.broker != str(expectation.broker).strip().lower():
        return _refuse(
            "AUTHORISATION_WRONG_BROKER",
            f"the authorisation names broker {token.broker!r}, the executor is about "
            f"to use {expectation.broker!r}",
            token,
        )
    if token.environment != str(expectation.environment).strip().lower():
        return _refuse(
            "AUTHORISATION_WRONG_ENVIRONMENT",
            f"the authorisation is for the {token.environment!r} environment, the "
            f"account is in {expectation.environment!r}",
            token,
        )

    # 7–8 — what, and which way.
    if token.instrument != str(expectation.instrument).strip().upper():
        return _refuse(
            "AUTHORISATION_WRONG_INSTRUMENT",
            f"the authorisation is for {token.instrument!r}, the order is "
            f"{expectation.instrument!r}",
            token,
        )
    if token.direction != str(expectation.direction).strip().upper():
        return _refuse(
            "AUTHORISATION_WRONG_DIRECTION",
            f"the authorisation is {token.direction!r}, the order is "
            f"{expectation.direction!r}",
            token,
        )

    # 9 — size. An authorisation for 0.10 lots must not become 1.00 anywhere.
    if abs(float(token.volume) - float(expectation.volume)) > _VOLUME_TOLERANCE:
        return _refuse(
            "AUTHORISATION_WRONG_VOLUME",
            f"the authorisation permits {token.volume:g} lots, the order is "
            f"{float(expectation.volume):g}",
            token,
        )

    # 10 — protective parameters. A missing stop on either side is a mismatch, not a
    # wildcard: an authorisation that bound no stop cannot protect an order.
    for label, authorised, expected, code in (
        ("stop", token.stop_price, expectation.stop_price, "AUTHORISATION_WRONG_STOP"),
        (
            "target",
            token.target_price,
            expectation.target_price,
            "AUTHORISATION_WRONG_TARGET",
        ),
    ):
        if (authorised is None) != (expected is None):
            return _refuse(
                code, f"the authorisation and the order disagree about the {label}", token
            )
        if authorised is not None and abs(float(authorised) - float(expected)) > _PRICE_TOLERANCE:
            return _refuse(
                code,
                f"the authorisation binds {label} {float(authorised):g}, the order is "
                f"{float(expected):g}",
                token,
            )


    # The client order id is the idempotency key, so a token cannot be reused for a
    # different signal even inside its lifetime.
    if token.client_order_id != str(expectation.client_order_id):
        return _refuse(
            "AUTHORISATION_WRONG_CLIENT_ID",
            "the authorisation was issued for a different client order id",
            token,
        )

    # 11 — the world may have changed between issue and submission.
    if expectation.kill_switch_halted:
        return _refuse(
            "AUTHORISATION_KILL_SWITCH",
            "the kill switch is engaged; an authorisation is not a permit to bypass it",
            token,
        )
    # 12 — permission and audit availability, re-read at submission time.
    if not expectation.permitted:
        return _refuse(
            "AUTHORISATION_NOT_PERMITTED",
            "the execution layer no longer permits this order",
            token,
        )
    if not expectation.audit_available:
        return _refuse(
            "AUTHORISATION_AUDIT_UNAVAILABLE",
            "the audit trail is unavailable; an unattributable order is not sent",
            token,
        )

    # Consume last: a failed comparison must not burn a token.
    if consume and registry is not None:
        if not registry.consume(token.authz_id, token.client_order_id):
            return _refuse(
                "AUTHORISATION_ALREADY_CONSUMED",
                "this authorisation has already been used; an authorisation is single-use",
                token,
            )

    return AuthorisationVerdict(
        ok=True,
        code="AUTHORISED",
        message="the authorisation matches the order, is unexpired and unused",
        authz_id=token.authz_id,
        detail={"cycle_id": token.cycle_id, "issued_by": token.issued_by},
    )


def verify_authorisation(
    token: "ExecutionAuthorisationToken | Mapping[str, Any] | None",
    expectation: AuthorisationExpectation,
    *,
    config: Settings | None = None,
    public_key: Any = None,
    now: datetime | None = None,
    registry: ConsumptionRegistry | None = None,
    consume: bool = False,
) -> AuthorisationVerdict:
    """Verify a token the way the **executor** does: with a public key, never a private one.

    ``token`` may be an object or a mapping; a mapping is parsed strictly, so a
    malformed blob becomes a refusal with a code rather than an exception in the
    submit path.
    """

    if token is not None and not isinstance(token, ExecutionAuthorisationToken):
        try:
            token = ExecutionAuthorisationToken.from_dict(token)  # type: ignore[arg-type]
        except AuthorisationError as exc:
            return _refuse(exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001 - any parse failure is a refusal
            return _refuse(
                "AUTHORISATION_MALFORMED",
                f"the authorisation could not be read ({type(exc).__name__})",
            )

    if public_key is None:
        public_key = _derive_key(config).public_key()

    return _verify(
        token,
        expectation,
        public_key=public_key,
        now=now,
        registry=registry,
        consume=consume,
    )

