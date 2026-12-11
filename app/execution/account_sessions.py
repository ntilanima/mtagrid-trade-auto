"""Broker sessions for the execution console come from the account registry.

The deployment environment is **configuration, not an account**.  ``.env`` can
name a cTrader account id and hold a token, and that used to be enough for the
Automated Trading console to open a broker session and show a balance for an
account nobody had ever registered — the panel displayed a funded demo account
the operator could not point to in Settings → Account registry.

That is the bug this module closes.  A session is now built from one
``trading_accounts`` row and *that row's* encrypted credentials:

* no routing entry, no adapter — the broker list comes from
  ``BROKER_ROUTING`` and every entry has to resolve to a registered account;
* no eligible account, no session — the refusal names the broker and how to fix
  it (``ACCOUNT_NOT_REGISTERED``), instead of silently reading the environment;
* more than one eligible account for the same broker, no session either
  (``ACCOUNT_AMBIGUOUS``) — the caller names ``account_id``; nobody guesses
  which funded account to trade;
* an account that exists but cannot trade says so and why
  (``ACCOUNT_NOT_EXECUTABLE``): retired, disabled, paper/disabled execution
  mode, or no credentials stored.

Everything downstream is unchanged: this only decides *whose* adapter is built.
The layer switch, the live conjunction, the per-account live authorisation, the
risk gate, the kill switch and the idempotent ledger all still decide at
submission time, and this module never reads or widens any of them
(CONSTITUTION Article 2.6).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.broker.base import BrokerAdapter
from app.broker.errors import BrokerError, BrokerNotConfigured
from app.config import Settings, settings
from app.engines.wiring import BROKER_MODES

__all__ = [
    "EXECUTABLE_STATUSES",
    "AccountAmbiguous",
    "AccountBrokerMismatch",
    "AccountNotExecutable",
    "AccountNotRegistered",
    "RegistrySession",
    "build_adapter",
    "build_registered_adapters",
    "eligible_accounts",
    "executability",
    "registry_report",
    "resolve",
    "routed_brokers",
]

logger = logging.getLogger(__name__)

#: The registry statuses an execution session may be opened for.  ``deleted``
#: and ``disabled`` are absences, not "not verified yet": a retired row keeps
#: its history and its last snapshot, and must never be traded again.
EXECUTABLE_STATUSES: tuple[str, ...] = (
    "registered",
    "verification_pending",
    "verified",
)

#: The brokers this platform has an execution adapter for.
BROKERS: tuple[str, ...] = ("mt5", "ctrader")


class AccountNotRegistered(BrokerError):
    """No registered account can be traded for this broker."""

    code = "ACCOUNT_NOT_REGISTERED"


class AccountNotExecutable(BrokerError):
    """The account exists but is not in a state that may trade."""

    code = "ACCOUNT_NOT_EXECUTABLE"


class AccountAmbiguous(BrokerError):
    """Several registered accounts match and the caller named none."""

    code = "ACCOUNT_AMBIGUOUS"


class AccountBrokerMismatch(BrokerError):
    """The named account belongs to a different broker than the request."""

    code = "ACCOUNT_BROKER_MISMATCH"


@dataclass(frozen=True)
class RegistrySession:
    """One registered account, ready to be given an adapter.

    ``credentials`` is decrypted material and is deliberately not part of any
    payload: :meth:`describe` returns identity only, and the dict itself is
    never logged.
    """

    account: Mapping[str, Any]
    credentials: Mapping[str, str]

    @property
    def broker(self) -> str:
        return str(self.account.get("broker") or "").strip().lower()

    @property
    def environment(self) -> str:
        return str(self.account.get("environment") or "").strip().lower()

    @property
    def account_id(self) -> str:
        return str(self.account.get("id") or "")

    @property
    def name(self) -> str:
        return str(self.account.get("name") or "")

    def describe(self) -> dict[str, Any]:
        """Dashboard-safe identity: which registered account this session is."""

        return {
            "source": "registry",
            "account_id": self.account_id,
            "name": self.name,
            #: Already masked by the registry (``****6696``); never the number.
            "account": self.account.get("account"),
            "broker": self.broker,
            "environment": self.environment,
            "execution_mode": self.account.get("execution_mode"),
            "status": self.account.get("status"),
        }


def routed_brokers(config: Settings | None = None) -> list[str]:
    """The brokers this deployment's routing would ever send an order to.

    One implementation, because the console's permission matrix, the connect
    flow and the engine's default adapters must agree about which brokers exist.
    """

    cfg = config or settings
    routing = str(getattr(cfg, "broker_routing", "mt5_only") or "mt5_only").lower()
    if routing == "mt5_only":
        return ["mt5"]
    if routing == "ctrader_only":
        return ["ctrader"]
    return list(BROKERS)


def executability(
    account: Mapping[str, Any], config: Settings | None = None
) -> str:
    """``""`` when this account may trade, otherwise a stable reason code.

    A diagnosis only — no permission is granted here.  The live conjunction and
    the account's own recorded live authorisation are still enforced by the
    per-account adapter, and the risk gate and ledger still decide on the order.
    """

    cfg = config or settings
    broker = str(account.get("broker") or "").strip().lower()
    if broker not in BROKERS:
        return "BROKER_UNSUPPORTED"
    #: Stored credentials are not a connection.  A real MT5 account needs the
    #: bridge it will actually talk to; without one the account is eligible for
    #: nothing and must be reported that way rather than as `ELIGIBLE`.
    if broker == "mt5" and not bool(getattr(cfg, "mt5_simulated", False)):
        if not bool(getattr(cfg, "mt5_enabled", False)):
            return "BROKER_DISABLED"
        if not (
            getattr(cfg, "mt5_bridge_url", "")
            and getattr(cfg, "mt5_bridge_token", "")
        ):
            return "BROKER_NOT_CONFIGURED"
    environment = str(account.get("environment") or "").strip().lower()
    if environment not in ("demo", "live"):
        return "ENVIRONMENT_INVALID"
    status = str(account.get("status") or "").strip().lower()
    if status == "deleted":
        return "ACCOUNT_RETIRED"
    if status == "disabled":
        return "ACCOUNT_DISABLED"
    if status not in EXECUTABLE_STATUSES:
        return f"ACCOUNT_STATUS_{status.upper() or 'UNKNOWN'}"
    if not bool(account.get("is_enabled", True)):
        return "ACCOUNT_DISABLED"
    mode = str(account.get("execution_mode") or "").strip().lower() or "disabled"
    if mode not in BROKER_MODES:
        #: ``paper`` trades this account's own ledger and ``disabled`` trades
        #: nothing; neither is a broker session, and neither is a failure.
        return f"EXECUTION_MODE_{mode.upper()}"
    if not bool((account.get("credentials") or {}).get("present")):
        return "CREDENTIALS_MISSING"
    return ""


def eligible_accounts(
    accounts: Sequence[Mapping[str, Any]],
    broker: str,
    config: Settings | None = None,
) -> list[Mapping[str, Any]]:
    """The registered accounts of ``broker`` that may be given a session."""

    name = (broker or "").strip().lower()
    return [
        account
        for account in accounts
        if str(account.get("broker") or "").strip().lower() == name
        and not executability(account, config)
    ]


def registered_accounts(
    config: Settings | None = None, *, service: Any | None = None
) -> list[dict]:
    """Every live row in the registry for this deployment's owner scope.

    Raises :class:`BrokerNotConfigured` when the registry cannot be read: a
    session is never built on a guess about which accounts exist.
    """

    from app.accounts import AccountError, AccountService

    cfg = config or settings
    if service is None:
        service = AccountService(config=cfg)
    try:
        return list(service.list_accounts())
    except AccountError as exc:
        raise BrokerNotConfigured(
            "the account registry could not be read, so no broker session can be "
            f"opened: {exc}",
            code="ACCOUNT_REGISTRY_UNAVAILABLE",
        ) from exc


def _not_registered(
    broker: str, accounts: Sequence[Mapping[str, Any]]
) -> AccountNotRegistered:
    """The refusal for a broker with no *eligible* account, with the real reason."""

    same_broker = [
        account
        for account in accounts
        if str(account.get("broker") or "").strip().lower() == broker
    ]
    if not same_broker:
        return AccountNotRegistered(
            f"no {broker} account is registered. The console opens broker "
            "sessions only for registered accounts: add one in Settings → "
            "Account registry (with its credentials), then connect again. "
            "Nothing is read from CTRADER_ACCOUNT_ID or MT5_LOGIN for identity.",
            code="ACCOUNT_NOT_REGISTERED",
        )
    detail = "; ".join(
        f"{account.get('name')!r} is {executability(account).lower().replace('_', ' ')}"
        for account in same_broker
    )
    return AccountNotRegistered(
        f"no {broker} account can trade: {detail}. Fix the account in Settings → "
        "Account registry (status, execution mode and stored credentials) and "
        "connect again.",
        code="ACCOUNT_NOT_REGISTERED",
    )


def _credentials(service: Any, account_id: str) -> dict[str, str]:
    from app.accounts import AccountError, AccountNotFound

    try:
        return dict(service.get_credentials(account_id))
    except AccountNotFound as exc:
        raise BrokerNotConfigured(
            "this account has no stored credentials, so no session can be "
            "opened for it: store them in Settings → Account registry",
            code="CREDENTIALS_MISSING",
        ) from exc
    except AccountError as exc:
        raise BrokerNotConfigured(str(exc), code="CREDENTIALS_UNAVAILABLE") from exc


def _session(account: Mapping[str, Any], service: Any) -> RegistrySession:
    return RegistrySession(
        account=dict(account),
        credentials=_credentials(service, str(account.get("id"))),
    )


def _service_for(config: Settings, service: Any | None) -> Any:
    if service is not None:
        return service
    from app.accounts import AccountService

    return AccountService(config=config)


def resolve(
    broker: str,
    *,
    account_id: str | None = None,
    config: Settings | None = None,
    service: Any | None = None,
) -> RegistrySession:
    """The registered account this session belongs to, or a named refusal."""

    cfg = config or settings
    name = (broker or "").strip().lower()
    if name not in BROKERS:
        raise BrokerNotConfigured(
            f"unknown broker {broker!r}; this build has adapters for {list(BROKERS)}",
            code="UNKNOWN_BROKER",
        )
    accounts = registered_accounts(cfg, service=service)
    registry = _service_for(cfg, service)

    if account_id:
        wanted = str(account_id).strip()
        row = next(
            (account for account in accounts if str(account.get("id")) == wanted),
            None,
        )
        if row is None:
            raise AccountNotRegistered(
                f"account {wanted} is not registered in this scope (retired rows "
                "are not listed). Choose a registered account or add one in "
                "Settings → Account registry.",
                code="ACCOUNT_NOT_REGISTERED",
            )
        row_broker = str(row.get("broker") or "").strip().lower()
        if row_broker != name:
            raise AccountBrokerMismatch(
                f"account {row.get('name')!r} is a {row_broker} account, not {name}",
                code="ACCOUNT_BROKER_MISMATCH",
            )
        reason = executability(row, cfg)
        if reason:
            raise AccountNotExecutable(
                f"account {row.get('name')!r} cannot trade: "
                f"{reason.lower().replace('_', ' ')}. Fix it in Settings → "
                "Account registry.",
                code="ACCOUNT_NOT_EXECUTABLE",
            )
        return _session(row, registry)

    eligible = eligible_accounts(accounts, name, cfg)
    if not eligible:
        raise _not_registered(name, accounts)
    if len(eligible) > 1:
        listed = ", ".join(
            f"{account.get('name')!r} ({account.get('id')})" for account in eligible
        )
        raise AccountAmbiguous(
            f"{len(eligible)} registered {name} accounts could be traded "
            f"({listed}) and the request named none. Name the account_id — the "
            "console never guesses which funded account to use.",
            code="ACCOUNT_AMBIGUOUS",
        )
    return _session(eligible[0], registry)


def build_adapter(
    session: RegistrySession, *, config: Settings | None = None
) -> BrokerAdapter:
    """Build this account's adapter through the engine factory's own seam.

    One seam, so the console and an account's supervised engine cannot drift
    apart about which gates a demo or live account passes.
    """

    from app.engines import factory as engine_factory

    return engine_factory.build_execution_adapter(
        dict(session.account), dict(session.credentials), config or settings
    )


def build_registered_adapters(
    config: Settings | None = None,
    *,
    service: Any | None = None,
    account_ids: Mapping[str, str] | None = None,
) -> tuple[dict[str, BrokerAdapter], dict[str, dict]]:
    """One adapter per routed broker, each from its registered account.

    Returns ``(adapters, provenance)``; ``provenance`` carries
    :meth:`RegistrySession.describe` under the adapter's key so every surface
    can say *which* registered account it is holding.  A broker that cannot
    resolve is logged with its code and left out — the caller decides whether
    that is fatal (the console) or a degraded start (an engine process).
    """

    cfg = config or settings
    adapters: dict[str, BrokerAdapter] = {}
    provenance: dict[str, dict] = {}
    for broker in routed_brokers(cfg):
        wanted = (account_ids or {}).get(broker)
        try:
            session = resolve(broker, account_id=wanted, config=cfg, service=service)
            adapters[broker] = build_adapter(session, config=cfg)
        except BrokerError as exc:
            logger.info(
                "No registered account could be given a session",
                extra={
                    "event": "broker_session_refused",
                    "broker": broker,
                    "code": exc.code,
                },
            )
            continue
        provenance[broker] = session.describe()
    return adapters, provenance


def registry_report(
    config: Settings | None = None, *, service: Any | None = None
) -> dict[str, Any]:
    """What the registry holds, and what the console could connect.

    A read-only panel payload: it opens no broker session, decrypts nothing and
    names each account's obstacle in a stable code so the console can explain a
    greyed-out Connect instead of guessing.
    """

    cfg = config or settings
    try:
        accounts = registered_accounts(cfg, service=service)
    except BrokerError as exc:
        return {
            "source": "trading_accounts",
            "available": False,
            "reason": exc.code,
            "detail": str(exc),
            "accounts": [],
            "brokers": {},
        }

    rows: list[dict[str, Any]] = []
    for account in accounts:
        reason = executability(account, cfg)
        rows.append(
            {
                "account_id": account.get("id"),
                "name": account.get("name"),
                "broker": account.get("broker"),
                "environment": account.get("environment"),
                "account": account.get("account"),
                "status": account.get("status"),
                "execution_mode": account.get("execution_mode"),
                "credentials_present": bool(
                    (account.get("credentials") or {}).get("present")
                ),
                "engine_state": (account.get("engine") or {}).get("state"),
                "eligible": not reason,
                "reason": reason or "ELIGIBLE",
            }
        )

    brokers: dict[str, dict] = {}
    for broker in routed_brokers(cfg):
        mine = [row for row in rows if row["broker"] == broker]
        eligible = [row for row in mine if row["eligible"]]
        brokers[broker] = {
            "registered": len(mine),
            "eligible": [row["account_id"] for row in eligible],
            "reason": (
                "ELIGIBLE"
                if eligible
                else (mine[0]["reason"] if mine else "ACCOUNT_NOT_REGISTERED")
            ),
        }

    available = any(entry["eligible"] for entry in brokers.values())
    return {
        "source": "trading_accounts",
        "available": available,
        "reason": "ELIGIBLE" if available else "ACCOUNT_NOT_REGISTERED",
        "detail": (
            "Sessions are opened for registered accounts only: an account id or a "
            "login in the deployment environment is not an account."
        ),
        "accounts": rows,
        "brokers": brokers,
    }
