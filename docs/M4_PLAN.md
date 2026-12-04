# M4 — Independent trading engines

**Status:** implemented and unit-tested. **Not yet exercised against a live broker**
(no real cTrader or MT5 session has been opened on this workstation; see
"Honest limits" at the end).

M4 turns a *registered* engine (M1) with a *working per-account adapter* (M2, M3)
into a **supervised worker**: one loop per account, driven by its own broker
session, with durable state, independent failure, and controls an operator can
press.

---

## 1. What M4 had to satisfy

From `docs/WHITEPAPER.md` §8 and the constitution's supervision article:

| Requirement | Implementation | Enforcement |
| --- | --- | --- |
| One engine per account, never two | `trading_engine_records.account_id` unique (M1) plus a durable `owner` (`host:pid`) claim | `EngineService.claim` refuses `ENGINE_OWNED_ELSEWHERE`; `test_a_second_start_is_refused`, `test_claim_refuses_an_engine_owned_by_another_live_process` |
| Independent failure | Each engine has its own worker, thread and error boundary | `EngineSupervisor._loop` marks only that engine `ERROR`; `test_one_engine_failing_does_not_stop_another` |
| Explicit lifecycle | `STOPPED → STARTING → RUNNING → PAUSED → STOPPING → STOPPED`, plus `ERROR` and `RECOVERING` | `app/engines/state.py` transition table; `test_transitions_are_enforced` |
| Operator intent is durable | `desired_state` is stored separately from `state` | `EngineService.transition(desired=...)`; surfaced as `WANT` in the console |
| Stopping closes the session, not positions | `worker.shutdown()` only disconnects; nothing calls `close_position` | `test_stop_closes_the_worker_and_never_a_position`, `test_shutdown_closes_the_session_and_no_position` |
| No silent resumption after a restart | Boot marks engines left running by another process `STOPPED` | `EngineService.recover()` called from the lifespan; `test_recovery_closes_records_left_by_another_process` |
| Recovery reconciles before trading | `worker.startup()` reads broker positions and records the result | `test_an_unprotected_position_blocks_new_entries` |
| Emergency stop is one action | Halts the durable kill switch and stops every engine, including foreign records | `test_emergency_stop_halts_the_switch_and_stops_every_engine` |
| Strategy and risk are per account | M1's registry is resolved for the account, then overlaid on deployment settings | `app/engines/factory.py:scoped_settings` |
| Actions are observable | `ticks`, `orders_submitted`, `orders_rejected`, `last_tick_at`, `heartbeat_at`, `last_error`, `reconcile_status`, `peak_equity` | `test_heartbeat_counters_peak_and_reconcile_are_recorded` |

---

## 2. The pieces

```
app/engines/
  state.py       EngineState + ALLOWED_TRANSITIONS + EngineTransitionError
  service.py     EngineService: durable records, claim, transitions, recovery
  context.py     RiskContext built from one account's broker data
  worker.py      EngineWorker: one tick = candles -> strategy -> gate -> adapter
  factory.py     scoped config -> strategy, market data, session, adapter
  supervisor.py  EngineSupervisor: thread per engine + control surface
app/execution/
  account_engine.py  AccountExecutionEngine: gate/reserve/submit/record
app/api/
  routes_engines.py  /api/engines control + monitoring
```

### 2.1 State machine

```
            ┌──────────► ERROR ◄──────────┐
            │              │              │
STOPPED ─► STARTING ─► RUNNING ─► STOPPING ─► STOPPED
              │            │
              │            ├──► PAUSED ──► RUNNING (or STARTING)
              │            └──► RECOVERING ──► RUNNING
              └──► STOPPED
```

Every transition is validated in `EngineService.transition`. `release()` is the
only bypass, and it exists for two honest cases: an emergency stop of an engine
owned by another process, and startup recovery.


### 2.2 One tick

1. `market_data(symbol, timeframe, history)` — the account's own read-only session
   (cTrader trendbars / MT5 gateway candles). The forming bar is already dropped
   by both providers.
2. `strategy.prepare` + `strategy.evaluate` on the newest closed bar.
3. If there is a signal:
   * paper mode → the signal is recorded (`PAPER_SIGNAL`) and **no order exists**;
   * demo mode → `build_context` reads equity, positions, open risk, day/week/month
     realised P&L and the loss streak from the broker, then
     `AccountExecutionEngine.execute` runs the shared risk gate, reserves a
     deterministic `client_order_id` in the ledger, and only then calls the
     adapter.
