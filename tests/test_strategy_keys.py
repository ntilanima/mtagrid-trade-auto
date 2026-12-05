"""A stored strategy key must name a strategy the registry can build.

``strategy_key`` was seeded with the placeholder ``ema_trend``, which the registry has
never known — its keys are ``ema_trend_rsi_adx`` and ``ema_cross``. The value is only
read when an engine is built, and then it raises
``StrategyError: no strategy is registered as 'ema_trend'``, so a registered engine
carrying the placeholder could never start.

Found on the Strategy Center page, which showed the engine's key beside the registry's
and made the mismatch visible. Two guards now exist: the column default follows the
registry, and a boot-time repair rewrites the known placeholder.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

from app.db import models
from app.db.bootstrap import LEGACY_STRATEGY_KEY, normalise_strategy_keys
from app.db.database import Base
from app.strategies import DEFAULT_STRATEGY
from app.strategies.registry import registry


def test_the_column_default_is_a_registered_strategy():
    """The placeholder cannot drift away from the registry again."""

    for model in (models.TradingAccount, models.TradingEngineRecord):
        default = model.__table__.c.strategy_key.default.arg
        assert default == DEFAULT_STRATEGY, f"{model.__name__} default is {default!r}"
        # And it actually builds, which is the property that matters.
        assert registry.get(default).build().name == default


def test_the_registered_default_builds():
    assert registry.get(DEFAULT_STRATEGY).build() is not None


@pytest.fixture()
def engine():
    """Just the two tables the repair reads, with the one column it touches.

    The full schema carries foreign keys and NOT NULL columns that have nothing to do
    with this repair; a unit test of the repair should not have to satisfy them.
    """

    created = create_engine("sqlite://")
    with created.begin() as connection:
        for table in ("trading_accounts", "trading_engine_records"):
            connection.execute(
                text(f'CREATE TABLE "{table}" (id TEXT PRIMARY KEY, strategy_key TEXT NOT NULL)')
            )
    try:
        yield created
    finally:
        created.dispose()


def _add_engine(engine, strategy_key: str, *, table: str = "trading_engine_records") -> None:
    with engine.begin() as connection:
        connection.execute(
            text(f'INSERT INTO "{table}" (id, strategy_key) VALUES (:id, :key)'),
            {"id": f"row-{strategy_key}", "key": strategy_key},
        )


def _keys(engine, table: str = "trading_engine_records") -> list[str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(f'SELECT strategy_key FROM "{table}" ORDER BY strategy_key')
        ).fetchall()
    return [row[0] for row in rows]


def test_the_legacy_placeholder_is_rewritten(engine):
    _add_engine(engine, LEGACY_STRATEGY_KEY)

    changed = normalise_strategy_keys(engine)

    assert "trading_engine_records" in changed
    assert _keys(engine) == [DEFAULT_STRATEGY]


def test_a_registered_key_is_left_alone(engine):
    _add_engine(engine, "ema_cross")

    changed = normalise_strategy_keys(engine)

    assert changed == []
    assert _keys(engine) == ["ema_cross"]


def test_an_unknown_key_is_reported_not_guessed(engine):
    """Rewriting an arbitrary key would be inventing what the operator meant."""

    _add_engine(engine, "someone_elses_strategy")

    changed = normalise_strategy_keys(engine)

    assert changed == []
    assert _keys(engine) == ["someone_elses_strategy"]


def test_the_repair_is_idempotent(engine):
    _add_engine(engine, LEGACY_STRATEGY_KEY)

    assert normalise_strategy_keys(engine) == ["trading_engine_records"]
    assert normalise_strategy_keys(engine) == []
    assert _keys(engine) == [DEFAULT_STRATEGY]
