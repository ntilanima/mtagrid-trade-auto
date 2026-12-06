"""Schema preparation for local development.

Production uses Alembic (``alembic upgrade head``).  For local SQLite use we
still need the app to boot on a machine that may hold an older starter
database.  Instead of deleting user data, an incompatible legacy table is
renamed to ``<table>_legacy_v0`` and the new schema is created alongside it.

Renaming a table is not a private act: SQLite (since 3.25) and PostgreSQL both
rewrite the foreign keys of *other* tables so they keep pointing at the renamed
parent.  After a quarantine the children therefore still reference
``trading_accounts_legacy_v0`` instead of the new ``trading_accounts``, and an
insert into them fails with ``FOREIGN KEY constraint failed`` — storing an
account credential or registering an engine becomes impossible on a database
that was ever upgraded.  :func:`repair_dangling_foreign_keys` rebuilds those
children against the live schema and is called on every boot, so it is also the
repair path for a database damaged by an earlier version of this module.
"""

from __future__ import annotations

import logging

from sqlalchemy import (
    CreateTable,
    inspect,
    literal,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateIndex

from app.db.database import Base
from app.db import models  # noqa: F401  (register metadata)

logger = logging.getLogger(__name__)

LEGACY_SUFFIX = "_legacy_v0"

#: The placeholder ``strategy_key`` seeded by migration 0010. It names no
#: registered strategy, so an engine carrying it cannot start.
LEGACY_STRATEGY_KEY = "ema_trend"
DEFAULT_STRATEGY_KEY = "ema_trend_rsi_adx"
REPAIR_SUFFIX = "_repair_tmp"


def _index_names(inspector, table_name: str) -> list[str]:  # noqa: ANN001
    """Index names that would collide with the new schema."""

    return [
        index["name"]
        for index in inspector.get_indexes(table_name)
        if index.get("name") and not index["name"].startswith("sqlite_")
    ]


def _in_place_additions(table, current_columns: set[str]):  # noqa: ANN001
    """Missing columns that can be added without dropping or renaming anything.

    An additive migration (a new nullable column) must not quarantine a table
    that holds real audit rows. A *required* column cannot be added to a table
    with rows unless it carries a server default, so that case still falls back
    to quarantine.
    """

    missing = [column for column in table.columns if column.name not in current_columns]
    if not missing:
        return []
    if all(
        column.nullable or column.server_default is not None for column in missing
    ):
        return missing
    return []


def _dangling_foreign_keys(inspector, table_name: str) -> list[dict]:  # noqa: ANN001
    """Foreign keys of ``table_name`` that still point at a quarantined table."""

    try:
        keys = inspector.get_foreign_keys(table_name)
    except Exception:  # noqa: BLE001 - an unreadable table is left alone
        return []
    return [
        key
        for key in keys
        if (key.get("referred_table") or "").endswith(LEGACY_SUFFIX)
    ]


def _column_ddl(column, dialect) -> str:  # noqa: ANN001
    """A column type plus its server default, for ``ALTER TABLE ADD COLUMN``.

    Adding a *non-nullable* column to a populated table requires a default:
    SQLite and PostgreSQL both refuse the statement otherwise. The model carries
    ``server_default`` for exactly this case, so render it here rather than
    quarantining a table that holds real audit rows.
    """

    ddl = column.type.compile(dialect=dialect)
    default = getattr(column, "server_default", None)
    if default is None:
        return ddl
    arg = getattr(default, "arg", None)
    if arg is None:
        return ddl
    try:
        if hasattr(arg, "compile"):
            rendered = str(
                arg.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
            )
        else:
            rendered = str(
                literal(arg, type_=column.type).compile(
                    dialect=dialect, compile_kwargs={"literal_binds": True}
                )
            )
    except Exception:  # noqa: BLE001 - a default we cannot render is omitted
        return ddl
    return f"{ddl} DEFAULT {rendered}"


def _orphan_count(connection, table, foreign_keys) -> int:  # noqa: ANN001
    """Rows whose parent is missing from the live table (reported, never deleted)."""

    total = 0
    for key in foreign_keys:
        local = list(key.get("constrained_columns") or [])
        parent = key.get("referred_table") or ""
        remote = list(key.get("referred_columns") or [])
        if len(local) != 1 or len(remote) != 1:
            continue
        query = (
            f'SELECT COUNT(*) FROM "{table.name}" '
            f'WHERE "{local[0]}" IS NOT NULL AND "{local[0]}" NOT IN '
            f'(SELECT "{remote[0]}" FROM "{parent}")'
        )
        try:
            total += int(connection.exec_driver_sql(query).scalar() or 0)
        except Exception:  # noqa: BLE001 - counting is best effort
            continue
    return total


def _rebuild_table(engine: Engine, table) -> int:  # noqa: ANN001
    """Recreate ``table`` from the current schema, preserving every row.

    SQLite cannot drop a constraint in place, so the table is copied through a
    temporary name.  Foreign-key enforcement is switched off on that one raw
    connection for the copy: a row whose parent lives only in the quarantined
    table must be carried over (and reported), not silently deleted.
    """

    temporary = f"{table.name}{REPAIR_SUFFIX}"
    columns = ", ".join(f'"{column.name}"' for column in table.columns)
    # Copy the table into the *same* metadata so its foreign keys resolve to the
    # live parents, compile the DDL, then drop the copy from the registry again.
    copy = table.to_metadata(Base.metadata, name=temporary)
    try:
        create_sql = str(
            # The default includes every foreign-key constraint of the table,
            # which is the whole point of the rebuild.
            CreateTable(copy).compile(dialect=engine.dialect)
        )
        index_sql = [
            str(CreateIndex(index).compile(dialect=engine.dialect))
            for index in table.indexes
        ]
    finally:
        Base.metadata.remove(copy)

    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        sqlite = engine.dialect.name == "sqlite"
        if sqlite:
            cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute(f'DROP TABLE IF EXISTS "{temporary}"')
        cursor.execute(create_sql)
        cursor.execute(
            f'INSERT INTO "{temporary}" ({columns}) SELECT {columns} FROM "{table.name}"'
        )
        copied = int(cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0)
        cursor.execute(f'DROP TABLE "{table.name}"')
        cursor.execute(f'ALTER TABLE "{temporary}" RENAME TO "{table.name}"')
        for statement in index_sql:
            cursor.execute(statement)
        raw.commit()
        if sqlite:
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
            except Exception:  # noqa: BLE001 - the connection is being returned
                pass
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.close()
    return copied


def repair_dangling_foreign_keys(engine: Engine) -> list[str]:
    """Point every child table at the live parent instead of a quarantine copy.

    Idempotent: a healthy schema has nothing to repair, so this is safe to call
    on every boot.  Returns the names of the tables that were rebuilt.
    """

    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    repaired: list[str] = []

    for table in Base.metadata.sorted_tables:
        if table.name not in existing:
            continue
        dangling = _dangling_foreign_keys(inspector, table.name)
        if not dangling:
            continue

        with engine.connect() as connection:
            orphans = _orphan_count(connection, table, dangling)
        copied = _rebuild_table(engine, table)
        repaired.append(table.name)
        logger.warning(
            "Rebuilt %s so its foreign keys reference the live schema "
            "(rows kept: %s, rows whose parent exists only in a quarantine copy: %s)",
            table.name,
            copied,
            orphans,
        )

    return repaired


def normalise_strategy_keys(engine: Engine) -> list[str]:
    """Point ``strategy_key`` at a registered strategy.

    ``strategy_key`` was seeded with the placeholder ``ema_trend``, which the registry has
    never known — so a registered engine carrying it could never start: building the
    strategy raises ``StrategyError``. The known placeholder is rewritten to the
    registered default; any *other* unknown key is left alone and logged, because guessing
    which strategy an operator meant is worse than saying the key is wrong.

    Idempotent: a healthy database has nothing to fix. Returns the tables changed.
    """

    from app.strategies.registry import registry

    known = set(registry.keys())
    legacy = {LEGACY_STRATEGY_KEY: DEFAULT_STRATEGY_KEY} if LEGACY_STRATEGY_KEY not in known else {}
    changed: list[str] = []
    inspector = inspect(engine)
    existing = set(inspector.get_table_names())

    for name in ("trading_accounts", "trading_engine_records"):
        if name not in existing:
            continue
        with engine.begin() as connection:
            rows = connection.execute(
                text(f'SELECT DISTINCT strategy_key FROM "{name}"')
            ).fetchall()
            values = {str(row[0]) for row in rows if row[0] is not None}
            unknown = {value for value in values if value not in known}
            for value in sorted(unknown):
                target = legacy.get(value)
                if target:
                    connection.execute(
                        text(
                            f'UPDATE "{name}" SET strategy_key = :new WHERE strategy_key = :old'
                        ),
                        {"new": target, "old": value},
                    )
                    changed.append(name)
                    logger.warning(
                        "Rewrote legacy strategy key %r to %r in %s", value, target, name
                    )
                else:
                    logger.error(
                        "Table %s stores strategy key %r, which is not registered; "
                        "that engine cannot build a strategy until it is corrected",
                        name,
                        value,
                    )
    return changed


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

        additions = _in_place_additions(table, current_columns)
        if additions:
            # Additive change: keep every row where it is.
            with engine.begin() as connection:
                for column in additions:
                    ddl = _column_ddl(column, engine.dialect)
                    connection.execute(
                        text(
                            f'ALTER TABLE "{table.name}" ADD COLUMN '
                            f'"{column.name}" {ddl}'
                        )
                    )
            logger.info(
                "Added %s to %s in place (data preserved)",
                ", ".join(column.name for column in additions),
                table.name,
            )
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
    # A quarantine renames a parent, and the rename rewrites the children's
    # foreign keys to follow it.  Create the live parents first, then rebuild
    # any child that is still pointing at a ``*_legacy_v0`` table.
    repaired = repair_dangling_foreign_keys(engine)
    if repaired:
        logger.warning(
            "Repaired foreign keys on %s after schema preparation",
            ", ".join(repaired),
        )
    return quarantined
