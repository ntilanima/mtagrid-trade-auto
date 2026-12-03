"""Schema preparation for local development.

Production uses Alembic (``alembic upgrade head``).  For local SQLite use we
still need the app to boot on a machine that may hold an older starter
database.  Instead of deleting user data, an incompatible legacy table is
renamed to ``<table>_legacy_v0`` and the new schema is created alongside it.
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from app.db.database import Base
from app.db import models  # noqa: F401  (register metadata)

logger = logging.getLogger(__name__)

LEGACY_SUFFIX = "_legacy_v0"


def _index_names(inspector, table_name: str) -> list[str]:  # noqa: ANN001
    """Index names that would collide with the new schema."""

    return [
        index["name"]
        for index in inspector.get_indexes(table_name)
        if index.get("name") and not index["name"].startswith("sqlite_")
    ]


def prepare_database(engine: Engine) -> list[str]:
    """Create missing tables and quarantine incompatible legacy tables."""

    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    quarantined: list[str] = []

    for table in Base.metadata.sorted_tables:
        if table.name not in existing:
            continue
        current_columns = {column["name"] for column in inspector.get_columns(table.name)}
        expected_columns = {column.name for column in table.columns}
        if expected_columns.issubset(current_columns):
            continue

        legacy_name = f"{table.name}{LEGACY_SUFFIX}"
        if legacy_name in existing:
            logger.warning(
                "Legacy table %s already quarantined; leaving both in place", table.name
            )
            continue

        # SQLite and PostgreSQL keep index names on rename, and SQLite index
        # names are global.  Rename and drop the old indexes in one
        # transaction so the new table can create its own indexes.
        old_indexes = _index_names(inspector, table.name)
        with engine.begin() as connection:
            connection.execute(text(f'ALTER TABLE "{table.name}" RENAME TO "{legacy_name}"'))
            for index_name in old_indexes:
                connection.execute(text(f'DROP INDEX IF EXISTS "{index_name}"'))
        quarantined.append(table.name)
        logger.warning(
            "Incompatible legacy table %s renamed to %s (data preserved)",
            table.name,
            legacy_name,
        )

    Base.metadata.create_all(engine)
    return quarantined
