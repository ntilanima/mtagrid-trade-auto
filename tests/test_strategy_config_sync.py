"""The runtime config schema and the strategy registry must not drift apart.

A registry that advertises a parameter the console cannot store is a bug the user
finds, not the developer: the form shows a field, saving it fails, and the strategy
silently uses its default. These tests make that impossible — adding a strategy with
a new parameter fails here until ``StrategySettings`` learns it, and a schema bound
looser than the strategy's own bound fails too.
"""

from __future__ import annotations

import pytest

from app.runtime_config.schema import SECTION_MODELS, StrategySettings, field_metadata
from app.strategies.registry import StrategyError, registry

NUMERIC_KINDS = ("int", "float")


def _registered_parameters() -> dict[str, tuple]:
    """Every (name, ParameterSpec) declared by any registered strategy."""

    found: dict[str, tuple] = {}
    for spec in registry.specs():
        for parameter in spec.parameters:
            found.setdefault(parameter.name, (spec.key, parameter))
    return found


def test_every_registered_parameter_can_be_stored():
    """The console can only save what the schema has a field for."""

    fields = set(StrategySettings.model_fields)
    missing = sorted(name for name in _registered_parameters() if name not in fields)

    assert not missing, (
        "these strategy parameters exist in the registry but not in "
        f"StrategySettings, so the console cannot set them: {missing}"
    )


def test_every_schema_field_is_used_by_some_strategy():
    """A field nothing reads is a control that does nothing."""

    used = set(_registered_parameters())
    orphans = sorted(set(StrategySettings.model_fields) - used)

    assert not orphans, f"StrategySettings declares fields no strategy reads: {orphans}"


def test_schema_bounds_never_exceed_the_strategy_bounds():
    """A form that accepts what the strategy rejects is a false promise."""

    problems: list[str] = []
    for name, (key, parameter) in _registered_parameters().items():
        if parameter.kind not in NUMERIC_KINDS:
            continue
        extra = StrategySettings.model_fields[name].json_schema_extra or {}
        schema_min, schema_max = extra.get("min"), extra.get("max")
        if schema_min is not None and parameter.minimum is not None:
            if schema_min < parameter.minimum:
                problems.append(
                    f"{name}: schema allows {schema_min}, {key} refuses below "
                    f"{parameter.minimum}"
                )
        if schema_max is not None and parameter.maximum is not None:
            if schema_max > parameter.maximum:
                problems.append(
                    f"{name}: schema allows {schema_max}, {key} refuses above "
                    f"{parameter.maximum}"
                )
    assert not problems, "\n".join(problems)


def test_the_kinds_agree():
    kinds = {"int": int, "float": float}
    for name, (key, parameter) in _registered_parameters().items():
        if parameter.kind not in kinds:
            continue
        annotation = StrategySettings.model_fields[name].annotation
        assert annotation is kinds[parameter.kind], (
            f"{name} is {annotation} in the schema but {parameter.kind} in {key}"
        )


def test_defaults_agree_with_the_registry():
    """Two different defaults for one parameter is a bug nobody can see."""

    mismatches = []
    for name, (key, parameter) in _registered_parameters().items():
        schema_default = StrategySettings.model_fields[name].default
        if parameter.kind == "float":
            if abs(float(schema_default) - float(parameter.default)) > 1e-9:
                mismatches.append(
                    f"{name}: schema {schema_default} vs {key} {parameter.default}"
                )
        elif schema_default != parameter.default:
            mismatches.append(
                f"{name}: schema {schema_default} vs {key} {parameter.default}"
            )

    assert not mismatches, "\n".join(mismatches)


# --- the metadata the console renders ---------------------------------------
def test_the_console_is_told_which_strategy_reads_each_field():
    rows = {row["name"]: row for row in field_metadata("strategy")}

    assert rows["cross_lookback"]["strategies"] == ["ema_cross"]
    assert "ema_trend_rsi_adx" in rows["pullback_lookback"]["strategies"]
    assert "ema_cross" in rows["ema_fast"]["strategies"]


def test_other_sections_carry_no_strategy_attribution():
    for section in SECTION_MODELS:
        if section == "strategy":
            continue
        for row in field_metadata(section):
            assert row["strategies"] == [], f"{section}.{row['name']}"


# --- the section actually configures both strategies ------------------------
def test_the_section_can_configure_the_crossover_strategy():
    from app.strategies.factory import build_strategy

    strategy = build_strategy(
        key="ema_cross",
        values={"ema_fast": 12, "ema_slow": 26, "cross_lookback": 2},
    )

    assert strategy.name == "ema_cross"
    assert strategy.config.ema_fast == 12
    assert strategy.config.cross_lookback == 2


def test_the_section_still_configures_the_trend_strategy():
    from app.strategies.factory import build_strategy

    strategy = build_strategy(
        key="ema_trend_rsi_adx", values={"ema_fast": 34, "ema_slow": 144}
    )

    assert strategy.config.ema_fast == 34
    assert strategy.config.ema_slow == 144


def test_a_field_that_belongs_to_another_strategy_is_ignored_not_rejected():
    """The section is shared, so the other strategy's fields must be harmless."""

    from app.strategies.factory import build_strategy

    strategy = build_strategy(
        key="ema_cross",
        values={"rsi_buy_min": 55.0, "pullback_lookback": 3, "ema_fast": 10},
    )

    assert strategy.name == "ema_cross"
    assert strategy.config.ema_fast == 10
    assert not hasattr(strategy.config, "rsi_buy_min")


def test_an_invalid_value_from_the_section_is_still_refused():
    from app.strategies.factory import build_strategy

    with pytest.raises(StrategyError):
        build_strategy(key="ema_cross", values={"ema_fast": 999})


# --- the drift guard actually bites -----------------------------------------
def test_a_new_parameter_without_a_schema_field_is_detected(monkeypatch):
    """Prove the guard works: a fake strategy parameter must fail the check."""

    from app.strategies.registry import ParameterSpec, StrategySpec

    fake = StrategySpec(
        key="fake_strategy",
        name="Fake",
        version="1.0.0",
        description="",
        factory=lambda **kwargs: None,
        parameters=(ParameterSpec("brand_new_knob", "float", 1.0, minimum=0, maximum=2),),
    )
    # Replace the catalogue with one spec that declares an unknown parameter.
    monkeypatch.setattr(registry, "specs", lambda: [fake])

    with pytest.raises(AssertionError) as excinfo:
        test_every_registered_parameter_can_be_stored()
    assert "brand_new_knob" in str(excinfo.value)
