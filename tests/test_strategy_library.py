"""Five new strategies, held to the same bar as the first two.

The Strategy Center listed these as "not implemented" concepts; they are now registered
strategies with their own rules, their own parameters and their own tests. What has to be
true of every one of them:

* **deterministic** — the same frame always produces the same signal, and ``evaluate`` at
  an index never reads a later bar (no look-ahead in a backtest);
* **refused invalid configuration** — the constructor rejects the combinations the schema
  also refuses, so a saved setting cannot fail later;
* **it actually fires** on data that satisfies its rule. A strategy that never signals is
  not implemented, it is absent;
* **it fires at a plausible rate** — a rule that is a state test rather than an event test
  emits on most bars of a trend, which floods the engine and the risk gate. That failure
  was real here: ``hybrid_regime``'s trending branch fired on 38% of bars before it was
  made event-based, so the rate is asserted, not assumed.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter

import pandas as pd
import pytest

from app.market_data.synthetic import generate_synthetic_candles
from app.strategies import registry
from app.strategies.breakout import BreakoutConfig, BreakoutStrategy
from app.strategies.hybrid_regime import HybridRegimeConfig, HybridRegimeStrategy
from app.strategies.macd_momentum import MacdMomentumConfig, MacdMomentumStrategy
from app.strategies.multi_confirmation import MultiConfirmationConfig, MultiConfirmationStrategy
from app.strategies.rsi_reversal import RsiReversalConfig, RsiReversalStrategy

NEW_KEYS = ("rsi_reversal", "macd_momentum", "breakout", "multi_confirmation", "hybrid_regime")

#: Burn-in: indicators need history before a bar can be judged.
START = 300


def candles(limit: int = 1200) -> pd.DataFrame:
    """Realistic OHLC from the repo's own generator.

    A hand-built frame is not enough: with a symmetric high/low band around every close,
    no close can exceed a prior bar's high, so a breakout test would "pass" against a
    strategy that could never fire.
    """

    return generate_synthetic_candles(
        "EURUSD", "H1", limit=limit, end=dt.datetime(2025, 6, 1, tzinfo=dt.timezone.utc)
    )


def signals(strategy, frame: pd.DataFrame, start: int = START) -> list:
    prepared = strategy.prepare(frame)
    return [s for s in (strategy.evaluate(prepared, i) for i in range(start, len(prepared))) if s]


@pytest.mark.parametrize("key", NEW_KEYS)
def test_each_new_strategy_is_registered_and_builds(key):
    spec = registry.get(key)

    strategy = spec.build()

    assert strategy.name == key
    assert spec.parameters, f"{key} declares no parameters"
    assert spec.supported_timeframes
    assert spec.description


@pytest.mark.parametrize("key", NEW_KEYS)
def test_the_same_bars_always_produce_the_same_signal(key):
    frame = candles()

    first = signals(registry.get(key).build(), frame)
    second = signals(registry.get(key).build(), frame)

    assert [s.to_dict() for s in first] == [s.to_dict() for s in second]


@pytest.mark.parametrize("key", NEW_KEYS)
def test_stops_and_targets_are_on_the_correct_side(key):
    found = signals(registry.get(key).build(), candles())

    assert found, f"{key} produced no signals at all on 900 bars"
    for signal in found:
        if signal.direction == "BUY":
            assert signal.stop_price < signal.entry_price < signal.target_price
        else:
            assert signal.target_price < signal.entry_price < signal.stop_price
        assert signal.reward_risk > 0
        assert signal.strategy == key


@pytest.mark.parametrize("key", NEW_KEYS)
def test_evaluating_a_bar_ignores_later_bars(key):
    """Truncating the frame must not change the signal at an earlier index."""

    strategy = registry.get(key).build()
    frame = candles()
    full = strategy.prepare(frame)
    short = strategy.prepare(frame.iloc[: len(frame) - 120])

    mismatches = []
    for index in range(START, len(short)):
        later = strategy.evaluate(full, index)
        earlier = strategy.evaluate(short, index)
        if (later is None) != (earlier is None):
            mismatches.append(index)
        elif later is not None and earlier is not None:
            if later.direction != earlier.direction or later.entry_price != earlier.entry_price:
                mismatches.append(index)

    assert len(short) - START > 100
    assert not mismatches, f"{key}: signals changed when later bars were removed at {mismatches[:5]}"


@pytest.mark.parametrize("key", NEW_KEYS)
def test_no_strategy_signals_on_most_bars(key):
    """A guard against a state test masquerading as an entry.

    The trend strategies emit on 0.3-2% of bars. Anything approaching a third of the
    sample is re-stating the same opinion every bar, not detecting an entry.
    """

    frame = candles()
    rate = len(signals(registry.get(key).build(), frame)) / (len(frame) - START)

    assert rate < 0.10, f"{key} signals on {rate:.0%} of bars: that is a state test, not an entry"


# --- rule-specific behaviour ---------------------------------------------
def test_rsi_reversal_fires_and_honours_the_adx_ceiling():
    frame = candles()
    permissive = RsiReversalStrategy(RsiReversalConfig(adx_max=60.0))
    found = signals(permissive, frame)

    assert found, "RSI reversal never fires even with the ADX ceiling wide open"
    assert all(signal.adx < 60.0 for signal in found)
    prepared = permissive.prepare(frame)
    for index in range(START, len(prepared)):
        signal = permissive.evaluate(prepared, index)
        if signal is None:
            continue
        current = float(prepared["rsi14"].iloc[index])
        previous = float(prepared["rsi14"].iloc[index - 1])
        if signal.direction == "BUY":
            assert previous <= permissive.config.rsi_oversold < current
        else:
            assert previous >= permissive.config.rsi_overbought > current
        break


def test_rsi_reversal_is_silent_when_adx_is_above_the_ceiling():
    frame = candles()
    prepared = RsiReversalStrategy(RsiReversalConfig(adx_max=10.0)).prepare(frame)
    strategy = RsiReversalStrategy(RsiReversalConfig(adx_max=10.0))

    assert prepared["adx14"].iloc[START:].min() >= 10.0
    assert signals(strategy, frame) == []


def test_macd_momentum_requires_the_histogram_to_flip_and_price_to_agree():
    frame = candles()
    strategy = MacdMomentumStrategy(MacdMomentumConfig(ema_slow=100))
    prepared = strategy.prepare(frame)

    for index in range(START, len(prepared)):
        signal = strategy.evaluate(prepared, index)
        if signal is None:
            continue
        hist = float(prepared["hist"].iloc[index])
        prior = float(prepared["hist"].iloc[index - 1])
        close = float(prepared["close"].iloc[index])
        trend = float(prepared["ema100"].iloc[index])
        if signal.direction == "BUY":
            assert prior <= 0 < hist and close > trend
        else:
            assert prior >= 0 > hist and close < trend
        return
    pytest.fail("macd_momentum produced no signals to inspect")


def test_breakout_only_fires_from_a_squeeze():
    frame = candles()
    strategy = BreakoutStrategy(BreakoutConfig(breakout_lookback=10, squeeze_lookback=40))
    prepared = strategy.prepare(frame)

    inspected = 0
    for index in range(START, len(prepared)):
        signal = strategy.evaluate(prepared, index)
        if signal is None:
            continue
        width = float(prepared["bb_width"].iloc[index])
        threshold = float(prepared["bandwidth_threshold"].iloc[index])
        close = float(prepared["close"].iloc[index])
        assert width <= threshold, "a breakout fired without the squeeze"
        if signal.direction == "BUY":
            assert close > float(prepared["prior_high"].iloc[index])
        else:
            assert close < float(prepared["prior_low"].iloc[index])
        inspected += 1
        if inspected >= 5:
            break
    assert inspected, "breakout produced no signals to inspect"


def test_the_breakout_level_excludes_the_current_bar():
    """Including it would make 'close above the highest high' true by construction."""

    prepared = BreakoutStrategy().prepare(candles())
    index = len(prepared) - 1

    assert prepared["prior_high"].iloc[index] == pytest.approx(
        prepared["high"].iloc[index - 20 : index].max()
    )
    assert prepared["prior_low"].iloc[index] == pytest.approx(
        prepared["low"].iloc[index - 20 : index].min()
    )


def test_multi_confirmation_states_all_three_agreeing_factors():
    strategy = MultiConfirmationStrategy(MultiConfirmationConfig(adx_min=10.0))
    found = signals(strategy, candles())

    assert found
    for signal in found:
        assert len(signal.reasons) == 3
        assert any("trend" in reason for reason in signal.reasons)
        assert any("momentum" in reason for reason in signal.reasons)
        assert any("strength" in reason for reason in signal.reasons)


def test_hybrid_regime_reaches_both_branches():
    """Both branches must fire; a one-branch switch is a filter wearing a different name."""

    frame = candles(limit=1600)
    strategy = HybridRegimeStrategy(HybridRegimeConfig(ema_fast=20, ema_slow=50, adx_min=25.0))
    found = signals(strategy, frame)

    assert found
    seen = Counter(signal.reasons[0].split(":")[0] for signal in found)
    assert seen["trending"] > 0 and seen["ranging"] > 0, f"only one branch fired: {dict(seen)}"


def test_hybrid_regime_trending_branch_requires_a_fresh_reclaim():
    """The 38%-of-bars defect: price above the fast EMA must not be enough on its own."""

    frame = candles(limit=1600)
    strategy = HybridRegimeStrategy(HybridRegimeConfig(ema_fast=20, ema_slow=50, adx_min=25.0))
    prepared = strategy.prepare(frame)

    for index in range(START, len(prepared)):
        signal = strategy.evaluate(prepared, index)
        if signal is None or not signal.reasons[0].startswith("trending"):
            continue
        close = float(prepared["close"].iloc[index])
        fast = float(prepared["ema20"].iloc[index])
        prior_close = float(prepared["close"].iloc[index - 1])
        prior_fast = float(prepared["ema20"].iloc[index - 1])
        if signal.direction == "BUY":
            assert prior_close <= prior_fast < close
        else:
            assert prior_close >= prior_fast > close
        return
    pytest.fail("no trending-branch signal to inspect")


# --- configuration refusals ----------------------------------------------
@pytest.mark.parametrize(
    "factory, kwargs, message",
    [
        (RsiReversalConfig, {"rsi_oversold": 80, "rsi_overbought": 70}, "oversold"),
        (RsiReversalConfig, {"adx_max": 90}, "adx_max"),
        (MacdMomentumConfig, {"macd_fast": 30, "macd_slow": 26}, "macd_slow"),
        (BreakoutConfig, {"breakout_lookback": 60, "squeeze_lookback": 50}, "squeeze_lookback"),
        (BreakoutConfig, {"squeeze_quantile": 1.5}, "squeeze_quantile"),
        (MultiConfirmationConfig, {"ema_fast": 200, "ema_slow": 50}, "ema_fast"),
        (HybridRegimeConfig, {"rsi_oversold": 90, "rsi_overbought": 20}, "oversold"),
    ],
)
def test_invalid_configuration_is_refused(factory, kwargs, message):
    with pytest.raises(ValueError) as excinfo:
        factory(**kwargs)

    assert message in str(excinfo.value)


@pytest.mark.parametrize("key", NEW_KEYS)
def test_defaults_lie_inside_the_declared_bounds(key):
    """A default outside the spec's own bounds is a strategy that cannot be built."""

    for parameter in registry.get(key).parameters:
        if parameter.kind not in ("int", "float"):
            continue
        if parameter.minimum is not None:
            assert parameter.default >= parameter.minimum, f"{key}.{parameter.name}"
        if parameter.maximum is not None:
            assert parameter.default <= parameter.maximum, f"{key}.{parameter.name}"


