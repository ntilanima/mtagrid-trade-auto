"""The strategy registry, the second strategy, and per-engine assignment.

The point of these tests is acceptance criterion 3: an engine can be assigned a
strategy, and two engines can use different ones.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from app.market_data.synthetic import generate_synthetic_candles
from app.strategies import (
    DEFAULT_STRATEGY,
    EmaCrossStrategy,
    EmaTrendStrategy,
    StrategyError,
    get_strategy,
    registry,
)
from app.strategies.factory import build_strategy
from app.strategies.registry import ParameterSpec, StrategySpec, StrategyRegistry


@pytest.fixture(scope="module")
def candles() -> pd.DataFrame:
    return generate_synthetic_candles(
        "EURUSD", "H1", limit=900, end=datetime(2025, 6, 1, tzinfo=timezone.utc)
    )


# --- registry mechanics -----------------------------------------------------
def test_both_builtins_are_registered_with_versions():
    keys = registry.keys()

    assert "ema_trend_rsi_adx" in keys
    assert "ema_cross" in keys
    for key in keys:
        assert registry.get(key).version, f"{key} has no version"


def test_an_unknown_key_is_refused_not_defaulted():
    with pytest.raises(StrategyError) as excinfo:
        registry.get("does_not_exist")

    assert excinfo.value.code == "STRATEGY_NOT_FOUND"
    # The refusal names what does exist, so the error is actionable.
    assert "ema_cross" in str(excinfo.value)


def test_a_duplicate_registration_is_refused():
    isolated = StrategyRegistry()
    spec = StrategySpec(
        key="only", name="Only", version="1.0.0", description="", factory=lambda **k: None
    )
    isolated.register(spec)

    with pytest.raises(StrategyError) as excinfo:
        isolated.register(spec)
    assert excinfo.value.code == "STRATEGY_DUPLICATE"


def test_a_spec_without_a_version_is_refused():
    with pytest.raises(StrategyError) as excinfo:
        StrategySpec(key="x", name="X", version="", description="", factory=lambda **k: None)

    assert excinfo.value.code == "STRATEGY_VERSION_REQUIRED"


def test_every_registered_parameter_has_bounds_or_a_reason_not_to():
    """The console renders these; an unbounded number is a UI bug waiting."""

    for spec in registry.specs():
        for parameter in spec.parameters:
            if parameter.kind in ("int", "float"):
                assert parameter.minimum is not None, f"{spec.key}.{parameter.name}"
                assert parameter.maximum is not None, f"{spec.key}.{parameter.name}"


# --- parameter validation ---------------------------------------------------
def test_a_parameter_outside_its_bounds_is_refused():
    spec = registry.get("ema_cross")

    with pytest.raises(StrategyError) as excinfo:
        spec.validate({"ema_fast": 100000})
    assert excinfo.value.code == "PARAMETER_OUT_OF_RANGE"


def test_an_undeclared_parameter_is_refused():
    """A silently ignored parameter looks exactly like a strategy ignoring it."""

    spec = registry.get("ema_cross")

    with pytest.raises(StrategyError) as excinfo:
        spec.validate({"rsi_period": 14})
    assert excinfo.value.code == "PARAMETER_UNKNOWN"


def test_defaults_are_filled_in_for_omitted_parameters():
    spec = registry.get("ema_cross")

    resolved = spec.validate({"ema_fast": 12})

    assert resolved["ema_fast"] == 12
    assert resolved["ema_slow"] == spec.defaults()["ema_slow"]


def test_string_values_from_a_form_are_coerced():
    spec = registry.get("ema_cross")

    resolved = spec.validate({"ema_fast": "12", "atr_stop_mult": "2.5"})

    assert resolved["ema_fast"] == 12
    assert resolved["atr_stop_mult"] == 2.5


def test_a_self_inconsistent_configuration_is_refused_by_the_strategy():
    """Bounds are not enough: slow must exceed fast, and only the strategy knows."""

    spec = registry.get("ema_cross")

    with pytest.raises(StrategyError) as excinfo:
        spec.build({"ema_fast": 100, "ema_slow": 50})
    assert excinfo.value.code == "STRATEGY_PARAMETERS_REJECTED"


def test_parameter_kinds_are_limited_to_what_the_console_can_render():
    with pytest.raises(StrategyError):
        ParameterSpec("x", "colour", "blue")


# --- the factory ------------------------------------------------------------
def test_the_factory_defaults_to_the_default_strategy():
    assert build_strategy().name == DEFAULT_STRATEGY


def test_the_factory_builds_by_key():
    strategy = build_strategy(key="ema_cross")

    assert strategy.name == "ema_cross"


def test_the_factory_still_accepts_a_dataclass_for_sweeps():
    from app.strategies.ema_trend import EmaTrendConfig

    strategy = build_strategy(EmaTrendConfig(ema_fast=21, ema_slow=89))

    assert strategy.config.ema_fast == 21
    assert strategy.config.ema_slow == 89


def test_the_factory_refuses_an_unknown_key():
    with pytest.raises(StrategyError):
        build_strategy(key="not_a_strategy")


def test_get_strategy_resolves_through_the_registry():
    assert get_strategy("ema_cross").name == "ema_cross"
    assert get_strategy().name == DEFAULT_STRATEGY
    with pytest.raises(StrategyError):
        get_strategy("nope")



# --- the strategies actually compute ----------------------------------------
def test_the_crossover_strategy_produces_signals_on_real_shaped_data(candles):
    strategy = EmaCrossStrategy()
    prepared = strategy.prepare(candles)

    signals = []
    for index in range(len(prepared)):
        signal = strategy.evaluate(prepared, index)
        if signal is not None:
            signals.append(signal)
            if len(signals) >= 3:
                break

    assert signals, "the crossover strategy produced no signal at all"
    for signal in signals:
        assert signal.direction in ("BUY", "SELL")
        assert signal.strategy == "ema_cross"
        # A stop on the wrong side of entry would be refused by the risk gate, so
        # the strategy must not produce one.
        if signal.direction == "BUY":
            assert signal.stop_price < signal.entry_price < signal.target_price
        else:
            assert signal.stop_price > signal.entry_price > signal.target_price
        assert signal.reward_risk > 0


def test_the_two_strategies_do_not_produce_identical_signals(candles):
    """A registry of two names for one rule set would be theatre."""

    def signals(strategy):
        prepared = strategy.prepare(candles)
        found = []
        for index in range(len(prepared)):
            signal = strategy.evaluate(prepared, index)
            if signal is not None:
                found.append((signal.bar_time, signal.direction))
        return found

    cross = signals(EmaCrossStrategy())
    trend = signals(EmaTrendStrategy())

    assert cross != trend
    assert set(cross) - set(trend), "the crossover adds no signal the trend does not"


def test_a_different_crossover_parameterisation_changes_the_outcome(candles):
    from app.strategies.ema_cross import EmaCrossConfig

    def count(strategy):
        prepared = strategy.prepare(candles)
        return sum(1 for i in range(len(prepared)) if strategy.evaluate(prepared, i))

    wide = count(EmaCrossStrategy())
    narrow = count(EmaCrossStrategy(EmaCrossConfig(ema_fast=5, ema_slow=13)))

    assert narrow != wide, "parameters had no effect on the signals"


def test_the_flat_market_produces_no_crossover_signal():
    """A market that never moves must not generate a trade."""

    frame = pd.DataFrame(
        {
            "time": pd.date_range("2025-01-01", periods=400, freq="h", tz="UTC"),
            "symbol": "EURUSD",
            "timeframe": "H1",
            "open": [1.1] * 400,
            "high": [1.1] * 400,
            "low": [1.1] * 400,
            "close": [1.1] * 400,
            "volume": [100] * 400,
        }
    )
    strategy = EmaCrossStrategy()
    prepared = strategy.prepare(frame)

    assert strategy.evaluate(prepared, len(prepared) - 1) is None


def test_both_strategies_respect_the_no_look_ahead_contract(candles):
    """Evaluating bar 400 must equal evaluating a frame truncated at bar 400."""

    index = 400
    for strategy in (EmaCrossStrategy(), EmaTrendStrategy()):
        prepared = strategy.prepare(candles)
        streaming = strategy.evaluate(prepared, index)
        truncated_frame = candles.iloc[: index + 1]
        truncated = strategy.evaluate(
            strategy.prepare(truncated_frame), len(truncated_frame) - 1
        )

        if streaming is None:
            assert truncated is None
        else:
            assert truncated is not None
            assert streaming.direction == truncated.direction
            assert streaming.entry_price == pytest.approx(truncated.entry_price)


# --- the API surface --------------------------------------------------------
def test_the_catalogue_lists_every_strategy_with_its_parameters(client):
    body = client.get("/api/strategies").json()

    keys = {item["key"] for item in body["strategies"]}
    assert {"ema_trend_rsi_adx", "ema_cross"} <= keys
    assert body["count"] == len(body["strategies"])
    for item in body["strategies"]:
        assert item["version"]
        assert item["parameters"], f"{item['key']} declares no parameters"
        for parameter in item["parameters"]:
            assert {"name", "kind", "default", "label"} <= set(parameter)


def test_one_strategy_can_be_described(client):
    body = client.get("/api/strategies/ema_cross").json()

    assert body["key"] == "ema_cross"
    assert "cross_lookback" in {p["name"] for p in body["parameters"]}


def test_an_unknown_strategy_is_a_404_with_a_code(client):
    response = client.get("/api/strategies/not_here")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "STRATEGY_NOT_FOUND"


def test_the_catalogue_checks_a_timeframe(client):
    supported = client.get("/api/strategies/ema_cross?timeframe=M5").json()
    unsupported = client.get("/api/strategies/ema_trend_rsi_adx?timeframe=M1").json()

    assert supported["checks"]["timeframe_supported"] is True
    assert unsupported["checks"]["timeframe_supported"] is False


def test_the_catalogue_does_not_claim_a_symbol_whitelist(client):
    body = client.get("/api/strategies/ema_cross?symbol=EURUSD").json()

    assert "symbol_note" in body["checks"]
