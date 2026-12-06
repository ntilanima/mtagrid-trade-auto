# Safety model

MtaaGrid Auto is research and paper-trading software. The safety rules are implemented
as code, not as documentation promises.

## Invariants

1. **Execution is gated, not ambient.** Broker orders exist only in
   `app.execution`, which is disabled unless `EXECUTION_LAYER_ENABLED=true`, and
   is unreachable from the HTTP API. The read-only `CTraderReadOnlyProvider`
   still exposes market-data methods only, and a test still asserts its
   order-like attributes are absent. `order_placement_available` in
   `safety_status()` reports the real capability. There is still no
   funding/withdrawal function anywhere.
2. **Live trading is a conjunction of ten conditions, implemented once.**
   `Settings.live_trading_permitted` requires `APP_ENV` ∈ {staging, production},
   `LIVE_TRADING_ENABLED`, `EXECUTION_LAYER_ENABLED`, `EXECUTION_ENVIRONMENT=live`,
   the exact acknowledgement phrase, an authenticated API, the retired research
   flag off, the account authorised with an actor and timestamp,
   `execution_mode=live`, and a released kill switch. `LIVE_TRADING_ENABLED`
   alone is not permission; under `APP_ENV=development|test` live is impossible
   at any configuration. `EXECUTION_ENABLED=true` is still rejected at process
   start (`app/config.py`).
3. **Fail closed.** `validate_safety()` runs before the app is created and raises
   `SafetyViolation` if an invariant is broken.
4. **HTTP surface.** Middleware rejects any path matching orders, execute, live, funding,
   deposit, withdraw or transfer with HTTP 403 (`EXECUTION_UNAVAILABLE`).
5. **Secrets.** Broker credentials use `SecretStr`; the logging layer renders and then
   redacts token-like values, so they cannot reach logs, error bodies or responses.
6. **Source integrity.** Every candle records `source` and `is_synthetic`. Storage refuses
   to mix synthetic and real data for the same symbol/timeframe, and the API/dashboard
   label simulated data.
7. **Simulation labels.** `PaperPosition`, `PaperTrade` and backtest trades carry
   `PAPER`/`PAPER_BACKTEST` labels and notes stating no broker order exists.
8. **AI boundary.** The explainer imports neither the risk gate nor the paper service.
   It returns `advisory_only: true`, `can_execute: false`, `can_approve_trades: false`.
   It cannot mutate state: the endpoint takes no action parameters.
9. **Risk gate authority.** Only `app.risk.gate.evaluate_signal` can approve an idea, and
   it is deterministic and configuration-driven. No component can pass an "approved"
   flag into it.
10. **Balance isolation.** A backtest starts from its own configured balance
    (`BACKTEST_STARTING_BALANCE`, else `ACCOUNT_BALANCE`, else an explicit request value)
    and writes only to `backtest_runs` / `backtest_trades`. It reads no paper balance and
    cannot move the `paper_accounts` row; the paper account is selected deterministically
    so a report cannot show a different simulated balance between requests.
11. **Budget before size.** Position sizing budgets the spread and the round-trip
    commission as part of the trade risk, so a stopped-out trade cannot lose more than
    `equity * RISK_PER_TRADE_PCT`. A trade that cannot fit is refused, not opened.
12. **Paper figures are never presented as account figures.** The console labels the
    paper block and the header balance explicitly (`PAPER`, `SIMULATED · NOT A BROKER
    ACCOUNT`), and no view adds a paper balance to a broker balance. A performance
    ratio is `—` until closed trades exist: `compute_metrics()` answers `0.0` for win
    rate and drawdown on an empty ledger, which would read as a measured `0.00%`, so
    the console renders an em dash with the reason instead
    (`frontend/src/lib/format.js:ratioMetric`).

13. **Data says what it is.** Every candle response states provenance
    (`source`, `provider`, `provider_verified`, `is_synthetic`, `synced`, and a
    `trusted` conjunction of them) and freshness (`age_minutes`,
    `max_age_minutes`, `stale`, `minutes_until_stale`), so a consumer cannot
    present stored, unverified or stale bars as current broker data. Gaps are
    counted inside the modelled FX week (Sunday 22:00 → Friday 21:00 UTC), so a
    normal weekend is never reported as a defect; holidays are declared as not
    modelled rather than silently excused.
14. **A level is not an order.** Support/resistance ship with their basis
    (confirmed swing pivot, 20-bar window, confirmed 20 bars later) and a
    distance. The analysis page draws them as levels; `ENTRY`/`STOP`/`TARGET`
    exist only on pages that really are previewing an order.

## Threat model

| Threat | Control |
| --- | --- |
| Accidental live trading | Ten-condition conjunction (`Settings.live_trading_permitted`) + production gate + startup guard |
| Hidden order endpoint | Middleware + absent code + test asserting 403 |
| Credential leak | `SecretStr`, redaction filter, no credential logging, `.env` gitignored |
| Synthetic data mistaken for real | Source field, `is_synthetic`, UI banner, storage conflict guard |
| Look-ahead inflated backtest | Causal indicators, next-bar fills, truncation tests |
| Over-leverage | Risk budget, lot bounds, open-risk cap, max positions/trades |
| Accidental live order | `EXECUTION_LAYER_ENABLED` + `EXECUTION_ENVIRONMENT` + exact typed phrase |
| Duplicate order after restart | Unique `(broker, client_order_id)` reservation before submission |
| Runaway bot | Kill switch blocks new orders while protective management continues |
| One broker's failure leaking | Independent per-broker equity, counters and ledger rows |
| Runaway losses | Daily loss limit, duplicate-symbol block, max daily trades |
| Mixing demo/live cTrader | The broker's `isLive` must match the declared environment; a mismatch is refused in both directions |
| Mixing demo/live MT5 | The terminal's `trade_mode` must match the session's declaration, re-checked before every state change (AM-2) |
| One compromised host spending money | An MT5 live order needs the Ubuntu-side conjunction **and** `MT5_BRIDGE_ALLOW_LIVE` on the Windows host |

## Deliberately absent

* Order, position or funding endpoints (including "hidden" ones). Live orders
  exist only inside a per-account engine; the browser cannot submit one.
* Webhook or CLI execution paths.
* Storing broker passwords in source or database.
* Any live path that works while `APP_ENV` is `development` or `test`, or while
  the account itself lacks a recorded per-account authorisation.

## Review checklist for future changes

- [ ] No new route can place, modify or close a broker order (execution stays
      outside `app/api`, and `FORBIDDEN_REQUEST_PATTERN` still blocks the paths).
- [ ] Any change to live trading goes through `Settings.live_trading_permitted`;
      no new flag may independently authorise a real order.
- [ ] No secret is committed, logged or returned by an endpoint.
- [ ] New data sources set `source` and `is_synthetic` correctly.
- [ ] New strategies remain causal (no future bars) and are covered by a truncation test.
- [ ] New research paths keep their own ledger and cannot move the paper balance.
- [ ] Position sizing still budgets spread and commission inside `RISK_PER_TRADE_PCT`.
- [ ] `pytest` passes, including the safety and live-enablement suites.