# --- the lists that used to be literals ----------------------------------
def test_the_account_form_offers_every_registered_strategy():
    """The form's vocabulary comes from the registry, not from a placeholder string."""

    from fastapi.testclient import TestClient

    from app.main import app

    body = TestClient(app).get("/api/accounts/options").json()

    assert set(body["strategies"]) == set(registry.keys())
    assert body["default_strategy"] in registry.keys()


def test_the_strategy_class_mapping_derives_from_the_registry():
    """``STRATEGIES`` was a two-entry literal while the registry could build more."""

    from app.strategies import STRATEGIES, strategy_classes

    assert set(STRATEGIES) == set(registry.keys())
    assert set(strategy_classes()) == set(registry.keys())
    assert all(issubclass(cls, object) for cls in STRATEGIES.values())


def test_the_research_api_lists_every_registered_strategy():
    """``strategy_options`` rendered two of the seven that can be built."""

    from fastapi.testclient import TestClient

    from app.main import app

    body = TestClient(app).get("/api/strategies").json()

    assert len(body["strategies"]) == len(registry.keys())
    assert {item["key"] for item in body["strategies"]} == set(registry.keys())


@pytest.mark.parametrize("key", NEW_KEYS)
def test_a_strategy_reports_the_configuration_that_produced_its_signals(key):
    """A stored backtest run must be reproducible.

    ``Strategy.params()`` is what the backtest record persists. Only ``ema_trend``
    overrode it, so ``rsi_reversal`` runs were stored with ``config: {}`` — measured on run
    78 — and no stored run of it could be repeated or explained. ``ema_cross`` had the same
    hole and had simply never been backtested.
    """

    spec = registry.get(key)
    strategy = spec.build()
    params = strategy.params()

    assert params["name"] == key
    config = params.get("config")
    assert config, f"{key} stores no configuration, so its runs cannot be reproduced"
    declared = {parameter.name for parameter in spec.parameters}
    assert set(config) == declared, (
        f"{key} stores a configuration that does not match what it declares: "
        f"missing {sorted(declared - set(config))}, extra {sorted(set(config) - declared)}"
    )


def test_every_registered_strategy_stores_a_reproducible_configuration():
    """The same rule for the originals: ``ema_cross`` had the identical gap."""

    for spec in registry.specs():
        params = spec.build().params()
        assert params.get("config"), f"{spec.key} stores no configuration"
