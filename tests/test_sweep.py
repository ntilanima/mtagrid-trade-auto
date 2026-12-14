"""Tests for parameter sweeps and walk-forward reports."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from app.backtest import (
    DEFAULT_GRID,
    SweepError,
    expand_grid,
    plan_windows,
    run_parameter_sweep,
    run_walk_forward,
)
from app.config import Settings
from app.strategies import EmaTrendConfig, EmaTrendStrategy

SMALL_GRID = {"ema_fast": [20, 50], "ema_slow": [100, 200]}


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        max_daily_trades=50,
        max_open_positions=5,
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=0.0,
    )
    values.update(overrides)
    return Settings(**values)


# --- grid ---------------------------------------------------------------
def test_default_grid_expands_to_the_documented_combinations():
    """The grid expands to validated parameter mappings.

    It used to return ``EmaTrendConfig`` instances, which tied this module to one
    strategy. The mappings are the same configurations, expressed in the form the
    registry can build for *any* strategy — and each one is constructed during
    expansion, so a self-inconsistent pair is still rejected.
    """

    expected = math.prod(len(values) for values in DEFAULT_GRID.values())
    configs = expand_grid()
    assert len(configs) == expected
    assert all(isinstance(config, dict) for config in configs)
    assert all(set(DEFAULT_GRID) <= set(config) for config in configs)
    # The mappings still build the documented strategy.
    assert all(EmaTrendStrategy(EmaTrendConfig(**config)) for config in configs)


def test_grid_rejects_unknown_parameters():
    with pytest.raises(SweepError) as excinfo:
        expand_grid({"not_a_parameter": [1]})
    assert "Unsupported sweep parameter" in str(excinfo.value)


def test_indicator_periods_are_not_silently_sweepable():
    for name in ("rsi_period", "atr_period", "adx_period"):
        with pytest.raises(SweepError):
            expand_grid({name: [14, 21]})


def test_grid_combination_limit_is_enforced():
    with pytest.raises(SweepError) as excinfo:
        expand_grid(DEFAULT_GRID, max_combinations=4)
    assert "combinations" in str(excinfo.value)


def test_grid_with_no_valid_configuration_is_rejected():
    with pytest.raises(SweepError):
        # slow EMA must exceed the fast one
        expand_grid({"ema_fast": [200], "ema_slow": [100]}, max_combinations=4)


def test_grid_values_must_be_numeric():
    with pytest.raises(SweepError):
        expand_grid({"adx_min": ["high"]}, max_combinations=4)


# --- sweep --------------------------------------------------------------
def test_sweep_ranks_candidates_and_labels_the_report(candles):
    report = run_parameter_sweep(
        candles, make_config(), grid=SMALL_GRID, min_trades=0
    )

    assert report["report"] == "parameter_sweep"
    assert report["tested"] == 4
    assert report["skipped"] == 0
    assert report["symbol"] == "EURUSD"
    assert report["timeframe"] == "H1"
    assert report["data_source"] == "synthetic"
    assert report["label"] == "PAPER_BACKTEST"
    assert report["execution"] == "NONE (simulation only)"
    assert report["persisted"] is False

    ranked = [item for item in report["results"] if item["rank"] is not None]
    assert [item["rank"] for item in ranked] == list(range(1, len(ranked) + 1))
    scores = [tuple(item["score"]) for item in ranked]
    assert scores == sorted(scores, reverse=True)
    assert report["best"] is report["results"][0]
    assert report["summary"]["ranked"] == len(ranked)


def test_sweep_is_deterministic(candles):
    first = run_parameter_sweep(candles, make_config(), grid=SMALL_GRID, min_trades=0)
    second = run_parameter_sweep(candles, make_config(), grid=SMALL_GRID, min_trades=0)
    assert [item["metrics"] for item in first["results"]] == [
        item["metrics"] for item in second["results"]
    ]
    assert [item["params"] for item in first["results"]] == [
        item["params"] for item in second["results"]
    ]


def test_sweep_leaves_low_trade_candidates_unranked(candles):
    report = run_parameter_sweep(
        candles, make_config(), grid=SMALL_GRID, min_trades=10_000
    )
    assert report["best"] is None
    assert all(item["rank"] is None for item in report["results"])
    assert report["summary"]["ranked"] == 0
    assert any("minimum trade count" in note for note in report["notes"])


def test_sweep_rejects_unsupported_strategy(candles):
    with pytest.raises(SweepError):
        run_parameter_sweep(
            candles, make_config(), grid=SMALL_GRID, strategy_name="does_not_exist"
        )


def test_sweep_reports_parameters_that_cannot_be_backtested(candles):
    short = candles.head(240)
    with pytest.raises(SweepError) as excinfo:
        run_parameter_sweep(short, make_config(), grid=SMALL_GRID, min_trades=0)
    assert "No configuration could be backtested" in str(excinfo.value)


# --- walk-forward windows -----------------------------------------------
def test_windows_advance_without_overlap():
    windows = plan_windows(5_000, warmup=220, train_bars=1_200, test_bars=400)

    assert windows
    assert windows[0].train_start == 220
    for previous, current in zip(windows, windows[1:], strict=False):
        assert previous.test_start == previous.train_end
        assert current.train_start == previous.train_start + 400
        # The schedule rolls one test window per fold: this fold's selection
        # window ends exactly where the previous fold's out-of-sample window
        # ended, so the test windows are adjacent and never overlap.
        assert current.train_end == previous.test_end
        assert current.test_start == previous.test_end
    assert [window.index for window in windows] == list(range(1, len(windows) + 1))
    assert windows[-1].test_end <= 5_000


def test_windows_can_be_chained_explicitly():
    windows = plan_windows(
        5_000, warmup=220, train_bars=1_200, test_bars=400, step_bars=1_600
    )

    assert windows
    assert windows[0].train_start == 220
    for previous, current in zip(windows, windows[1:], strict=False):
        assert previous.test_start == previous.train_end
        assert current.train_start == previous.test_end
        assert current.test_start == current.train_end
    assert windows[-1].test_end <= 5_000


def test_windows_reject_insufficient_history():
    with pytest.raises(SweepError):
        plan_windows(500, warmup=220, train_bars=1_200, test_bars=400)


def test_windows_reject_a_train_window_smaller_than_the_warmup():
    with pytest.raises(SweepError):
        plan_windows(5_000, warmup=220, train_bars=220, test_bars=100)


# --- walk-forward report ------------------------------------------------
def test_walk_forward_reports_each_fold_and_aggregates(candles):
    report = run_walk_forward(
        candles,
        make_config(),
        grid=SMALL_GRID,
        min_trades=0,
        train_bars=400,
        test_bars=200,
    )

    assert report["report"] == "walk_forward"
    assert report["settings"]["warmup_bars"] == 220
    assert report["settings"]["combinations"] == 4
    assert len(report["folds"]) == report["aggregate"]["folds_planned"] == 2

    for fold in report["folds"]:
        assert fold["status"] in {"evaluated", "no_candidate"}
        assert fold["test"]["bars"] == 200
        assert fold["train"]["bars"] == 400
        assert fold["train"]["end"] < fold["test"]["start"]
        if fold["status"] == "evaluated":
            assert fold["selected_params"] is not None
            assert "profit_factor" in fold["test"]["metrics"]

    evaluated = report["aggregate"]["folds_evaluated"]
    assert evaluated + report["aggregate"]["folds_skipped"] == 2
    assert report["aggregate"]["oos_trades"] == sum(
        len(fold["test"]["trades"]) for fold in report["folds"]
    )
    assert report["aggregate"]["parameter_stability"].keys() == SMALL_GRID.keys()
    assert report["label"] == "PAPER_BACKTEST"
    assert report["persisted"] is False


def test_walk_forward_never_trades_before_the_test_window(candles):
    report = run_walk_forward(
        candles,
        make_config(),
        grid=SMALL_GRID,
        min_trades=0,
        train_bars=400,
        test_bars=200,
    )

    for fold in report["folds"]:
        test_start = pd.Timestamp(fold["test"]["start"])
        for trade in fold["test"]["trades"]:
            assert pd.Timestamp(trade["entry_time"]) >= test_start


def test_walk_forward_is_deterministic(candles):
    first = run_walk_forward(
        candles, make_config(), grid=SMALL_GRID, min_trades=0, train_bars=400, test_bars=200
    )
    second = run_walk_forward(
        candles, make_config(), grid=SMALL_GRID, min_trades=0, train_bars=400, test_bars=200
    )
    assert first["aggregate"] == second["aggregate"]
    assert first["folds"] == second["folds"]


def test_walk_forward_requires_enough_bars(candles):
    with pytest.raises(SweepError):
        run_walk_forward(
            candles.head(600),
            make_config(),
            grid=SMALL_GRID,
            train_bars=800,
            test_bars=200,
        )


# --- strategy parameterisation -----------------------------------------
def test_strategy_uses_the_configured_ema_periods(candles):
    strategy = EmaTrendStrategy(EmaTrendConfig(ema_fast=20, ema_slow=100))
    prepared = strategy.prepare(candles)

    assert "ema20" in prepared.columns and "ema100" in prepared.columns
    signal_index = next(
        (
            index
            for index in range(len(prepared))
            if strategy.evaluate(prepared, index) is not None
        ),
        None,
    )
    assert signal_index is not None

    bar = prepared.iloc[signal_index]
    signal = strategy.evaluate(prepared, signal_index)
    if signal.direction == "BUY":
        assert bar["ema20"] > bar["ema100"]
        assert bar["close"] > bar["ema20"]
    else:
        assert bar["ema20"] < bar["ema100"]
        assert bar["close"] < bar["ema20"]


def test_strategy_computes_an_ema_span_outside_the_shared_set(candles):
    strategy = EmaTrendStrategy(EmaTrendConfig(ema_fast=30, ema_slow=120))
    prepared = strategy.prepare(candles)

    assert "ema30" in prepared.columns and "ema120" in prepared.columns
    assert not prepared["ema30"].isna().all()
    assert strategy.required_history == 220


def test_strategy_configuration_is_validated():
    with pytest.raises(ValueError):
        EmaTrendConfig(ema_fast=200, ema_slow=50)
    with pytest.raises(ValueError):
        EmaTrendConfig(atr_stop_mult=0)
    with pytest.raises(ValueError):
        EmaTrendConfig(rsi_buy_min=70, rsi_buy_max=60)


# --- API ----------------------------------------------------------------
def test_sweep_endpoint(client):
    response = client.post(
        "/api/backtests/sweep",
        json={
            "symbol": "EURUSD",
            "timeframe": "H1",
            "limit": 600,
            "parameters": SMALL_GRID,
            "max_combinations": 4,
            "min_trades": 0,
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["report"] == "parameter_sweep"
    assert payload["tested"] == 4
    assert payload["data"]["source"] == "synthetic"
    assert payload["execution"] == "NONE (simulation only)"


def test_walk_forward_endpoint(client):
    response = client.post(
        "/api/backtests/walk-forward",
        json={
            "symbol": "EURUSD",
            "timeframe": "H1",
            "limit": 900,
            "parameters": SMALL_GRID,
            "max_combinations": 4,
            "min_trades": 0,
            "train_bars": 400,
            "test_bars": 200,
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["report"] == "walk_forward"
    assert payload["aggregate"]["folds_planned"] == 1
    assert payload["settings"]["warmup_bars"] == 220


def test_sweep_endpoint_rejects_an_unknown_parameter(client):
    response = client.post(
        "/api/backtests/sweep",
        json={"limit": 600, "parameters": {"bogus": [1]}, "max_combinations": 4},
    )
    assert response.status_code == 400
    assert "Unsupported sweep parameter" in response.json()["detail"]


def test_walk_forward_endpoint_rejects_short_history(client):
    response = client.post(
        "/api/backtests/walk-forward",
        json={
            "limit": 500,
            "parameters": SMALL_GRID,
            "max_combinations": 4,
            "train_bars": 400,
            "test_bars": 200,
        },
    )
    assert response.status_code == 400
    assert "needs at least" in response.json()["detail"]


def test_walk_forward_endpoint_rejects_short_train_window(client):
    response = client.post(
        "/api/backtests/walk-forward",
        json={"limit": 4000, "train_bars": 350, "test_bars": 200},
    )
    assert response.status_code == 400


def test_sweep_report_is_never_persisted(client, session):
    from app.db.models import BacktestRun

    before = session.query(BacktestRun).count()
    client.post(
        "/api/backtests/sweep",
        json={"limit": 600, "parameters": SMALL_GRID, "max_combinations": 4, "min_trades": 0},
    )
    assert session.query(BacktestRun).count() == before