4. Counters and heartbeat are written; a failure is a note, not a crash.

### 2.3 Why the ledger comes before the broker

`deterministic_client_order_id` = `sha256(account | strategy | symbol | timeframe
| direction | bar_time)`. Re-evaluating the same closed bar yields the same id, so
`store.reserve` returns `False` and the outcome is `DUPLICATE_ORDER`. That is the
only thing standing between a retried tick and a doubled position, and it is
tested directly (`test_the_same_bar_cannot_be_submitted_twice`).

### 2.4 Blocking rules (refuse, never guess)

| Condition | Outcome code |
| --- | --- |
| Position without a stop, or one that cannot be priced | `ENTRIES_BLOCKED` (engine keeps ticking, records why) |
| Realised P&L unreadable | `PNL_UNKNOWN` (daily/weekly limits cannot be checked) |
| Trading-session policy closed | `SESSION` |
| Durable kill switch halted | `KILL_SWITCH` |
| Risk gate refusal | the gate's own code (`SPREAD`, `DAILY_LOSS_LIMIT`, …) |
| Broker refused the order | the broker's code, recorded in the ledger, never retried |

---

## 3. API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/engines` | every engine: durable state + live worker/staleness |
| GET | `/api/engines/{engine_id}` | one engine |
| GET | `/api/engines/accounts/{account_id}` | the engine registered for an account |
| POST | `/api/engines/{engine_id}/start` | claim, reconcile, run |
| POST | `/api/engines/{engine_id}/pause` | stop ticking, keep the worker |
| POST | `/api/engines/{engine_id}/resume` | run again (reconnects if the worker was dropped) |
| POST | `/api/engines/{engine_id}/stop` | close the session, mark `STOPPED` |
| POST | `/api/engines/{engine_id}/restart` | stop then start |
| POST | `/api/engines/{engine_id}/reconcile` | re-read the book without restarting |
| POST | `/api/engines/emergency-stop` | halt the kill switch, stop every engine |

No path contains `orders`, `execute`, `execution`, `live` or `funding`, so
`SafetyMiddleware` is untouched; `test_engine_routes_never_use_a_forbidden_segment`
asserts this from the OpenAPI document.

Starting an engine whose account has `execution_mode=disabled` is refused with
`ENGINE_DISABLED` — the engine will not invent an execution layer.

---

## 4. Console

`Settings → Account registry` gained:

* **Emergency stop** card (two-step, always visible) — halts the kill switch and
  stops every engine, and says plainly that positions are not closed;
* **Trading engine** card per account — state and desired state, worker liveness,
  heartbeat, ticks/orders/rejected counters, reconciliation line, last error, and
  working Start / Pause / Resume / Restart / Reconcile / Stop controls.

There are no dead buttons: each control calls an endpoint that exists, and the
panel polls `/api/engines` every five seconds so a stale heartbeat is visible.

---

## 5. Migration

`0012_engine_supervision` adds, to `trading_engine_records`:

`desired_state`, `owner`, `pause_reason`, `started_at`, `stopped_at`,
`last_tick_at`, `ticks`, `orders_submitted`, `orders_rejected`, `last_error`,
`reconcile_status`, `reconciled_at`, `peak_equity`, `interval_seconds`.

Every column is nullable or has a server default, so the additive boot path can
apply it to a table with real rows instead of quarantining it (the M1 bug that
`tests/test_db_bootstrap.py` now guards).

---

## 6. Honest limits

1. **Threads, not processes.** Each engine has its own thread and error boundary,
   but they share one Python process. A hard crash (segfault, OOM kill) still
   takes every engine down; the durable records then report `STOPPED` on the next
   boot. Process-per-engine (systemd units or child processes) is M7, and the
   `EngineSupervisor` control surface is designed not to change when it lands.
   The status payload says so (`status["runner"]`).
2. **No broker has been driven by an engine yet.** All M4 tests use fakes. The
   first real `POST /api/engines/{id}/start` against a demo cTrader or MT5
   account is still outstanding operator evidence.
3. **Paper mode records signals only.** There is no per-account paper ledger yet;
   per-engine P&L attribution arrives with the account tracker (M5).
4. **`starting_balance` for the loss limits** is the account's current balance,
   because the day's opening balance is not tracked per account until M5. The
   gate's daily/weekly/monthly comparisons are therefore conservative but not yet
   exact across a day boundary.
5. **Recovery is conservative.** An engine that needs its book reconciled is not
   auto-resumed; an operator starts it again. That is deliberate: a reboot must
   never re-arm trading.
