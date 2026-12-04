#!/usr/bin/env python3
"""Prove the Alembic chain runs on PostgreSQL, in a scratch database.

SQLite is what development uses; production refuses to boot on it. This script
closes the gap that CI cannot see: it creates a **new** database, runs
``alembic upgrade head`` against it, checks the M1 tables exist, then drops the
database again. The configured application database is never touched.

Usage::

    # any URL for a PostgreSQL server you may create databases on
    POSTGRES_VERIFY_URL=postgresql+psycopg://user:pass@localhost:5432/postgres \\
        python scripts/verify_postgres.py

Exit codes: 0 verified · 1 failed · 2 no PostgreSQL URL configured.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_TABLES = (
    "broker_connections",
    "trading_accounts",
    "account_credentials",
    "trading_engine_records",
    "configuration_entries",
    "configuration_revisions",
)


def _url() -> str:
    return (
        os.environ.get("POSTGRES_VERIFY_URL")
        or os.environ.get("DATABASE_URL")
        or ""
    ).strip()


def _maintenance_engine(url: str):
    parsed = make_url(url)
    if not parsed.drivername.startswith("postgresql"):
        raise SystemExit(
            "verify_postgres: this script needs a postgresql+psycopg:// URL "
            "(set POSTGRES_VERIFY_URL)"
        )
    # Connect to the maintenance database so the scratch one can be created.
    return parsed, create_engine(parsed.set(database=parsed.database or "postgres"))


def main() -> int:
    url = _url()
    if not url:
        print(
            "verify_postgres: no PostgreSQL URL configured. Set "
            "POSTGRES_VERIFY_URL=postgresql+psycopg://user:pass@host:5432/postgres "
            "and run again. SQLite was verified by `pytest tests/test_migrations.py`.",
            file=sys.stderr,
        )
        return 2

    parsed, engine = _maintenance_engine(url)
    scratch = f"mtaagrid_verify_{uuid.uuid4().hex[:8]}"
    print(f"verify_postgres: creating scratch database {scratch}")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text(f'CREATE DATABASE "{scratch}"'))

    scratch_url = str(parsed.set(database=scratch))
    env = {**os.environ, "DATABASE_URL": scratch_url, "APP_ENV": "development"}
    try:
        print("verify_postgres: alembic upgrade head")
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            print(result.stdout, file=sys.stderr)
            print(result.stderr, file=sys.stderr)
            print("verify_postgres: FAILED (alembic upgrade)", file=sys.stderr)
            return 1

        scratch_engine = create_engine(scratch_url)
        try:
            inspector = inspect(scratch_engine)
            tables = set(inspector.get_table_names())
            missing = [name for name in REQUIRED_TABLES if name not in tables]
            if missing:
                print(
                    "verify_postgres: FAILED missing tables: " + ", ".join(missing),
                    file=sys.stderr,
                )
                return 1
            with scratch_engine.connect() as connection:
                revision = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
            columns = {col["name"] for col in inspector.get_columns("configuration_entries")}
            assert {"scope_type", "scope_id", "section", "values"} <= columns
        finally:
            scratch_engine.dispose()

        print(f"verify_postgres: OK — head {revision}, {len(REQUIRED_TABLES)} tables present")
        return 0
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{scratch}"'))
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
