"""Deployment readiness, checked against reality rather than a checklist.

Every check answers a question an operator would ask before trusting the
deployment, and every answer comes from the running configuration or the database.
Nothing here mutates state, contacts a broker, or prints a secret — the report is
safe to show in a browser and safe to run as a systemd ``ExecStartPre``.

Severities:

* ``ok`` — the check passed;
* ``warn`` — the deployment works, but a documented capability is missing or a
  hardening step is skipped (development only, or an optional integration);
* ``fail`` — the deployment is not fit to run: the API refuses the report as a
  whole (``ready: false``) and the script exits non-zero.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.config import settings

__all__ = ["Check", "report", "run_checks"]

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent.parent

OK = "ok"
WARN = "warn"
FAIL = "fail"


@dataclass
class Check:
    name: str
    status: str
    detail: str
    hint: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "hint": self.hint,
            "evidence": self.evidence,
        }


def _database_check() -> tuple[Check, bool]:
    from app.db.database import engine

    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        dialect = engine.dialect.name
    except Exception as exc:  # noqa: BLE001 - the failure *is* the result
        return (
            Check(
                "database",
                FAIL,
                f"the database cannot be reached ({type(exc).__name__})",
                "check DATABASE_URL, the server and its credentials",
            ),
            True,
        )
    if dialect == "sqlite":
        decent = settings.app_env in ("development", "test")
        return (
            Check(
                "database",
                OK if decent else FAIL,
                f"connected to {dialect}"
                + ("" if decent else " — production refuses SQLite"),
                "" if decent else "set DATABASE_URL to PostgreSQL",
                {"dialect": dialect},
            ),
            False,
        )
    return (
        Check("database", OK, f"connected to {dialect}", evidence={"dialect": dialect}),
        False,
    )


def _migration_check(database_failed: bool) -> Check:
    if database_failed:
        return Check(
            "migrations",
            FAIL,
            "the schema revision cannot be read while the database is unreachable",
        )
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from app.db.database import engine

    try:
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "migrations"))
        head = ScriptDirectory.from_config(config).get_current_head()
        with engine.connect() as connection:
            current = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001 - a missing table is a real answer
        message = str(exc).lower()
        bootstrap_managed = "alembic_version" in message and settings.app_env in (
            "development",
            "test",
        )
        return Check(
            "migrations",
            WARN if bootstrap_managed else FAIL,
            (
                "no alembic_version table: this development database is managed by "
                "the boot bootstrap rather than by migrations"
                if bootstrap_managed
                else f"the schema revision could not be read ({type(exc).__name__})"
            ),
            "" if bootstrap_managed else "run `alembic upgrade head`",
        )
    if current == head:
        return Check(
            "migrations", OK, f"at head ({head})", evidence={"current": current, "head": head}
        )
    return Check(
        "migrations",
        FAIL,
        f"database is at {current or 'no revision'}, code expects {head}",
        "run `alembic upgrade head` before starting the API",
        {"current": current, "head": head},
    )


def _credential_check() -> Check:
    if settings.credential_key_configured:
        return Check(
            "credential_encryption",
            OK,
            "CREDENTIAL_ENCRYPTION_KEY is set; stored broker credentials can be read",
        )
    return Check(
        "credential_encryption",
        WARN,
        "no CREDENTIAL_ENCRYPTION_KEY: credentials cannot be stored or read",
        "generate one with `python -m app.credentials.cipher --generate`",
    )


def _auth_check() -> Check:
    if settings.api_auth_enabled:
        return Check("api_authentication", OK, "API key authentication is enabled")
    if settings.app_env in ("staging", "production"):
        return Check(
            "api_authentication",
            FAIL,
            "authentication is disabled in a deployed environment",
            "set API_AUTH_ENABLED=true and API_KEY",
        )
    return Check(
        "api_authentication",
        WARN,
        "authentication is disabled (acceptable on a local workstation only)",
        "set API_AUTH_ENABLED=true before exposing this instance",
    )


def _kill_switch_check() -> Check:
    from app.execution.control import GLOBAL_SCOPE, DatabaseExecutionControl

    try:
        record = DatabaseExecutionControl().load(GLOBAL_SCOPE)
    except Exception as exc:  # noqa: BLE001 - unreadable is not safe
        return Check(
            "kill_switch",
            FAIL,
            f"the kill switch cannot be read ({type(exc).__name__}); orders fail closed",
            "check the execution_control table",
        )
    return Check(
        "kill_switch",
        OK,
        "halted" if record.halted else "released",
        evidence={"halted": bool(record.halted), "reason": record.halt_reason or ""},
    )


def _runner_check() -> Check:
    if settings.engine_runner == "process":
        return Check(
            "engine_isolation",
            OK,
            "process-per-engine: one child process per account",
        )
    return Check(
        "engine_isolation",
        WARN,
        "thread-per-engine: engines share the API process, so a hard crash stops them all",
        "set ENGINE_RUNNER=process (needs a restart)",
    )


def _frontend_check() -> Check:
    index = ROOT / "frontend" / "dist" / "index.html"
    if index.exists():
        return Check("console_build", OK, "frontend/dist/index.html is present")
    return Check(
        "console_build",
        WARN,
        "the operator console has not been built",
        "run `npm run build` in frontend/ (the Docker image does this for you)",
    )


def _docs_check() -> Check:
    if settings.app_env in ("staging", "production") and settings.docs_available:
        return Check(
            "api_docs",
            WARN,
            "the interactive API documentation is served in a deployed environment",
            "set DOCS_AVAILABLE=false",
        )
    return Check("api_docs", OK, "documentation exposure matches the environment")


def _broker_checks() -> list[Check]:
    from app.accounts import AccountService

    try:
        accounts = AccountService().list_accounts()
    except Exception as exc:  # noqa: BLE001 - the account table may not exist yet
        return [
            Check(
                "accounts",
                FAIL,
                f"the account registry could not be read ({type(exc).__name__})",
                "run `alembic upgrade head`",
            )
        ]

    checks: list[Check] = []
    mt5 = [account for account in accounts if account["broker"] == "mt5"]
    if mt5:
        configured = bool(settings.mt5_bridge_url and settings.mt5_bridge_token)
        checks.append(
            Check(
                "mt5_gateway",
                OK if configured else WARN,
                f"{len(mt5)} MT5 account(s); "
                + ("gateway configured" if configured else "gateway not configured"),
                "" if configured else "set MT5_BRIDGE_URL and MT5_BRIDGE_TOKEN",
            )
        )
    ctrader = [account for account in accounts if account["broker"] == "ctrader"]
    if ctrader:
        configured = bool(
            settings.ctrader_client_id
            and settings.ctrader_client_secret.get_secret_value()
        )
        checks.append(
            Check(
                "ctrader_oauth",
                OK if configured else WARN,
                f"{len(ctrader)} cTrader account(s); "
                + (
                    "OAuth client configured"
                    if configured
                    else "OAuth client not configured"
                ),
                "" if configured else "set CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET",
            )
        )
    return checks


def run_checks() -> list[Check]:
    database, database_failed = _database_check()
    checks = [
        database,
        _migration_check(database_failed),
        Check(
            "environment",
            OK,
            f"{settings.app_env} · {settings.trading_mode} · live trading "
            + ("ENABLED" if settings.live_trading_enabled else "locked"),
            evidence={
                "app_env": settings.app_env,
                "trading_mode": settings.trading_mode,
                "live_trading_enabled": bool(settings.live_trading_enabled),
            },
        ),
        _auth_check(),
        _credential_check(),
        _kill_switch_check(),
        _runner_check(),
        _docs_check(),
        _frontend_check(),
    ]
    checks.extend(_broker_checks())
    return checks


def report() -> dict[str, Any]:
    """The readiness report: ``ready`` is true only when no check failed."""

    checks = run_checks()
    counts = {OK: 0, WARN: 0, FAIL: 0}
    for check in checks:
        counts[check.status] = counts.get(check.status, 0) + 1
    failed = [check for check in checks if check.status == FAIL]
    return {
        "ready": not failed,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "app_env": settings.app_env,
            "trading_mode": settings.trading_mode,
            "engine_runner": settings.engine_runner,
            "version": settings.app_version,
        },
        "counts": counts,
        "blocking": [check.name for check in failed],
        "checks": [check.to_dict() for check in checks],
        "note": (
            "Readiness checks are self-contained: no broker is contacted and no "
            "secret is printed. Warnings are capabilities, not failures."
        ),
    }
