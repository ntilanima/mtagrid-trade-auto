# Strategies

**Status: two strategies registered and tested; nine candidates are still just
candidate names.** This page describes what exists, how a strategy is assigned,
and what the platform does *not* yet claim.

---

## 1. What a strategy is here

A strategy is a deterministic function of bars:

```python
prepare(frame)   -> frame with every column it needs
evaluate(prepared, index) -> TradeSignal | None
```

Two properties are non-negotiable and tested for both strategies:

* **No look-ahead.** `evaluate(prepared, 400)` must equal evaluating a frame
  truncated at bar 400. `test_both_strategies_respect_the_no_look_ahead_contract`
  proves it, which is what makes a bar-by-bar backtest honest.
* **A stop on the correct side of entry.** The risk gate would refuse anything
  else, so a strategy must never produce it.

## 2. The registry

`app/strategies/registry.py`. Every strategy declares:

| Field | Meaning |
|---|---|
| `key` | stable id, lower-case (`ema_cross`) |
| `name`, `version` | human name; version is stamped on every signal it produces |
| `description` | what the rules are, in one paragraph |
| `parameters` | `ParameterSpec` list: name, kind, default, bounds, label |
| `supported_timeframes`, `min_history`, `required_data` | what it needs |
| `factory` | how to build it from validated parameters |

Three refusals, all tested:

* an **unknown key** is `STRATEGY_NOT_FOUND`, never a silent default;
* an **undeclared parameter** is `PARAMETER_UNKNOWN` (a dropped setting looks
  exactly like a strategy that ignores its settings);
* a **value outside its bounds** is `PARAMETER_OUT_OF_RANGE`, and a
  self-inconsistent combination (`ema_slow <= ema_fast`) is
  `STRATEGY_PARAMETERS_REJECTED`.

`GET /api/strategies` returns the whole catalogue, which is what the console will
render as a form.

## 3. The two strategies

| Key | Version | Rules | Parameters |
|---|---|---|---|
| `ema_trend_rsi_adx` | 1.0.0 | EMA50/200 trend, pullback and reclaim of EMA50, RSI band, ADX floor. Stop 1.5×ATR, target 2R | 13 |
| `ema_cross` | 1.0.0 | Fast/slow EMA cross with close confirmation. Stop 1.5×ATR, target 2R | 6 |

They are genuinely different: a test asserts their signal sets differ and that the
crossover produces signals the trend strategy does not. A second name for the same
rules would have been theatre.

Not implemented, and named as candidates only: MACD, Bollinger, ATR-volatility
filters, multi-timeframe confirmation, mean reversion. Each would be a new module
plus a registration — the registry is the part that makes adding them a small
change rather than a refactor.


### The drift guard

Adding a strategy with a new parameter now **fails the suite** until the console
can configure it. `tests/test_strategy_config_sync.py` asserts four things on every
run:

1. every parameter a registered strategy declares exists as a `StrategySettings`
   field (otherwise the form shows a control that cannot save);
2. every `StrategySettings` field is read by at least one strategy (otherwise the
   form shows a control that does nothing);
3. no schema bound is wider than the strategy's own bound (a form that accepts what
   the strategy rejects is a false promise);
4. defaults and types agree, so the same parameter cannot mean two things.

One test in that file proves the guard bites by registering a fake strategy with an
unknown parameter and asserting the check fails.

The console also learns *who* reads each field: `field_metadata("strategy")` now
returns a `strategies` list per field, so `pullback_lookback` can be hidden when the
account runs `ema_cross`.

## 4. Assigning a strategy

A strategy belongs to an **account** (`strategy_key`), and an engine inherits it:

```bash
curl -X PATCH localhost:8000/api/accounts/<uuid> -H "X-API-Key: $KEY" \
  -H 'content-type: application/json' -d '{"strategy_key":"ema_cross"}'
```

Then start the engine: `app/engines/factory.py::_strategy` resolves the key
through the registry.

### How parameters and scopes interact

The configuration section named `strategy` is **one set of values per scope**,
interpreted by whichever strategy the account names:

* a field the chosen strategy **declares** is applied;
* a field it does **not** declare is ignored (the trend strategy's RSI band means
  nothing to a crossover);
* a field the section omits takes the strategy's **registered default**.

This is deliberate. The alternative — a separate section per strategy — makes the
console's form change shape when an operator switches strategy, and makes "why did
my setting not apply?" a question with no visible answer. Switching an account from
`ema_trend_rsi_adx` to `ema_cross` therefore reuses the same `ema_fast`/`ema_slow`
values, which is a valid crossover of 50/200, not a broken one.

## 5. Signal history

`signals.strategy_version` (migration `0015`) records which version produced each
row. A later change to a strategy's logic must not silently rewrite what a
historical signal meant. An unregistered name records an empty version rather than
failing the insert — a signal that already happened must still be storable.

## 6. Sweeping and walk-forward, for any registered strategy

Both research endpoints take `strategy` and resolve it through the registry; the
same name you can assign to an engine is the name you can validate.

| Report | Endpoint | What it answers |
| --- | --- | --- |
| Parameter sweep | `POST /api/backtests/sweep` | How sensitive is this strategy to its settings on one dataset? |
| Walk-forward | `POST /api/backtests/walk-forward` | Would selecting on the past and trading the next window have worked? |

Omit `parameters` and the default grid is derived from **the chosen strategy's**
declaration — never another strategy's. A generated default varies at most three
parameters, two values each (eight combinations), because a walk-forward multiplies
the grid by folds and bars per fold; the trend strategy keeps its hand-written
48-combination grid. Pass `parameters` for anything wider.

`max_combinations` caps the expansion (default 60, hard ceiling 200) and refuses
rather than truncating. A grid that expands past it, names a parameter the strategy
does not declare, or contains a self-inconsistent combination (such as
`ema_fast=200` with `ema_slow=100`) is a `400`, not a silently smaller report.

Indicator periods (`rsi_period`, `atr_period`, `adx_period`) are **not** sweepable:
the prepared frame carries period-14 series, so varying the period would need a
different indicator pipeline rather than a different parameter.

What walk-forward guarantees, and what the test suite re-asserts on every run: test
windows never overlap, a test window never begins before its own training window
ends, and warm-up bars are excluded from selection — otherwise the "out-of-sample"
window contains the bars that chose its parameters.

## 7. What is missing

* **No per-engine strategy version pin.** The engine uses the registered version;
  it cannot pin an older one.
* **No strategy comparison UI.** `backtests` can sweep parameters, but there is no
  side-by-side of two strategies over the same window — running both sweeps and
  comparing reports by hand is the current workaround, and the two reports *are*
  comparable now that both come from the same registry.
* ~~No walk-forward harness~~ — **it already existed, and this page was wrong.**
  `app/backtest/sweep.py::run_walk_forward` plans non-overlapping folds, selects on
  an in-sample window and evaluates on the untouched window that follows, with
  warm-up bars excluded from selection. What was actually missing was
  *strategy coverage*: `SUPPORTED_STRATEGIES` named one strategy, so a newly
  registered strategy could be traded but never validated. Both `run_parameter_sweep`
  and `run_walk_forward` now resolve their strategy through the registry, and
  `tests/test_walk_forward_strategies.py` runs both reports for every registered
  strategy and re-asserts the anti-leakage properties (test windows never overlap,
  never precede their training window, and every fold states the parameters it
  selected).
* ~~Strategy parameters are not in the runtime config schema~~ — **closed**: the
  section now carries every registered strategy's parameters (`cross_lookback`
  was added), and `tests/test_strategy_config_sync.py` refuses to let the registry
  and the schema drift apart.
