"""Account, broker-connection and engine registration services.

This is the platform's identity layer.  A trading account is a durable record
with its own UUID, broker, environment, currency, strategy, symbols, encrypted
credentials and engine registration — so adding one is a data operation, never
a code change.

Invariants enforced here
------------------------
* **Environment is identity.**  An account is ``demo`` or ``live``; that choice
  cannot be edited, because the credentials, the session and the risk of one are
  not the credentials, session or risk of the other.
* **Owner scope is enforced on every read and write.**  A row from another
  scope is reported as *not found*, never as a partial payload.
* **Live authorisation is a separate workflow.**  An ordinary update cannot set
  it; the workflow records an actor, a timestamp and the acknowledgement, and
  activation additionally needs the deployment to permit live trading (it does
  not in this build).
* **Delete is a retirement, not a deletion.**  Orders and audit rows keep
  referencing the account, so the row is soft-deleted and its encrypted
  credential blob is destroyed.
* **Verification is never assumed.**  A stored credential is not a successful
  connection: :meth:`AccountService.verify_connection` says exactly what it did
  and refuses to claim a broker session that does not exist yet (M2/M3).
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.accounts.verification import (
    AccountVerifier,
    VerificationResult,
    default_verifier_factory,
)
from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE, Settings, settings
from app.credentials import (
    CREDENTIAL_FIELDS,
    CredentialCipher,
    CredentialError,
    describe_fields,
    mask_value,
)
from app.db.database import SessionLocal
from app.db.models import (
    AccountCredential,
    BrokerConnection,
    TradingAccount,
    TradingEngineRecord,
)
from app.runtime_config.store import SettingsStore

__all__ = [
    "ACCOUNT_STATUSES",
    "BROKER_TYPES",
    "ENGINE_ACTIVE_STATES",
    "ENGINE_STATES",
    "ENVIRONMENTS",
    "EXECUTION_MODES",
    "AccountConflict",
    "AccountError",
    "AccountNotFound",
    "AccountService",
    "AccountValidationError",
    "CredentialUnavailable",
    "EngineActive",
    "LiveAuthorisationRefused",
    "mask_account_number",
]

logger = logging.getLogger(__name__)

BROKER_TYPES = ("ctrader", "mt5", "paper")
ENVIRONMENTS = ("demo", "live")
EXECUTION_MODES = ("disabled", "paper", "demo", "live")
ACCOUNT_STATUSES = (
    "registered",
    "verification_pending",
    "verified",
    "disabled",
    "deleted",
)
ENGINE_STATES = (
    "STOPPED",
    "STARTING",
    "RUNNING",
    "PAUSED",
    "STOPPING",
    "ERROR",
    "RECOVERING",
)
#: States in which an engine owns its account and must not be deleted underneath.
ENGINE_ACTIVE_STATES = ("STARTING", "RUNNING", "PAUSED", "RECOVERING")

SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._-]{1,31}$")
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3,5}$")
TIMEFRAME_PATTERN = re.compile(r"^[A-Z][0-9]{1,2}$")
NAME_PATTERN = re.compile(r"^[\w .:_-]{2,64}$")


class AccountError(RuntimeError):
    """Base class.  The HTTP layer maps ``status_code`` and ``code``."""

    code = "ACCOUNT_ERROR"
    status_code = 400

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        errors: list[dict] | None = None,
    ) -> None:
        super().__init__(message)
        if code:
            self.code = code
        self.errors = errors or []


class AccountValidationError(AccountError):
    code = "ACCOUNT_INVALID"
    status_code = 422


class AccountNotFound(AccountError):
    code = "ACCOUNT_NOT_FOUND"
    status_code = 404


class AccountConflict(AccountError):
    code = "ACCOUNT_CONFLICT"
    status_code = 409


class CredentialUnavailable(AccountError):
    code = "CREDENTIAL_STORAGE_UNCONFIGURED"
    status_code = 422


class LiveAuthorisationRefused(AccountError):
    code = "LIVE_AUTHORISATION_REFUSED"
    status_code = 409


class EngineActive(AccountError):
    code = "ENGINE_ACTIVE"
    status_code = 409


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def mask_account_number(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) <= 4:
        return "****"
    return f"****{text[-4:]}"


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _clean_text(payload: dict, key: str, *, default: str = "", limit: int = 120) -> str:
    value = payload.get(key, default)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise AccountValidationError(
            f"{key} must be a string",
            errors=[{"field": key, "message": "must be a string"}],
        )
    text = value.strip()
    if len(text) > limit:
        raise AccountValidationError(
            f"{key} is longer than {limit} characters",
            errors=[{"field": key, "message": f"at most {limit} characters"}],
        )
    return text


def _clean_list(
    payload: dict,
    key: str,
    fallback: list[str],
    *,
    pattern: re.Pattern[str],
    label: str,
) -> list[str]:
    raw = payload.get(key)
    if raw is None:
        return list(fallback)
    if not isinstance(raw, list) or not raw:
        raise AccountValidationError(
            f"{key} must be a non-empty list",
            errors=[{"field": key, "message": "give at least one value"}],
        )
    cleaned: list[str] = []
    for item in raw:
        text = str(item).strip().upper()
        if not pattern.match(text):
            raise AccountValidationError(
                f"{text!r} is not a valid {label}",
                errors=[{"field": key, "message": f"{text!r} is not a valid {label}"}],
            )
        if text not in cleaned:
            cleaned.append(text)
    return cleaned


class AccountService:
    """Create, read, update and retire accounts, connections and engines."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] | None = None,
        *,
        config: Settings | None = None,
        cipher: CredentialCipher | None = None,
        verifier_factory: Callable[[str], AccountVerifier | None] | None = None,
    ) -> None:
        self._session_factory = session_factory or SessionLocal
        self.config = config or settings
        self._store = SettingsStore(self._session_factory)
        self._cipher = cipher
        #: Injected in tests; the default maps ctrader -> CTraderVerifier and
        #: mt5 -> MT5Verifier (which refuses until M3).
        self._verifier_factory = verifier_factory or default_verifier_factory

    # --- plumbing -----------------------------------------------------
    def _session(self) -> Session:
        return self._session_factory()

    def cipher(self, *, required: bool = True) -> CredentialCipher | None:
        """The credential cipher, or a refusal when no key is configured."""

        if self._cipher is not None:
            return self._cipher
        if not self.config.credential_key_configured:
            if not required:
                return None
            raise CredentialUnavailable(
                "No credential encryption key is configured, so credentials cannot "
                "be stored. Set CREDENTIAL_ENCRYPTION_KEY (generate one with "
                "`python -m app.credentials.cipher --generate`) and restart.",
                code="CREDENTIAL_KEY_MISSING",
            )
        return CredentialCipher.from_settings(self.config)

    def _announce(self, event: str, message: str, **fields: Any) -> None:
        """Tell the operator/admin channel about a registry change.

        Announcing is a courtesy: a notification that failed must never make an
        account change look failed, and no field here ever carries a secret — only
        field names, counts and the masked hint the API already returns.
        """

        try:
            from app.observability.notifications import notify_async

            notify_async(event, message, **fields)
        except Exception:  # pragma: no cover - the change already happened
            logger.debug("account change could not be announced", exc_info=False)

    def _audit(
        self,
        account_id: str,
        *,
        action: str,
        actor: str,
        old: dict | None = None,
        new: dict | None = None,
        validation: str = "ok",
        detail: str = "",
    ) -> None:
        """One append-only audit row, attached to the entity it concerns.

        ``old``/``new`` carry field *names* and non-secret values only; the
        store redacts anything that looks like a secret as a second line of
        defence.
        """

        try:
            self._store.record(
                setting=f"account:{account_id}"[:96],
                old_value=old,
                new_value=new,
                actor=actor[:64],
                source="accounts-api",
                validation=validation,
                detail=f"{action}: {detail}"[:240],
            )
        except Exception:  # pragma: no cover - auditing must not mask the result
            logger.exception(
                "Account audit row could not be written",
                extra={"event": "account_audit_failed", "account": account_id},
            )

    # --- broker connections -------------------------------------------
    def create_connection(self, payload: dict[str, Any], *, actor: str = "operator") -> dict:
        if not isinstance(payload, dict):
            raise AccountValidationError("body must be an object")
        name = _clean_text(payload, "name", limit=64)
        if not NAME_PATTERN.match(name):
            raise AccountValidationError(
                "name must be 2-64 characters of letters, digits, spaces or .:_-",
                errors=[{"field": "name", "message": "invalid name"}],
            )
        broker = _clean_text(payload, "broker", limit=16).lower()
        if broker not in BROKER_TYPES:
            raise AccountValidationError(
                f"broker must be one of {BROKER_TYPES}",
                errors=[{"field": "broker", "message": f"one of {BROKER_TYPES}"}],
            )
        environment = _clean_text(payload, "environment", limit=8).lower()
        if environment not in ENVIRONMENTS:
            raise AccountValidationError(
                f"environment must be one of {ENVIRONMENTS}",
                errors=[{"field": "environment", "message": f"one of {ENVIRONMENTS}"}],
            )
        server = _clean_text(payload, "server", limit=120)
        gateway_url = _clean_text(payload, "gateway_url", limit=200)
        if gateway_url and not gateway_url.startswith(("http://", "https://")):
            raise AccountValidationError(
                "gateway_url must start with http:// or https://",
                errors=[{"field": "gateway_url", "message": "must be an http(s) URL"}],
            )
        settings_payload = payload.get("settings") or {}
        if not isinstance(settings_payload, dict):
            raise AccountValidationError(
                "settings must be an object",
                errors=[{"field": "settings", "message": "must be an object"}],
            )

        row = BrokerConnection(
            id=str(uuid.uuid4()),
            name=name,
            broker=broker,
            environment=environment,
            status="configured",
            server=server,
            gateway_url=gateway_url,
            settings=dict(settings_payload),
        )
        session = self._session()
        try:
            session.add(row)
            session.commit()
            session.refresh(row)
            public = self._public_connection(row)
        except IntegrityError as exc:
            session.rollback()
            raise AccountConflict(
                f"a broker connection named {name!r} already exists",
                errors=[{"field": "name", "message": "name is already used"}],
            ) from exc
        finally:
            session.close()
        self._audit(
            f"connection:{public['id']}",
            action="connection.create",
            actor=actor,
            new={"name": name, "broker": broker, "environment": environment},
        )
        return public

    def list_connections(self) -> list[dict]:
        session = self._session()
        try:
            rows = session.execute(
                select(BrokerConnection).order_by(
                    BrokerConnection.broker,
                    BrokerConnection.environment,
                    BrokerConnection.name,
                )
            ).scalars()
            return [self._public_connection(row) for row in rows]
        finally:
            session.close()

    def get_connection(self, connection_id: str) -> dict:
        session = self._session()
        try:
            row = session.get(BrokerConnection, connection_id)
            if row is None:
                raise AccountNotFound(
                    "broker connection not found", code="BROKER_CONNECTION_NOT_FOUND"
                )
            return self._public_connection(row)
        finally:
            session.close()

    def delete_connection(self, connection_id: str, *, actor: str = "operator") -> dict:
        session = self._session()
        try:
            row = session.get(BrokerConnection, connection_id)
            if row is None:
                raise AccountNotFound(
                    "broker connection not found", code="BROKER_CONNECTION_NOT_FOUND"
                )
            # Retired accounts still reference their endpoint so their history
            # keeps resolving, so *any* account row blocks a hard delete.
            total = session.execute(
                select(func.count(TradingAccount.id)).where(
                    TradingAccount.broker_connection_id == connection_id
                )
            ).scalar_one()
            active = session.execute(
                select(func.count(TradingAccount.id)).where(
                    TradingAccount.broker_connection_id == connection_id,
                    TradingAccount.is_deleted.is_(False),
                )
            ).scalar_one()
            if total:
                raise AccountConflict(
                    f"{total} account record(s) reference this connection "
                    f"({active} active, {total - active} retired); the endpoint is "
                    "kept so historical rows keep resolving",
                    code="CONNECTION_IN_USE",
                )
            public = self._public_connection(row)
            session.delete(row)
            session.commit()
        except IntegrityError as exc:  # pragma: no cover - database-level guard
            session.rollback()
            raise AccountConflict(
                "the connection is still referenced by an account",
                code="CONNECTION_IN_USE",
            ) from exc
        finally:
            session.close()
        self._audit(
            f"connection:{connection_id}",
            action="connection.delete",
            actor=actor,
            old={"name": public["name"], "broker": public["broker"]},
        )
        return {"deleted": True, "connection": public}

    def _resolve_connection(
        self, session: Session, *, account_payload: dict, broker: str, environment: str
    ) -> BrokerConnection:
        """Find the endpoint, creating a named default for a new account.

        An account must always reference a connection row: that is what records
        *which* broker and *which* environment the credentials belong to.
        """

        requested = _clean_text(account_payload, "broker_connection_id", limit=36)
        if requested:
            row = session.get(BrokerConnection, requested)
            if row is None:
                raise AccountValidationError(
                    "broker_connection_id does not exist",
                    errors=[
                        {"field": "broker_connection_id", "message": "unknown connection"}
                    ],
                )
            if (row.broker, row.environment) != (broker, environment):
                raise AccountValidationError(
                    "the connection belongs to a different broker or environment",
                    errors=[
                        {
                            "field": "broker_connection_id",
                            "message": (
                                f"connection is {row.broker}/{row.environment}, "
                                f"account is {broker}/{environment}"
                            ),
                        }
                    ],
                )
            return row

        existing = session.execute(
            select(BrokerConnection).where(
                BrokerConnection.broker == broker,
                BrokerConnection.environment == environment,
            )
        ).scalars().first()
        if existing is not None:
            return existing

        created = BrokerConnection(
            id=str(uuid.uuid4()),
            name=f"{broker}-{environment}",
            broker=broker,
            environment=environment,
            status="configured",
        )
        session.add(created)
        session.flush()
        return created

    @staticmethod
    def _public_connection(row: BrokerConnection) -> dict:
        return {
            "id": row.id,
            "name": row.name,
            "broker": row.broker,
            "environment": row.environment,
            "status": row.status,
            "server": row.server,
            "gateway_url": row.gateway_url,
            "settings": dict(row.settings or {}),
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    # --- accounts -----------------------------------------------------
    def create_account(
        self,
        payload: dict[str, Any],
        *,
        actor: str = "operator",
        owner_scope: str | None = None,
    ) -> dict:
        if not isinstance(payload, dict):
            raise AccountValidationError("body must be an object")
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        name = _clean_text(payload, "name", limit=64)
        if not NAME_PATTERN.match(name):
            raise AccountValidationError(
                "name must be 2-64 characters of letters, digits, spaces or .:_-",
                errors=[{"field": "name", "message": "invalid name"}],
            )
        broker = _clean_text(payload, "broker", limit=16).lower()
        if broker not in BROKER_TYPES:
            raise AccountValidationError(
                f"broker must be one of {BROKER_TYPES}",
                errors=[{"field": "broker", "message": f"one of {BROKER_TYPES}"}],
            )
        environment = _clean_text(payload, "environment", limit=8).lower()
        if environment not in ENVIRONMENTS:
            raise AccountValidationError(
                f"environment must be one of {ENVIRONMENTS}",
                errors=[{"field": "environment", "message": f"one of {ENVIRONMENTS}"}],
            )
        currency = (_clean_text(payload, "currency", default="USD", limit=8) or "USD").upper()
        if not CURRENCY_PATTERN.match(currency):
            raise AccountValidationError(
                "currency must be a 3-5 letter ISO code",
                errors=[{"field": "currency", "message": "e.g. USD, KES, EUR"}],
            )
        execution_mode = (
            _clean_text(payload, "execution_mode", default="disabled", limit=8) or "disabled"
        ).lower()
        if execution_mode not in EXECUTION_MODES:
            raise AccountValidationError(
                f"execution_mode must be one of {EXECUTION_MODES}",
                errors=[{"field": "execution_mode", "message": f"one of {EXECUTION_MODES}"}],
            )
        if broker == "paper":
            #: A paper account is an internal virtual account.  It has no broker
            #: side, so it cannot be a live account and cannot ask its engine to
            #: reach a broker: the two facts are the same fact.
            if environment != "demo":
                raise AccountValidationError(
                    "a paper account is always an internal demo account; it has no "
                    "live broker side",
                    code="ENVIRONMENT_MISMATCH",
                    errors=[
                        {
                            "field": "environment",
                            "message": "a paper account must use the demo environment",
                        }
                    ],
                )
            if execution_mode == "disabled":
                execution_mode = "paper"
            if execution_mode != "paper":
                raise AccountValidationError(
                    "a paper account can only use the paper execution mode",
                    code="ENVIRONMENT_MISMATCH",
                    errors=[
                        {
                            "field": "execution_mode",
                            "message": "paper accounts use the paper mode",
                        }
                    ],
                )
        self._check_execution_mode(environment, execution_mode, authorised=False)
        symbols = _clean_list(
            payload, "symbols", self.config.symbol_list, pattern=SYMBOL_PATTERN, label="symbol"
        )
        timeframes = _clean_list(
            payload,
            "timeframes",
            self.config.timeframe_list,
            pattern=TIMEFRAME_PATTERN,
            label="timeframe",
        )
        leverage_raw = payload.get("leverage", 0.0)
        try:
            leverage = float(leverage_raw or 0.0)
        except (TypeError, ValueError) as exc:
            raise AccountValidationError(
                "leverage must be a number",
                errors=[{"field": "leverage", "message": "must be a number"}],
            ) from exc
        if leverage < 0 or leverage > 10_000:
            raise AccountValidationError(
                "leverage must be between 0 and 10000",
                errors=[{"field": "leverage", "message": "0-10000"}],
            )
        account_settings = payload.get("settings") or {}
        if not isinstance(account_settings, dict):
            raise AccountValidationError(
                "settings must be an object",
                errors=[{"field": "settings", "message": "must be an object"}],
            )
        self._validate_paper_capital(account_settings)

        session = self._session()
        try:
            duplicate = session.execute(
                select(TradingAccount).where(
                    TradingAccount.owner_scope == scope,
                    TradingAccount.name == name,
                    TradingAccount.is_deleted.is_(False),
                )
            ).scalars().first()
            if duplicate is not None:
                raise AccountConflict(
                    f"an account named {name!r} already exists in this scope",
                    errors=[{"field": "name", "message": "name is already used"}],
                )
            connection = self._resolve_connection(
                session, account_payload=payload, broker=broker, environment=environment
            )
            row = TradingAccount(
                id=str(uuid.uuid4()),
                broker_connection_id=connection.id,
                owner_scope=scope,
                name=name,
                broker=broker,
                environment=environment,
                account_number=(
                    _clean_text(payload, "account_number", limit=64)
                    or (
                        f"PAPER-{uuid.uuid4().hex[:10].upper()}"
                        if broker == "paper"
                        else ""
                    )
                ),
                currency=currency,
                leverage=leverage,
                status="verified" if broker == "paper" else "registered",
                is_enabled=bool(payload.get("is_enabled", True)),
                execution_mode=execution_mode,
                strategy_key=_clean_text(
                    payload, "strategy_key", default="ema_trend", limit=64
                )
                or "ema_trend",
                risk_profile=_clean_text(
                    payload, "risk_profile", default="default", limit=64
                )
                or "default",
                symbols=symbols,
                timeframes=timeframes,
                settings=dict(account_settings),
                verification_detail=(
                    "internal paper ledger; no broker verification is applicable"
                    if broker == "paper"
                    else ""
                ),
            )
            if not row.is_enabled:
                row.status = "disabled"
                row.execution_mode = "disabled"
            session.add(row)
            session.commit()
            session.refresh(row)
            if broker == "paper" and row.is_enabled:
                #: The virtual ledger and its opening capital row are created with
                #: the account, not on the first page view: an account that exists
                #: without its money is not an account.
                from app.paper.wallet import PaperWallet

                try:
                    PaperWallet(session, row, self.config, actor=actor).ensure_initial_capital()
                    session.refresh(row)
                except Exception as exc:  # noqa: BLE001 - report, never lose the row
                    logger.error(
                        "Paper ledger provisioning failed for account %s: %s",
                        row.id,
                        exc,
                        extra={
                            "event": "paper_ledger_provision_failed",
                            "account": row.id,
                        },
                    )
                    session.rollback()
                    row = session.get(TradingAccount, row.id) or row
            public = self._public_account(row, credential=None)
            self._attach_paper_summary(session, row, public)
        except IntegrityError as exc:  # pragma: no cover - race on the unique key
            session.rollback()
            raise AccountConflict(
                f"an account named {name!r} already exists in this scope"
            ) from exc
        finally:
            session.close()

        self._audit(
            public["id"],
            action="account.create",
            actor=actor,
            new={
                "name": name,
                "broker": broker,
                "environment": environment,
                "currency": currency,
                "execution_mode": execution_mode,
                "symbols": len(symbols),
                "timeframes": len(timeframes),
            },
            detail=f"owner scope {scope}",
        )
        self._announce(
            "account_registered",
            f"{broker} {environment} account {public['name']} registered by {actor}",
            account=public["name"],
            broker=broker,
            environment=environment,
            execution_mode=execution_mode,
            account_id=public["id"],
        )
        return public

    def list_accounts(self, *, owner_scope: str | None = None) -> list[dict]:
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            rows = session.execute(
                select(TradingAccount, AccountCredential, TradingEngineRecord)
                .outerjoin(
                    AccountCredential, AccountCredential.account_id == TradingAccount.id
                )
                # The list is what the console renders, and "does this account have
                # an engine?" is a column there. Leaving it out of the list made
                # every row read "no engine" while the engine record existed — the
                # very mistake the onboarding checklist exists to stop.
                .outerjoin(
                    TradingEngineRecord,
                    TradingEngineRecord.account_id == TradingAccount.id,
                )
                .where(
                    TradingAccount.owner_scope == scope,
                    TradingAccount.is_deleted.is_(False),
                )
                .order_by(
                    TradingAccount.broker,
                    TradingAccount.environment,
                    TradingAccount.name,
                )
            ).all()
            accounts: list[dict] = []
            for account, credential, engine in rows:
                public = self._public_account(account, credential=credential)
                public["engine"] = self._public_engine(engine) if engine else None
                self._attach_paper_summary(session, account, public)
                accounts.append(public)
            return accounts
        finally:
            session.close()

    def get_account(self, account_id: str, *, owner_scope: str | None = None) -> dict:
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            credential = session.execute(
                select(AccountCredential).where(AccountCredential.account_id == row.id)
            ).scalars().first()
            engine = session.execute(
                select(TradingEngineRecord).where(TradingEngineRecord.account_id == row.id)
            ).scalars().first()
            public = self._public_account(row, credential=credential)
            public["engine"] = self._public_engine(engine) if engine else None
            self._attach_paper_summary(session, row, public)
            connection = session.get(BrokerConnection, row.broker_connection_id)
            public["connection"] = (
                self._public_connection(connection) if connection else None
            )
            return public
        finally:
            session.close()

    def _load_account(self, session: Session, account_id: str, scope: str) -> TradingAccount:
        row = session.get(TradingAccount, account_id)
        # A row in another scope is *not found*: reporting "forbidden" would
        # confirm that the id exists somewhere.
        if row is None or row.is_deleted or row.owner_scope != scope:
            raise AccountNotFound("account not found")
        return row

    #: Fields an ordinary update may never change.  Environment and broker are
    #: identity; the live flag belongs to the authorisation workflow.
    IMMUTABLE_ACCOUNT_FIELDS = (
        "broker",
        "environment",
        "broker_connection_id",
        "owner_scope",
        "live_trading_authorised",
        "live_authorisation_state",
        "id",
    )

    UPDATABLE_ACCOUNT_FIELDS = (
        "name",
        "account_number",
        "currency",
        "leverage",
        "strategy_key",
        "risk_profile",
        "symbols",
        "timeframes",
        "execution_mode",
        "is_enabled",
        "settings",
    )

    def update_account(
        self,
        account_id: str,
        patch: dict[str, Any],
        *,
        actor: str = "operator",
        owner_scope: str | None = None,
    ) -> dict:
        if not isinstance(patch, dict):
            raise AccountValidationError("body must be an object")
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        blocked = [key for key in patch if key in self.IMMUTABLE_ACCOUNT_FIELDS]
        if blocked:
            raise AccountValidationError(
                "these fields cannot be changed; create a new account instead: "
                + ", ".join(blocked),
                code="IMMUTABLE_FIELD",
                errors=[
                    {"field": key, "message": "immutable after creation"} for key in blocked
                ],
            )
        unknown = [key for key in patch if key not in self.UPDATABLE_ACCOUNT_FIELDS]
        if unknown:
            raise AccountValidationError(
                "unknown field(s): " + ", ".join(unknown),
                code="UNKNOWN_FIELD",
                errors=[{"field": key, "message": "not updatable"} for key in unknown],
            )

        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            before = {
                "name": row.name,
                "currency": row.currency,
                "execution_mode": row.execution_mode,
                "is_enabled": row.is_enabled,
            }

            if "name" in patch:
                name = _clean_text(patch, "name", limit=64)
                if not NAME_PATTERN.match(name):
                    raise AccountValidationError(
                        "name must be 2-64 characters of letters, digits, spaces or .:_-",
                        errors=[{"field": "name", "message": "invalid name"}],
                    )
                if name != row.name:
                    clash = session.execute(
                        select(TradingAccount).where(
                            TradingAccount.owner_scope == scope,
                            TradingAccount.name == name,
                            TradingAccount.id != row.id,
                            TradingAccount.is_deleted.is_(False),
                        )
                    ).scalars().first()
                    if clash is not None:
                        raise AccountConflict(
                            f"an account named {name!r} already exists in this scope",
                            errors=[{"field": "name", "message": "name is already used"}],
                        )
                    row.name = name

            if "currency" in patch:
                currency = (_clean_text(patch, "currency", limit=8) or row.currency).upper()
                if not CURRENCY_PATTERN.match(currency):
                    raise AccountValidationError(
                        "currency must be a 3-5 letter ISO code",
                        errors=[{"field": "currency", "message": "e.g. USD, KES, EUR"}],
                    )
                row.currency = currency

            if "account_number" in patch:
                row.account_number = _clean_text(patch, "account_number", limit=64)

            if "leverage" in patch:
                try:
                    leverage = float(patch.get("leverage") or 0.0)
                except (TypeError, ValueError) as exc:
                    raise AccountValidationError(
                        "leverage must be a number",
                        errors=[{"field": "leverage", "message": "must be a number"}],
                    ) from exc
                if leverage < 0 or leverage > 10_000:
                    raise AccountValidationError(
                        "leverage must be between 0 and 10000",
                        errors=[{"field": "leverage", "message": "0-10000"}],
                    )
                row.leverage = leverage

            if "strategy_key" in patch:
                row.strategy_key = (
                    _clean_text(patch, "strategy_key", limit=64) or row.strategy_key
                )
            if "risk_profile" in patch:
                row.risk_profile = (
                    _clean_text(patch, "risk_profile", limit=64) or row.risk_profile
                )
            if "symbols" in patch:
                row.symbols = _clean_list(
                    patch, "symbols", row.symbols or [],
                    pattern=SYMBOL_PATTERN, label="symbol",
                )
            if "timeframes" in patch:
                row.timeframes = _clean_list(
                    patch, "timeframes", row.timeframes or [],
                    pattern=TIMEFRAME_PATTERN, label="timeframe",
                )
            if "settings" in patch:
                if not isinstance(patch["settings"], dict):
                    raise AccountValidationError(
                        "settings must be an object",
                        errors=[{"field": "settings", "message": "must be an object"}],
                    )
                self._validate_paper_capital(patch["settings"])
                requested = patch["settings"].get("paper_starting_balance")
                row.settings = dict(patch["settings"])
                if requested is not None and (
                    row.execution_mode == "paper" or row.broker == "paper"
                ):
                    #: An untouched ledger can be re-based; one with activity is
                    #: corrected through the wallet, never by rewriting history.
                    self._recapitalise_paper_ledger(
                        session, row, requested, actor=actor
                    )

            if "is_enabled" in patch:
                enabled = bool(patch["is_enabled"])
                row.is_enabled = enabled
                if not enabled:
                    row.execution_mode = "disabled"
                    row.status = "disabled"
                elif row.status == "disabled":
                    row.status = (
                        "verified" if row.broker == "paper" else "registered"
                    )

            if "execution_mode" in patch:
                mode = (
                    _clean_text(patch, "execution_mode", limit=8) or "disabled"
                ).lower()
                if mode not in EXECUTION_MODES:
                    raise AccountValidationError(
                        f"execution_mode must be one of {EXECUTION_MODES}",
                        errors=[
                            {"field": "execution_mode", "message": f"one of {EXECUTION_MODES}"}
                        ],
                    )
                if row.broker == "paper" and mode not in ("paper", "disabled"):
                    raise AccountValidationError(
                        "a paper account can only use the paper execution mode; it "
                        "has no broker side",
                        code="ENVIRONMENT_MISMATCH",
                        errors=[
                            {
                                "field": "execution_mode",
                                "message": "paper accounts use the paper mode",
                            }
                        ],
                    )
                self._check_execution_mode(
                    row.environment, mode, authorised=bool(row.live_trading_authorised)
                )
                row.execution_mode = mode

            session.commit()
            session.refresh(row)
            credential = session.execute(
                select(AccountCredential).where(AccountCredential.account_id == row.id)
            ).scalars().first()
            public = self._public_account(row, credential=credential)
            after = {
                "name": row.name,
                "currency": row.currency,
                "execution_mode": row.execution_mode,
                "is_enabled": row.is_enabled,
            }
        finally:
            session.close()

        changed = sorted(key for key in patch if before.get(key) != after.get(key))
        self._audit(
            account_id,
            action="account.update",
            actor=actor,
            old=before,
            new=after,
            detail=f"fields: {', '.join(sorted(patch))}" if patch else "no change",
        )
        self._announce(
            "account_updated",
            f"account {public.get('name') or account_id} updated by {actor}: "
            f"{', '.join(changed) or 'no stored value differed'}",
            account_id=account_id,
            fields=",".join(sorted(patch))[:200],
            changed=",".join(changed)[:200],
        )
        public["changed"] = changed
        return public

    def delete_account(
        self,
        account_id: str,
        *,
        confirm: str,
        actor: str = "operator",
        owner_scope: str | None = None,
    ) -> dict:
        """Retire an account: soft-delete the row, destroy its secrets.

        Positions are **not** touched.  Closing them is a separate, explicit
        action on the broker; pretending a registry delete also flattened the
        account would be exactly the kind of claim this platform refuses.
        """

        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            if (confirm or "").strip() != row.name:
                raise AccountValidationError(
                    "type the account name to confirm retirement",
                    code="CONFIRMATION_REQUIRED",
                    errors=[{"field": "confirm", "message": "must equal the account name"}],
                )
            engine = session.execute(
                select(TradingEngineRecord).where(TradingEngineRecord.account_id == row.id)
            ).scalars().first()
            if engine is not None and engine.state in ENGINE_ACTIVE_STATES:
                raise EngineActive(
                    f"the engine for this account is {engine.state}; stop it before "
                    "retiring the account",
                )
            credential = session.execute(
                select(AccountCredential).where(AccountCredential.account_id == row.id)
            ).scalars().first()
            destroyed = credential is not None
            if credential is not None:
                session.delete(credential)
            row.is_deleted = True
            row.is_enabled = False
            row.status = "deleted"
            row.execution_mode = "disabled"
            row.live_trading_authorised = False
            row.live_authorisation_state = "revoked"
            row.deleted_at = _utc_now()
            session.commit()
            name = row.name
        finally:
            session.close()

        self._audit(
            account_id,
            action="account.retire",
            actor=actor,
            old={"name": name, "status": "active"},
            new={"status": "deleted"},
            detail=f"credentials destroyed: {destroyed}",
        )
        self._announce(
            "account_retired",
            f"account {name} retired by {actor}; credentials destroyed",
            account_id=account_id,
            account=name,
            credentials_destroyed=destroyed,
            positions_unchanged=True,
        )
        return {
            "deleted": True,
            "account_id": account_id,
            "name": name,
            "credentials_destroyed": destroyed,
            "positions_unchanged": True,
            "note": (
                "The registry record is retired and its credentials destroyed. "
                "Any position the broker holds is untouched: closing it is a "
                "separate broker action."
            ),
        }

    @staticmethod
    def _recapitalise_paper_ledger(
        session,
        row: TradingAccount,
        requested: Any,
        *,
        actor: str,
    ) -> None:
        """Apply a starting-capital change to an **untouched** ledger.

        Capital is part of the simulated account's identity. Changing it after
        any trading, deposit, withdrawal or cost would rewrite history, so that
        is refused. An untouched ledger is re-based with a traceable
        ``CORRECTION`` entry; the opening entry itself is never edited.
        """

        from app.db.models import (
            PaperAccount as PaperAccountModel,
        )
        from app.db.models import (
            PaperOrder as PaperOrderModel,
        )
        from app.db.models import (
            PaperPosition as PaperPositionModel,
        )
        from app.db.models import (
            PaperTrade as PaperTradeModel,
        )
        from app.db.models import (
            PaperTransaction as PaperTransactionModel,
        )
        from app.paper.transactions import money, new_transaction

        ledger_row = session.execute(
            select(PaperAccountModel).where(
                PaperAccountModel.trading_account_id == row.id
            )
        ).scalars().first()
        if ledger_row is None:
            return
        target = money(float(requested))
        if abs(target - money(ledger_row.starting_balance)) < 0.005:
            return
        activity = 0
        for model in (PaperTradeModel, PaperPositionModel, PaperOrderModel):
            activity += int(
                session.execute(
                    select(func.count(model.id)).where(
                        model.account_id == ledger_row.id
                    )
                ).scalar_one()
            )
        activity += int(
            session.execute(
                select(func.count(PaperTransactionModel.id)).where(
                    PaperTransactionModel.account_id == ledger_row.id,
                    PaperTransactionModel.transaction_type.notin_(
                        ("INITIAL_CAPITAL", "ADJUSTMENT", "CORRECTION")
                    ),
                )
            ).scalar_one()
        )
        if activity:
            raise AccountValidationError(
                "this paper account already has ledger activity; change its capital "
                "with a deposit or withdrawal instead of rewriting the opening capital",
                code="PAPER_CAPITAL_LOCKED",
                errors=[
                    {
                        "field": "settings.paper_starting_balance",
                        "message": "untouched ledgers only",
                    }
                ],
            )
        previous = money(ledger_row.balance)
        difference = money(target - previous)
        if abs(difference) >= 0.005:
            session.add(
                new_transaction(
                    account_id=ledger_row.id,
                    transaction_type="CORRECTION",
                    amount=difference,
                    currency=ledger_row.currency,
                    previous_balance=previous,
                    resulting_balance=target,
                    initiated_by=actor,
                    description=(
                        "starting capital changed before any trading; recorded as a "
                        "traceable correction, not an edit of the opening entry"
                    ),
                    detail={"virtual": True, "starting_capital_change": True},
                )
            )
        ledger_row.starting_balance = target
        ledger_row.balance = target
        ledger_row.last_activity_at = datetime.now(timezone.utc)
        ledger_row.updated_at = datetime.now(timezone.utc)

    @staticmethod
    def _validate_paper_capital(settings_payload: dict[str, Any]) -> None:
        """Simulated capital must be an explicit positive number.

        A zero, negative or non-numeric value would make every risk calculation
        meaningless (or divide by zero), so it is refused at the registry edge
        rather than silently replaced with a default.
        """

        for key in ("paper_starting_balance", "simulated_starting_capital"):
            if key not in settings_payload:
                continue
            raw = settings_payload.get(key)
            try:
                value = float(raw)
            except (TypeError, ValueError) as exc:
                raise AccountValidationError(
                    f"settings.{key} must be a number",
                    errors=[{"field": f"settings.{key}", "message": "must be a number"}],
                ) from exc
            if value <= 0:
                raise AccountValidationError(
                    f"settings.{key} must be positive",
                    errors=[{"field": f"settings.{key}", "message": "> 0"}],
                )

    @staticmethod
    def _check_execution_mode(environment: str, mode: str, *, authorised: bool) -> None:
        """An execution mode must be reachable in this account's environment."""

        if mode == "disabled":
            return
        if mode == "paper":
            return
        if mode == "demo" and environment != "demo":
            raise AccountValidationError(
                "a live account cannot run in demo execution mode",
                code="ENVIRONMENT_MISMATCH",
                errors=[
                    {"field": "execution_mode", "message": "demo requires a demo account"}
                ],
            )
        if mode == "live":
            if environment != "live":
                raise AccountValidationError(
                    "a demo account cannot run in live execution mode",
                    code="ENVIRONMENT_MISMATCH",
                    errors=[
                        {"field": "execution_mode", "message": "live requires a live account"}
                    ],
                )
            if not authorised:
                raise LiveAuthorisationRefused(
                    "live execution requires per-account authorisation; request it "
                    "first, and note that this deployment does not permit live trading",
                    code="LIVE_NOT_AUTHORISED",
                )

    # --- credentials --------------------------------------------------
    def set_credentials(
        self,
        account_id: str,
        credentials: dict[str, Any],
        *,
        actor: str = "operator",
        acknowledge_live: bool = False,
        owner_scope: str | None = None,
    ) -> dict:
        """Encrypt and store one account's secrets.  Values are never returned."""

        if not isinstance(credentials, dict):
            raise AccountValidationError("credentials must be an object")
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        cipher = self.cipher()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            if row.environment == "live" and not acknowledge_live:
                raise AccountValidationError(
                    "storing credentials for a live account requires "
                    "acknowledge_live=true; this is a risk acknowledgement, not "
                    "execution authorisation",
                    code="LIVE_ACKNOWLEDGEMENT_REQUIRED",
                    errors=[
                        {"field": "acknowledge_live", "message": "must be true"}
                    ],
                )
            allowed = set(CREDENTIAL_FIELDS.get(row.broker, ()))
            provided = {str(key).strip().lower() for key in credentials}
            unknown = sorted(provided - allowed)
            if unknown:
                raise AccountValidationError(
                    f"unknown credential field(s) for {row.broker}: {', '.join(unknown)}",
                    code="CREDENTIAL_FIELD_UNKNOWN",
                    errors=[
                        {"field": key, "message": "not a credential field for this broker"}
                        for key in unknown
                    ],
                )
            try:
                token = cipher.encrypt(credentials)
            except CredentialError as exc:
                raise AccountValidationError(
                    str(exc), code=exc.code
                ) from exc

            fields = describe_fields(credentials)
            primary_key = next(
                (
                    key
                    for key in (
                        "password",
                        "access_token",
                        "client_secret",
                        "refresh_token",
                        "login",
                    )
                    if key in credentials
                ),
                fields[0] if fields else "",
            )
            hint = mask_value(str(credentials.get(primary_key, "")))

            existing = session.execute(
                select(AccountCredential).where(AccountCredential.account_id == row.id)
            ).scalars().first()
            if existing is None:
                existing = AccountCredential(
                    account_id=row.id,
                    ciphertext=token,
                    key_version=1,
                    fields=fields,
                    hint=hint,
                    updated_by=actor[:64],
                )
                session.add(existing)
            else:
                existing.ciphertext = token
                existing.fields = fields
                existing.hint = hint
                existing.updated_by = actor[:64]
                existing.updated_at = _utc_now()
            row.verification_detail = "credentials stored; connection not verified"
            if row.status == "registered":
                row.status = "verification_pending"
            session.commit()
            session.refresh(existing)
            view = self._credential_view(existing)
            environment = row.environment
            broker = row.broker
        finally:
            session.close()

        self._audit(
            account_id,
            action="credentials.set",
            actor=actor,
            new={"fields": view["fields"], "hint": view["hint"]},
            detail=f"{broker}/{environment}: {len(view['fields'])} field(s) encrypted",
        )
        #: Field names and the last-four hint only. The credentials themselves are
        #: not in this message, and `scrub_text` is a second line of defence.
        self._announce(
            "account_credentials_written",
            f"credentials stored for {broker}/{environment} account by {actor}"
            f" ({', '.join(view['fields'])})",
            account_id=account_id,
            broker=broker,
            environment=environment,
            fields=",".join(view["fields"])[:200],
            hint=view.get("hint", ""),
        )
        return {
            "account_id": account_id,
            "environment": environment,
            "credentials": view,
            "note": (
                "Stored encrypted. No value is returned by any endpoint; only the "
                "field names and a last-four hint are shown."
            ),
        }

    def delete_credentials(
        self,
        account_id: str,
        *,
        actor: str = "operator",
        owner_scope: str | None = None,
    ) -> dict:
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            existing = session.execute(
                select(AccountCredential).where(AccountCredential.account_id == row.id)
            ).scalars().first()
            removed = existing is not None
            if existing is not None:
                session.delete(existing)
            row.verification_detail = "credentials removed"
            session.commit()
        finally:
            session.close()
        self._audit(
            account_id,
            action="credentials.delete",
            actor=actor,
            old={"present": removed},
            new={"present": False},
        )
        self._announce(
            "account_credentials_cleared",
            f"credentials removed from account {account_id} by {actor}",
            account_id=account_id,
            removed=removed,
        )
        return {"account_id": account_id, "removed": removed}

    def get_credentials(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict[str, str]:
        """Decrypted credentials, for an engine building its own session.

        Deliberately *not* exposed by any HTTP route: it exists so M2/M3 can
        construct one account's broker session without reading the environment.
        """

        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            existing = session.execute(
                select(AccountCredential).where(AccountCredential.account_id == row.id)
            ).scalars().first()
            if existing is None:
                raise AccountNotFound(
                    "no credentials have been stored for this account",
                    code="CREDENTIALS_MISSING",
                )
            ciphertext = existing.ciphertext
        finally:
            session.close()
        cipher = self.cipher()
        try:
            return cipher.decrypt(ciphertext)
        except CredentialError as exc:
            raise AccountValidationError(str(exc), code=exc.code) from exc

    def verify_connection(
        self,
        account_id: str,
        *,
        actor: str = "operator",
        owner_scope: str | None = None,
    ) -> dict:
        """Open the account's own read-only broker session and read its snapshot.

        The result is one of: ``verified`` (real broker data, with a capture
        time), ``failed`` (authentication/transport/parse), ``unsupported``
        (no per-account session exists for that broker yet, e.g. MT5 until M3)
        or ``locked`` (a live account in this build).
        """

        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            credential = session.execute(
                select(AccountCredential).where(AccountCredential.account_id == row.id)
            ).scalars().first()
            account_view = {
                "id": row.id,
                "name": row.name,
                "broker": row.broker,
                "environment": row.environment,
                "symbols": list(row.symbols or []),
            }
            ciphertext = credential.ciphertext if credential else ""
            fields = list(credential.fields or []) if credential else []
        finally:
            session.close()

        if not ciphertext:
            result = VerificationResult(
                broker=account_view["broker"],
                environment=account_view["environment"],
                verified=False,
                code="CREDENTIALS_MISSING",
                detail="No credentials are stored for this account.",
                attempted=False,
            )
            self._apply_verification(account_id, scope, result, actor=actor)
            return {
                "account_id": account_id,
                "credential_fields": fields,
                **result.to_dict(),
            }

        try:
            credentials = self.cipher().decrypt(ciphertext)
        except CredentialError as exc:
            result = VerificationResult(
                broker=account_view["broker"],
                environment=account_view["environment"],
                verified=False,
                code=str(getattr(exc, "code", "CREDENTIAL_DECRYPT_FAILED")),
                detail=str(exc),
                attempted=True,
            )
            self._apply_verification(account_id, scope, result, actor=actor)
            return {
                "account_id": account_id,
                "credential_fields": fields,
                **result.to_dict(),
            }

        verifier = self._verifier_factory(account_view["broker"])
        if verifier is None:
            result = VerificationResult(
                broker=account_view["broker"],
                environment=account_view["environment"],
                verified=False,
                code="UNSUPPORTED_BROKER",
                detail=f"no verifier exists for {account_view['broker']!r}",
                attempted=False,
            )
        else:
            result = verifier.verify(account_view, credentials)

        self._apply_verification(account_id, scope, result, actor=actor)
        return {
            "account_id": account_id,
            "credential_fields": fields,
            **result.to_dict(),
        }

    def _apply_verification(
        self,
        account_id: str,
        scope: str,
        result: VerificationResult,
        *,
        actor: str,
    ) -> None:
        """Persist the outcome.  A snapshot is stored only when it was observed."""

        session = self._session()
        try:
            row = session.get(TradingAccount, account_id)
            if row is None or row.owner_scope != scope:  # pragma: no cover - guarded
                return
            snapshot = result.snapshot or {}
            if result.verified and snapshot:
                row.status = "verified"
                row.last_verified_at = result.verified_at
                row.verification_detail = result.detail[:240]
                if snapshot.get("account_id"):
                    row.account_number = str(snapshot["account_id"])[:64]
                if snapshot.get("currency"):
                    row.currency = str(snapshot["currency"]).upper()[:8]
                leverage = snapshot.get("leverage")
                if leverage:
                    row.leverage = float(leverage)
                row.last_balance = snapshot.get("balance")
                row.last_equity = snapshot.get("equity")
                row.last_margin_used = snapshot.get("margin_used")
                row.last_snapshot_at = result.verified_at
                row.last_snapshot_note = (
                    f"{snapshot.get('broker') or row.broker} "
                    f"{snapshot.get('environment') or row.environment} snapshot; "
                    f"equity source: {snapshot.get('equity_source') or 'unknown'}"
                )[:240]
            else:
                if row.status == "registered":
                    row.status = "verification_pending"
                row.verification_detail = (
                    f"{result.code}: {result.detail}" if result.code else result.detail
                )[:240]
            session.commit()
        finally:
            session.close()

        self._audit(
            account_id,
            action="account.verify",
            actor=actor,
            new={
                "status": result.status,
                "code": result.code,
                "snapshot": bool(result.snapshot),
            },
            validation="ok" if result.verified else "unverified",
            detail=result.detail,
        )

    # --- credential merge (OAuth token refresh) -----------------------
    def merge_credentials(
        self,
        account_id: str,
        patch: dict[str, str],
        *,
        actor: str = "system",
        owner_scope: str | None = None,
    ) -> dict:
        """Merge fields into the stored blob without touching the others.

        Used by the OAuth refresh path: a new access/refresh token pair is
        written, while the client id and secret stay exactly as they were.
        """

        if not isinstance(patch, dict) or not patch:
            raise AccountValidationError("a credential merge needs at least one field")
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        cipher = self.cipher()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            allowed = set(CREDENTIAL_FIELDS.get(row.broker, ()))
            unknown = sorted({str(key).lower() for key in patch} - allowed)
            if unknown:
                raise AccountValidationError(
                    f"unknown credential field(s) for {row.broker}: {', '.join(unknown)}",
                    code="CREDENTIAL_FIELD_UNKNOWN",
                )
            credential = session.execute(
                select(AccountCredential).where(AccountCredential.account_id == row.id)
            ).scalars().first()
            if credential is None:
                raise AccountNotFound(
                    "no credentials have been stored for this account",
                    code="CREDENTIALS_MISSING",
                )
            current = cipher.decrypt(credential.ciphertext)
            merged = {**current, **{str(k).lower(): str(v) for k, v in patch.items()}}
            try:
                token = cipher.encrypt(merged)
            except CredentialError as exc:
                raise AccountValidationError(str(exc), code=exc.code) from exc
            fields = describe_fields(merged)
            primary = next(
                (
                    key
                    for key in ("password", "access_token", "client_secret", "refresh_token", "login")
                    if key in merged
                ),
                fields[0] if fields else "",
            )
            credential.ciphertext = token
            credential.fields = fields
            credential.hint = mask_value(str(merged.get(primary, "")))
            credential.updated_by = actor[:64]
            credential.updated_at = _utc_now()
            session.commit()
            view = self._credential_view(credential)
        finally:
            session.close()

        self._audit(
            account_id,
            action="credentials.merge",
            actor=actor,
            new={"fields": sorted(str(k).lower() for k in patch), "hint": view["hint"]},
            detail="token metadata updated",
        )
        return {"account_id": account_id, "credentials": view}

    def refresh_access_token(
        self,
        account_id: str,
        *,
        actor: str = "operator",
        owner_scope: str | None = None,
    ) -> dict:
        """Refresh one account's cTrader access token, keeping its secret.

        The provider invalidates the old refresh token on use, so the new pair
        is merged into the same encrypted blob in one transaction.  No token
        value is returned: only its shape and expiry.
        """

        from app.broker.ctrader_oauth import CTraderOAuth, OAuthError

        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        credentials = self.get_credentials(account_id, owner_scope=scope)
        refresh_token = (credentials.get("refresh_token") or "").strip()
        if not refresh_token:
            raise AccountValidationError(
                "no refresh token is stored for this account; complete the OAuth "
                "authorisation again",
                code="REFRESH_TOKEN_MISSING",
            )
        client_id = (credentials.get("client_id") or self.config.ctrader_client_id or "").strip()
        client_secret = (
            credentials.get("client_secret")
            or self.config.ctrader_client_secret.get_secret_value()
        ).strip()
        try:
            oauth = CTraderOAuth(
                client_id,
                client_secret,
                redirect_uri=self.config.ctrader_oauth_redirect_uri,
            )
            token = oauth.refresh(refresh_token)
        except OAuthError as exc:
            raise AccountValidationError(
                str(exc), code=exc.code
            ) from exc
        except Exception as exc:  # noqa: BLE001 - configuration refusal
            raise AccountValidationError(str(exc), code="OAUTH_CLIENT_NOT_CONFIGURED") from exc

        self.merge_credentials(
            account_id, token.to_credentials(), actor=actor, owner_scope=scope
        )
        self._audit(
            account_id,
            action="oauth.refresh",
            actor=actor,
            new={"expires_at": token.expires_at.isoformat()},
            detail="access and refresh token replaced",
        )
        return {
            "account_id": account_id,
            "token": token.masked(),
            "note": (
                "The provider invalidated the previous refresh token. Both new "
                "tokens are stored encrypted; neither is returned here."
            ),
        }

    # --- live authorisation (per account) -----------------------------
    def request_live_authorisation(
        self,
        account_id: str,
        *,
        acknowledgement: str,
        actor: str = "operator",
        owner_scope: str | None = None,
    ) -> dict:
        """Record a live-authorisation request, and activate it only when permitted.

        The request is always captured with an actor and a timestamp so the audit
        trail exists even when activation is refused. Activation requires the
        deployment to permit live trading (the AM-1 conjunction, not one flag);
        otherwise the answer is a recorded request, never a silent enablement.
        """

        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            if row.environment != "live":
                raise AccountValidationError(
                    "this account is a demo account; live authorisation does not apply",
                    code="ENVIRONMENT_MISMATCH",
                )
            supplied = (acknowledgement or "").strip()
            if supplied != LIVE_ACKNOWLEDGEMENT_PHRASE:
                raise AccountValidationError(
                    "the acknowledgement phrase does not match",
                    code="ACKNOWLEDGEMENT_MISMATCH",
                    errors=[
                        {
                            "field": "acknowledgement",
                            "message": f"must be exactly: {LIVE_ACKNOWLEDGEMENT_PHRASE}",
                        }
                    ],
                )
            deployment_permits = bool(self.config.live_trading_permitted)
            if deployment_permits:
                row.live_trading_authorised = True
                row.live_authorisation_state = "authorised"
                row.live_authorised_at = _utc_now()
                row.live_authorised_by = actor[:64]
                state = "authorised"
            else:
                row.live_trading_authorised = False
                row.live_authorisation_state = "requested"
                row.live_authorised_at = None
                row.live_authorised_by = actor[:64]
                state = "requested"
            session.commit()
        finally:
            session.close()

        self._audit(
            account_id,
            action="account.live_authorisation.request",
            actor=actor,
            new={"state": state, "deployment_permits": deployment_permits},
            detail="acknowledgement verified" if state == "requested" else "activated",
        )
        #: An authorisation decision is the single most important thing an admin
        #: can be told about, whether it activated or was recorded and refused by
        #: the deployment. The two are different events on purpose.
        self._announce(
            "live_authorisation_granted" if state == "authorised" else "live_authorisation_requested",
            (
                f"LIVE authorisation activated for account {account_id} by {actor}"
                if state == "authorised"
                else f"live authorisation requested for {account_id} by {actor}, "
                "recorded but refused by this deployment (LIVE_TRADING_ENABLED is false)"
            ),
            account_id=account_id,
            state=state,
            deployment_permits=deployment_permits,
        )
        return {
            "account_id": account_id,
            "state": state,
            "activated": state == "authorised",
            "execution_mode": "live" if state == "authorised" else "disabled",
            "code": None if state == "authorised" else "LIVE_TRADING_DISABLED_BY_DEPLOYMENT",
            "detail": (
                "Authorisation activated for this account."
                if state == "authorised"
                else (
                    "The request is recorded and the acknowledgement is correct, but "
                    "LIVE_TRADING_ENABLED is false in this deployment, so live "
                    "execution cannot be activated. No order path was opened."
                )
            ),
        }

    def revoke_live_authorisation(
        self,
        account_id: str,
        *,
        actor: str = "operator",
        owner_scope: str | None = None,
    ) -> dict:
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            was = bool(row.live_trading_authorised)
            row.live_trading_authorised = False
            row.live_authorisation_state = "revoked"
            row.live_authorised_at = None
            row.live_authorised_by = ""
            if row.execution_mode == "live":
                row.execution_mode = "disabled"
            session.commit()
        finally:
            session.close()
        self._audit(
            account_id,
            action="account.live_authorisation.revoke",
            actor=actor,
            old={"authorised": was},
            new={"authorised": False},
        )
        self._announce(
            "live_authorisation_revoked",
            f"live authorisation revoked for account {account_id} by {actor}"
            + ("" if was else " (it was not authorised)"),
            account_id=account_id,
            was_authorised=was,
        )
        return {
            "account_id": account_id,
            "state": "revoked",
            "authorised": False,
            "was_authorised": was,
        }

    # --- engine registration ------------------------------------------
    def register_engine(
        self,
        account_id: str,
        *,
        actor: str = "operator",
        owner_scope: str | None = None,
        config: dict | None = None,
    ) -> dict:
        """Register (idempotently) the one engine an account may own."""

        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        if config is not None and not isinstance(config, dict):
            raise AccountValidationError(
                "config must be an object",
                errors=[{"field": "config", "message": "must be an object"}],
            )
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            existing = session.execute(
                select(TradingEngineRecord).where(TradingEngineRecord.account_id == row.id)
            ).scalars().first()
            if existing is not None:
                public = self._public_engine(existing)
                public["created"] = False
                return public
            engine = TradingEngineRecord(
                engine_id=str(uuid.uuid4()),
                account_id=row.id,
                state="STOPPED",
                strategy_key=(config or {}).get("strategy_key", row.strategy_key),
                risk_profile=(config or {}).get("risk_profile", row.risk_profile),
                symbols=list((config or {}).get("symbols", row.symbols or [])),
                timeframes=list((config or {}).get("timeframes", row.timeframes or [])),
                config=dict(config or {}),
            )
            session.add(engine)
            session.commit()
            session.refresh(engine)
            public = self._public_engine(engine)
        finally:
            session.close()

        self._audit(
            account_id,
            action="engine.register",
            actor=actor,
            new={"engine_id": public["engine_id"], "state": "STOPPED"},
            detail="registered; start and stop it from /api/engines",
        )
        public["created"] = True
        return public

    def get_engine(
        self, account_id: str, *, owner_scope: str | None = None
    ) -> dict | None:
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            row = self._load_account(session, account_id, scope)
            engine = session.execute(
                select(TradingEngineRecord).where(TradingEngineRecord.account_id == row.id)
            ).scalars().first()
            return self._public_engine(engine) if engine else None
        finally:
            session.close()

    def list_engines(self, *, owner_scope: str | None = None) -> list[dict]:
        scope = (owner_scope or self.config.owner_scope or "default").strip().lower()
        session = self._session()
        try:
            rows = session.execute(
                select(TradingEngineRecord, TradingAccount)
                .join(TradingAccount, TradingAccount.id == TradingEngineRecord.account_id)
                .where(
                    TradingAccount.owner_scope == scope,
                    TradingAccount.is_deleted.is_(False),
                )
                .order_by(TradingEngineRecord.state, TradingAccount.name)
            ).all()
            result = []
            for engine, account in rows:
                payload = self._public_engine(engine)
                payload["account"] = {
                    "id": account.id,
                    "name": account.name,
                    "broker": account.broker,
                    "environment": account.environment,
                }
                result.append(payload)
            return result
        finally:
            session.close()

    # --- views --------------------------------------------------------
    @staticmethod
    def _credential_view(credential: AccountCredential | None) -> dict:
        if credential is None:
            return {
                "present": False,
                "fields": [],
                "hint": "",
                "updated_at": None,
                "updated_by": "",
                "encrypted": True,
            }
        return {
            "present": True,
            "fields": list(credential.fields or []),
            "hint": credential.hint,
            "updated_at": _iso(credential.updated_at),
            "updated_by": credential.updated_by,
            "encrypted": True,
        }

    @staticmethod
    def _attach_paper_summary(session, row: TradingAccount, public: dict) -> None:
        """Attach this paper account's own virtual money to the registry payload.

        A registry row alone could only say what execution mode was configured.
        The console needs the balance, equity, margin and position count of *this*
        ledger; reading another account's numbers would be worse than showing
        none, so the lookup is by ``trading_account_id`` and a failure yields
        ``paper: None`` rather than an invented figure.
        """

        if not public.get("is_paper"):
            return
        from app.db.models import PaperAccount as PaperAccountModel

        ledger_row = session.execute(
            select(PaperAccountModel).where(
                PaperAccountModel.trading_account_id == row.id
            )
        ).scalars().first()
        if ledger_row is None:
            public["paper"] = None
            return
        try:
            from app.paper.wallet import PaperWallet

            public["paper"] = PaperWallet(session, row).summary(settle=False)
        except Exception as exc:  # noqa: BLE001 - a read failure is reported, not hidden
            logger.warning(
                "Paper summary unavailable for account %s: %s",
                row.id,
                type(exc).__name__,
                extra={"event": "paper_summary_failed", "account": row.id},
            )
            public["paper"] = None

    @classmethod
    def _public_account(
        cls, row: TradingAccount, *, credential: AccountCredential | None
    ) -> dict:
        return {
            "id": row.id,
            "name": row.name,
            "broker": row.broker,
            "environment": row.environment,
            "broker_connection_id": row.broker_connection_id,
            "owner_scope": row.owner_scope,
            "account": mask_account_number(row.account_number),
            "currency": row.currency,
            "leverage": row.leverage,
            "status": row.status,
            "is_enabled": bool(row.is_enabled),
            "execution_mode": row.execution_mode,
            #: A paper account is identified by its execution mode *or* its
            #: internal broker type: both mean "the ledger is the broker here".
            "is_paper": row.execution_mode == "paper" or row.broker == "paper",
            "account_type": (
                "PAPER"
                if row.execution_mode == "paper" or row.broker == "paper"
                else row.environment.upper()
            ),
            "live_authorisation_state": row.live_authorisation_state,
            "live_trading_authorised": bool(row.live_trading_authorised),
            "live_authorised_at": _iso(row.live_authorised_at),
            "live_authorised_by": row.live_authorised_by,
            "strategy_key": row.strategy_key,
            "risk_profile": row.risk_profile,
            "symbols": list(row.symbols or []),
            "timeframes": list(row.timeframes or []),
            "settings": dict(row.settings or {}),
            "credentials": cls._credential_view(credential),
            "last_verified_at": _iso(row.last_verified_at),
            "verification_detail": row.verification_detail,
            # Observed money, with the time it was read. None means the broker
            # did not publish it; the console shows an em dash, never a zero.
            "last_balance": row.last_balance,
            "last_equity": row.last_equity,
            "last_margin_used": row.last_margin_used,
            "last_snapshot_at": _iso(row.last_snapshot_at),
            "last_snapshot_note": row.last_snapshot_note or "",
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    @staticmethod
    def _public_engine(engine: TradingEngineRecord) -> dict:
        return {
            "engine_id": engine.engine_id,
            "account_id": engine.account_id,
            "state": engine.state,
            "strategy_key": engine.strategy_key,
            "risk_profile": engine.risk_profile,
            "symbols": list(engine.symbols or []),
            "timeframes": list(engine.timeframes or []),
            "config": dict(engine.config or {}),
            "heartbeat_at": _iso(engine.heartbeat_at),
            "last_market_data_at": _iso(engine.last_market_data_at),
            "last_execution_at": _iso(engine.last_execution_at),
            "error_state": engine.error_state,
            "created_at": _iso(engine.created_at),
            "updated_at": _iso(engine.updated_at),
        }

    def summary(self, *, owner_scope: str | None = None) -> dict:
        """Counts for the console header.  No money, no invented totals."""

        accounts = self.list_accounts(owner_scope=owner_scope)
        engines = self.list_engines(owner_scope=owner_scope)
        by_broker: dict[str, int] = {}
        by_environment: dict[str, int] = {}
        for account in accounts:
            by_broker[account["broker"]] = by_broker.get(account["broker"], 0) + 1
            by_environment[account["environment"]] = (
                by_environment.get(account["environment"], 0) + 1
            )
        return {
            "accounts": len(accounts),
            "demo_accounts": by_environment.get("demo", 0),
            "live_accounts": by_environment.get("live", 0),
            "by_broker": by_broker,
            "by_environment": by_environment,
            "credentials_stored": sum(
                1 for account in accounts if account["credentials"]["present"]
            ),
            "live_authorised": sum(
                1 for account in accounts if account["live_trading_authorised"]
            ),
            "engines": len(engines),
            "engines_running": sum(
                1 for engine in engines if engine["state"] == "RUNNING"
            ),
            "currencies": sorted({account["currency"] for account in accounts}),
            "note": (
                "Counts only. Balances are reported per account by the adapter that "
                "owns them; nothing here sums different currencies."
            ),
        }
