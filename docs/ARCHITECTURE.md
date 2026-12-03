# Architecture

## Layers

```
HTTP (FastAPI)
  ├── SafetyMiddleware (block execution paths, mode headers)
  ├── routes_market   → MarketDataService
  ├── routes_research → AnalysisService / run_backtest
  ├── routes_paper    → PaperTradingService
  └── routes_ai       → MarketExplainer (advisory only)

Domain
  ├── market_data: providers → quality → storage → sync
  ├── indicators: pure functions over OHLCV
  ├── strategies: deterministic Strategy implementations
  ├── risk: position sizing + hard risk gate
  ├── backtest: event loop, fills, metrics
  ├── paper: simulated account, positions, trades
  └── ai: rule-based narrative (no authority)

Execution (opt-in, off by default)
  ├── ExecutionAuthorisation  gates: layer, environment, typed phrase, routing
  ├── ExecutionEngine         routing, rebasing, idempotency, management,
  │                           reconciliation, kill switch
  ├── ExecutionStore          execution_records (unique broker + order id)
  └── BrokerAdapter          MT5Adapter, CTraderExecutionAdapter

Persistence (SQLAlchemy 2)
  candles, signals, backtest_runs, backtest_trades,
  paper_accounts, paper_positions, paper_trades, execution_records
```

## Data flow

1. `MarketDataService.get_candles()` loads stored bars and syncs incrementally when the
   series is short or stale.
2. The provider returns a frame with `source`; `normalise_candles()` enforces UTC,
   sorting, deduplication and column types.
3. `quality_report()` records duplicates, gaps (weekends excluded), OHLC violations and
   coverage before anything is used.
4. `upsert_candles()` writes new/revised bars and refuses to mix sources.
5. `Strategy.prepare()` adds indicators; `evaluate(index)` reads bars up to `index` only.
6. `evaluate_signal()` sizes the position and applies every risk rule.
7. Signals are persisted once per `(strategy, symbol, timeframe, bar_time)`.

## Key decisions

**Deterministic synthetic data.** Generation is anchored at 2024-01-01 UTC and seeded
per symbol, so incremental syncs and repeated backtests are stable. It exists only to
exercise the platform; it is never presented as market data.

**No look-ahead.** Indicators are causal (Wilder smoothing, seeded EMAs, confirmed swing
pivots shifted by the confirmation lag). Backtests fill on the next bar's open and tests
remove future bars to prove signal stability.

**Conservative fills.** Half-spread on entry and exit, commission per side, stop-first
assumption when both levels are touched, gap fills at the traded price.

**One risk gate.** Backtests, scans and paper trading call the same
`evaluate_signal()`, so research cannot bypass the limits that paper trading enforces.

**Account-currency sizing.** Pip value is computed in the quote currency, converted to
USD with configured static rates, then to the account currency (USD/KES). This is
sufficient for research; live pricing would require dynamic conversion.

**SQLite for development, PostgreSQL for production.** Alembic owns the schema. A
bootstrap helper quarantines incompatible legacy tables instead of deleting data.

**Read-only broker adapter.** The cTrader boundary exposes market data and health only.
Order methods are absent by design, not disabled by a flag.

## Performance

Indicators and backtests operate on the requested window (typically ≤ 5,000 bars).
Full-history synthetic generation for M5 is vectorised with NumPy. The dashboard loads
candles and indicators in parallel and renders the last 600 equity points of a backtest.

## Extending

* **New strategy:** implement `Strategy` (prepare/evaluate), register it in
  `app/strategies/__init__.py`, add condition and no-look-ahead tests, and set
  `required_history`.
* **New provider:** implement `MarketDataProvider`, set `name`/`is_synthetic`, return a
  normalised frame, and wire it into `build_provider()`.
* **New metric:** extend `compute_metrics()` and cover it with a small fixed-input test.
