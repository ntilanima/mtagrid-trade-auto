"""Every registered strategy must be *validatable*, not just tradeable.

The sweep and walk-forward modules used to name one strategy in a constant, so a
newly registered strategy could be assigned to an engine but never evaluated — the
worst of both worlds. These tests assert the registry drives both reports, and that
the anti-leakage properties walk-forward exists to provide still hold.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.backtest.sweep import (
    SweepError,
    default_grid,
    expand_grid,
    plan_windows,
    run_parameter_sweep,
    run_walk_forward,
    supported_strategies,
    sweepable_params,
)
from app.market_data.synthetic import generate_synthetic_candles
from app.strategies.registry import registry


def _narrow_grid(name: str) -> dict[str, list]:
    """Two parameters, two values each: four combinations, fast to evaluate."""

    spec = registry.get(name)
    grid = default_grid(spec)
    keys = list(grid)[:2]
    return {key: grid[key][:2] for key in keys}


@pytest.fixture(scope="module")
def candles():
    return generate_synthetic_candles(
        "EURUSD", "H1", limit=2600, end=datetime(2025, 6, 1, tzinfo=timezone.utc)
    )


def test_every_registered_strategy_is_sweepable():
    """If a strategy exists it must be evaluable; otherwise it is a trade you cannot justify."""

    assert set(supported_strategies()) == set(registry.keys())


def test_an_unregistered_strategy_is_refused():
    with pytest.raises(SweepError):
        run_walk_forward(
            generate_synthetic_candles(
                "EURUSD", "H1", limit=600, end=datetime(2025, 6, 1, tzinfo=timezone.utc)
            ),
            strategy_name="not_a_strategy",
        )


# --- grids ------------------------------------------------------------------
def test_each_strategy_gets_its_own_sweepable_parameters():
    cross = registry.get("ema_cross")

    params = sweepable_params(cross)

    assert "cross_lookback" in params
    # A parameter the strategy does not declare must not be offered to a grid.
    assert "pullback_lookback" not in params
    # Indicator periods need a different pipeline, so they stay out of the grid.
    assert "atr_period" not in params


def test_a_generated_grid_stays_inside_the_declared_bounds():
    for spec in registry.specs():
        grid = default_grid(spec)
        assert grid, f"{spec.key} produced no default grid"
        for name, values in grid.items():
            parameter = spec.parameter_map[name]
            for value in values:
                if parameter.minimum is not None:
                    assert value >= parameter.minimum, f"{spec.key}.{name}={value}"
                if parameter.maximum is not None:
                    assert value <= parameter.maximum, f"{spec.key}.{name}={value}"


def test_a_grid_for_the_crossover_expands_and_validates():
    spec = registry.get("ema_cross")

    configs = expand_grid(
        {"ema_fast": [10, 20], "ema_slow": [40], "cross_lookback": [1, 2]},
        strategy=spec.key,
        max_combinations=10,
    )

    assert len(configs) == 4
    for config in configs:
        assert spec.build(config).name == "ema_cross"


def test_a_parameter_from_another_strategy_is_refused_by_the_grid():
    with pytest.raises(SweepError) as excinfo:
        expand_grid({"pullback_lookback": [3]}, strategy="ema_cross")

    assert "pullback_lookback" in str(excinfo.value)


# --- the reports actually run for both strategies ---------------------------
@pytest.mark.parametrize("strategy_name", ["ema_trend_rsi_adx", "ema_cross"])
def test_a_parameter_sweep_runs_for_each_strategy(candles, strategy_name):
    report = run_parameter_sweep(
        candles,
        grid=_narrow_grid(strategy_name),
        strategy_name=strategy_name,
        min_trades=0,
        max_combinations=8,
    )

    assert report["strategy"] == strategy_name
    assert report["tested"] + report["skipped"] >= 1
    # The ranking is stated honestly: a row with no score is not a winner.
    assert "results" in report and "summary" in report


@pytest.mark.parametrize("strategy_name", ["ema_trend_rsi_adx", "ema_cross"])
def test_walk_forward_runs_for_each_strategy(candles, strategy_name):
    spec = registry.get(strategy_name)

    report = run_walk_forward(
        candles,
        grid=_narrow_grid(strategy_name),
        strategy_name=strategy_name,
        train_bars=700,
        test_bars=250,
        min_trades=0,
        max_combinations=6,
    )

    assert report["strategy"] == strategy_name
    assert report["folds"], "walk-forward produced no folds"


# --- the properties walk-forward exists to provide -------------------------
def test_test_windows_never_overlap_and_never_precede_their_training(candles):
    """This is the whole point: a test window may not contain its own selection bars."""

    windows = plan_windows(len(candles), warmup=260, train_bars=700, test_bars=250)

    assert windows
    for window in windows:
        assert window.train_end <= window.test_start
        assert window.test_bars >= 20
    for previous, following in zip(windows, windows[1:]):
        assert previous.test_end <= following.test_start, "test windows overlap"


def test_every_fold_reports_the_parameters_it_selected(candles):
    report = run_walk_forward(
        candles,
        grid=_narrow_grid("ema_cross"),
        strategy_name="ema_cross",
        train_bars=700,
        test_bars=250,
        min_trades=0,
        max_combinations=4,
    )

    for fold in report["folds"]:
        assert fold["status"] in ("evaluated", "no_candidate")
        if fold["status"] == "evaluated":
            # Selection is stated, not implied: the report names what was chosen.
            assert fold["selected_params"] is not None
            assert set(fold["selected_params"]) <= set(
                registry.get("ema_cross").parameter_map
            )


# --- the routes the console actually calls ---------------------------------
def test_the_walk_forward_route_accepts_a_second_strategy(client):
    """The library and the API must agree: a strategy name is a strategy name."""

    response = client.post(
        "/api/backtests/walk-forward",
        json={
            "strategy": "ema_cross",
            "symbol": "EURUSD",
            "timeframe": "H1",
            "limit": 900,
            "train_bars": 350,
            "test_bars": 100,
            "min_trades": 0,
            "max_combinations": 8,
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["strategy"] == "ema_cross"
    assert body["folds"]


def test_an_unregistered_strategy_is_a_bad_request_not_a_crash(client):
    """SweepError is a ValueError so the route answers 400, not 500."""

    response = client.post(
        "/api/backtests/sweep",
        json={"strategy": "does_not_exist", "limit": 600, "max_combinations": 4},
    )

    assert response.status_code == 400
    assert "does_not_exist" in response.json()["detail"]
