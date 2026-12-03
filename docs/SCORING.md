# Setup scoring (multi-factor confidence)

The strategy answers *"is there a setup, and where is the bracket?"*. The scorer
answers a different question: *"how much independent evidence points the same
way?"*. It is deliberately **not** a second strategy: it never opens, sizes or
approves a trade, and `app/strategies/scoring.py` does not import
`ema_trend` or `get_strategy` (a test asserts that).

## What it produces

```
GET/POST /api/analysis/*  →  "setup": {
  direction:  BUY | SELL | HOLD,
  confidence: 0.0 – 1.0,     # ordinal, NOT a probability
  score:      -1.0 – 1.0,    # weighted net evidence
  agreement:  0 – 1,          # share of weight with the net direction
  opposing_share, dampener, volatility_percentile,
  blockers: [...],
  evidence: [{factor, direction, weight, strength, contribution, detail}],
  advisory_only: true, can_execute: false
}
```

`confidence_scale` is always `ordinal_0_1_not_a_probability`. Two setups are
comparable only when both were scored by the same version of this module.
Calibrating it would need out-of-sample results and is **not** claimed.

## Factors and default weights

| Factor | Weight | Reads | Direction |
| --- | --- | --- | --- |
| `trend` | 1.0 | EMA50 vs EMA200, separation in ATR | with the trend |
| `ema_stack` | 0.8 | EMA 20/50/100/200 ordering | full stack direction |
| `momentum` | 1.0 | RSI 14 vs 50 | above/below 50; neutral past 70/30 |
| `trend_strength` | 1.2 | ADX 14, +DI vs −DI | dominant DI, scaled by ADX |
| `macd` | 0.8 | MACD histogram in ATR | histogram sign |
| `stoch_rsi` | 0.5 | K vs D and the 20/80 zones | cross direction |
| `bollinger` | 0.4 | close in band sigmas | stretched away from the mean |
| `support_resistance` | 0.6 | distance to confirmed levels in ATR | near support / near resistance |
| `higher_timeframe` | 1.0 | optional higher-timeframe frame | its EMA50/EMA200 trend |

Each factor returns a direction, a strength in `[0, 1]` and a human-readable
detail. A factor whose columns are missing or `NaN` contributes **nothing** and
is left out of the denominator, so missing data never reads as neutral
agreement.

Two things are dampeners rather than directions: the ATR percentile of the bar
inside a trailing window (spike `≥ 0.9` → `×0.75`, compression `≤ 0.1` → `×0.90`)
and participation (`volume < 0.4 × avg_volume20` → `×0.85`). They temper
confidence and add a blocker; they never point a direction.

## HOLD conditions

`HOLD` is returned when any blocker fires, and the blockers are the reasons:

| Blocker | Meaning |
| --- | --- |
| `INSUFFICIENT_DATA` | fewer than 3 factors had usable values |
| `ADX_BELOW_FLOOR` | ADX 14 below 18: no trend to score |
| `WEAK_NET_SCORE` | `|score| < 0.30` |
| `LOW_AGREEMENT` | below 55% of the directional weight agrees |
| `CONTRADICTORY_EVIDENCE` | more than 45% of that weight opposes |
| `VOLATILITY_SPIKE` | ATR in the top decile of its window |
| `VOLATILITY_COMPRESSION` | ATR in the bottom decile |
| `THIN_VOLUME` | volume below 40% of its 20-bar average |
| `HTF_CONFLICT` | the higher timeframe points the other way |
| `NO_HTF_CONFIRMATION` | `htf_required` is set and no frame was given |

A `HOLD` still reports its score, agreement and evidence, so the reason a setup
was filtered is inspectable rather than silent.

## Attaching to a signal

`SignalScorer.attach(signal, prepared)` measures the same evidence **in the
signal's direction** and returns:

* `agrees`: whether the scorer's own direction matches the signal;
* `confidence`: the evidence in the signal's direction, so an opposing signal
  gets `0.0` rather than a borrowed number.

The signal is never modified: entry, stop and target stay the strategy's.
`app/execution/engine.py` already accepts `confidence=` and `min_confidence=`,
so the same number can gate submission without the scorer gaining any authority.

## Properties

* **Causal.** Only the bar at `index` and windows ending there are read;
  removing future bars produces the identical score (asserted by a test).
* **Deterministic.** Same frame, same score; no randomness, no state.
* **Additive.** A new factor is a function, a weight and one entry in
  `FACTOR_ORDER`; existing factors are untouched.

## Limitations

* The weights are judgement calls, not fitted values. They are not optimised on
  history, and they should not be tuned until the score looks profitable.
* No calibration: `confidence` is ordinal. Treat it as a ranking, not a
  probability.
* The higher-timeframe frame must be supplied by the caller, already prepared;
  the scorer does not fetch or resample data.
* Confidence is returned by the API but is **not** stored on `signals`; persisting
  it needs its own migration.
