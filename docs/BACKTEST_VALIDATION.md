# MtaaGrid Auto — Backtest Validation

**Bottom line:** the backtester is honest about *how* it fills, but there is **no
evidence that the strategy is profitable**. The previously cited 18-trade
NZDUSD run is a smoke test, not a result.

---

## 1. What the engine guarantees (and how it is tested)

| Property | Implementation | Test |
|---|---|---|
| Signal only on a **closed** bar | `strategy.evaluate(prepared, i)` reads bars `≤ i` | `test_strategy.py`, `test_backtest_validation.py` |
| Fill at the **next** bar's open | pending signal applied at `open[i+1]` | `test_a_signal_is_filled_on_the_next_bar_not_the_signal_bar` |
| Spread paid on entry **and** exit | half-spread each side | fill assertions |
| Stop first when a bar touches both | conservative assumption | `test_a_candle_that_touches_stop_and_target_fills_the_stop_first` |
| Gap through stop fills at the gap | `STOP_LOSS_GAP` at `open` | `test_a_gap_through_the_stop_fills_at_the_gap_not_the_stop` |
| Gap through target fills at the gap | `TAKE_PROFIT_GAP` | `test_a_gap_through_the_target_fills_at_the_gap` |
| Commission charged per side | `commission × lots × 2` | `test_commission_reduces_the_reported_profit` |
| Risk gate applied to every entry | same `evaluate_signal` as paper | `risk_budget_breaches == 0` |
| Size floored, never rounded up | `size_position` | `test_risk.py` |
| No paper-account mutation | separate balance source | `test_backtest.py`, `paper_account_modified: false` in every payload |
| Determinism | same bars + config ⇒ same trades | `test_the_same_bars_and_config_produce_the_same_result` |
| Wide spread blocks entries | `SPREAD` check at entry | `test_a_wide_spread_blocks_entries_and_is_counted` |
| Invalid/empty candles refused | `normalise_candles`, `validate_ohlc` | `test_empty_candles_are_refused`, `test_invalid_ohlc_is_reported_not_silently_repaired` |
| Duplicate/out-of-order bars collapse and sort | storage + normalisation | `test_duplicate_bars_are_collapsed_and_ordered` |
| Walk-forward windows never leak | `plan_windows` | `test_walk_forward_windows_never_overlap_their_own_test_data` |

### Metrics reported

`total/winning/losing trades`, `win_rate`, `gross_profit/loss`, `net_profit`,
`return_pct`, `profit_factor`, `expectancy`, `expectancy_r`, `average_win/loss`,
`largest_win/loss`, `max_drawdown` (absolute and %), `recovery_factor`,
`longest_losing_streak`, `sharpe_annualised`, `exposure_pct`, `blocked_entries`,
`risk_budget_per_trade`, `largest_planned_loss`, `max_planned_loss_ratio`,
`risk_budget_breaches`, `cagr_pct`.

---

## 2. Known limitations

1. **No swap / overnight financing.** Multi-day positions are understated in
   cost, so results are optimistic for carry-negative trades.
2. **No slippage model.** Fills are exact at open ± half-spread (or the gap
   price). Real fills at news time are worse.
3. **Intrabar path is assumed, not simulated.** Stop-first is conservative for
   the assumption itself, but the true sequence inside a bar is unknowable from
   OHLC.
4. **Holidays are not modelled.** A holiday appears as missing bars; the gap is
   reported, never filled with fabricated prices.
5. **Margin is not a precondition.** A run cannot be rejected for insufficient
   margin (position sizing limits exposure first, but this is not the same
   thing).
6. **One instrument per run.** Cross-instrument correlation is not simulated.
7. **Synthetic fixtures are not market data.** Tests and demos use deterministic
   generated candles, clearly labelled; they validate mechanics, never edge.

---

## 3. Required validation before any profitability statement

| Step | How |
|---|---|
| Data provenance | real M1/H1 bars from one broker, gaps reported not filled |
| In-sample | ≥ 2 years, one instrument, fixed parameters |
| Out-of-sample | hold out the final 25–30 % — never used for selection |
| Walk-forward | `POST /api/backtests/walk-forward` (rolling train/test, non-overlapping test windows) |
| Parameter sensitivity | `POST /api/backtests/sweep` — reject plateaus, not peaks |
| Multiple instruments | repeat per pair; report per-pair and pooled metrics |
| Multiple timeframes | M15/H1/H4 at minimum |
| Cost stress | ×2 spread, ×2 commission, +1 pip slippage assumption |
| Regime split | trend vs range (ADX terciles), high vs low volatility (ATR terciles) |
| Minimum sample | ≥ 100 trades per configuration before any conclusion |
| Paper-forward | ≥ 4 weeks of simulated forward running on live-captured quotes |

Until every row above exists, the only defensible statement is:

> The strategy mechanics are implemented and consistently simulated. No
> profitability claim is supported.

---

## 4. The 18-trade NZDUSD result

It is treated as a **mechanics smoke test**: it proves signals fire, brackets are
placed, stops/targets fill and fees are charged. Eighteen trades cannot
distinguish edge from noise (a 95 % confidence interval on a 50 % win rate with
n=18 spans roughly 26–74 %). It must not be quoted as performance evidence — and
no endpoint, document or UI in this project does.

---

## 5. Reproducing a run

```bash
python -m pytest tests/test_backtest.py tests/test_backtest_validation.py -q

# A deterministic local run (synthetic, labelled):
curl -s -X POST http://127.0.0.1:8000/api/backtests \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"EURUSD","timeframe":"H1","limit":2000,"spread_pips":1.0}' | \
  python -c 'import json,sys; d=json.load(sys.stdin); print(d["data_source"], d["metrics"]["total_trades"], d["metrics"]["max_planned_loss_ratio"])'
```

The response always carries `data_source`, `label: PAPER_BACKTEST`,
`execution: NONE (simulation only)` and `paper_account_modified: false`.
